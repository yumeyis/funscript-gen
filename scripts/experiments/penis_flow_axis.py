"""The penis's axis from the motion inside its box (PLAN 2026-11-17): can the part boxes' penis-to-vulva axis (roll.py)
be replaced, where the vulva box is missing, by the direction the pixels inside the penis box move?

For the scenes with a stroke and penis boxes (the saved analysis's `parts_found`, or with --detect the whole-scene
`roll_parts` of roll on, from the box cache) the frames of the stretches where the penis shows are decoded at --fps,
dense Farneback flow is computed (the pipeline's parameters, a frame at most 480 wide), the camera's motion (the
median flow outside the enlarged penis box) is taken off and, per window (3 s every 0.5 s as the box axis), the
orientation tensor of the box's flow vectors (the window's mean taken off, so a steady drift does not count and a
back-and-forth stroke reinforces) gives the axis and its coherence (l1 - l2) / (l1 + l2).

Measured: (a) the stroke time that has a coherent angle against the box axis's, (b) the agreement with the box axis
where both exist (consistency, not accuracy), (c) the spread of the rotation inside a scene, (d) the cost per second
of video. Nothing is scored against a hand-made script. Held-out groups are not used.

usage: uv run python scripts/experiments/penis_flow_axis.py RUN [RUN ...] [--clips dev,test,dev2] [--fps 10] [--grow 1.2]
                                                           [--detect] [--workers 3] [--cache DIR] [--limit N]
RUN is the config directory of a validation run (out/runs/NAME/default). The per-frame statistics are cached in --cache
(they do not depend on the thresholds, which are applied here, but on --fps and --grow).
"""

import argparse
import multiprocessing as mp
import pickle
import sys
import time
from pathlib import Path

import cv2
import numpy as np

from funscript_gen import pipeline, roll
from funscript_gen.tracking.flow import FARNEBACK
from funscript_gen.video.decoder import iter_frames

FLOW_WIDTH = 480
MIN_MAG = 0.3  # px (of the 480-wide frame) per flow step: the second variant leaves pixels that move less out
MATCH_MS = 300.0  # a box window and a motion window are the same when their centres are this close (the grids differ)


# ---- the measurement (pure functions; they move to src when integrated) -----------------------------------------


def box_stats(flow: np.ndarray, box: tuple[float, float, float, float], grow: float) -> np.ndarray | None:
    """Sums over the pixels inside `box` (x1, y1, x2, y2 in the flow's pixels, grown by `grow`) of the flow without the
    camera's motion (the median flow outside the grown box; the whole frame's median when the box takes more than
    0.9 of the frame): (n, sum x, sum y, sum xx, sum xy, sum yy) for all the pixels, then the same for the pixels
    that move at least MIN_MAG (12 numbers). None when the box holds no pixel."""
    h, w = flow.shape[:2]
    x1, y1, x2, y2 = box
    cx, cy, bw, bh = (x1 + x2) / 2, (y1 + y2) / 2, (x2 - x1) * grow, (y2 - y1) * grow
    xa, xb = int(max(0, np.floor(cx - bw / 2))), int(min(w, np.ceil(cx + bw / 2)))
    ya, yb = int(max(0, np.floor(cy - bh / 2))), int(min(h, np.ceil(cy + bh / 2)))
    if xb - xa < 2 or yb - ya < 2:
        return None
    mask = np.ones((h, w), bool)
    mask[ya:yb, xa:xb] = False
    outside = flow[mask] if mask.mean() >= 0.1 else flow.reshape(-1, 2)
    cam = np.median(outside, axis=0)
    v = flow[ya:yb, xa:xb].reshape(-1, 2) - cam
    out = []
    for sel in (slice(None), np.hypot(v[:, 0], v[:, 1]) >= MIN_MAG):
        u = v[sel]
        out += [len(u), u[:, 0].sum(), u[:, 1].sum(), (u[:, 0] ** 2).sum(), (u[:, 0] * u[:, 1]).sum(), (u[:, 1] ** 2).sum()]
    return np.array(out, float)


def window_axis(stats: np.ndarray) -> tuple[float, float, float] | None:
    """(tilt degrees from the vertical as roll.tilt_of, coherence, rms flow in px) of the summed `stats` rows
    (n, sx, sy, sxx, sxy, syy): the orientation tensor of the vectors with their mean taken off."""
    n, sx, sy, sxx, sxy, syy = stats
    if n < 4:
        return None
    mx, my = sx / n, sy / n
    t = np.array([[sxx / n - mx * mx, sxy / n - mx * my], [sxy / n - mx * my, syy / n - my * my]])
    values, vectors = np.linalg.eigh(t)
    total = values.sum()
    if total <= 1e-12:
        return None
    return roll.tilt_of(vectors[:, 1]), float((values[1] - values[0]) / total), float(np.sqrt(total))


def windows(t: np.ndarray, stats: np.ndarray, variant: int, fps: float, p: roll.RollParams, min_cover: float = 0.6,
            ) -> dict[str, np.ndarray]:
    """The windows of one scene's per-frame `stats` (t ms, (F, 12)): centres on the box axis's grid (every angle_step_s
    from the first frame), 3 s long, with at least `min_cover` of their frames. {"t", "tilt", "coh", "rms", "n"}."""
    cols = slice(0, 6) if variant == 0 else slice(6, 12)
    step, half = p.angle_step_s * 1000.0, p.angle_window_s * 500.0
    out: dict[str, list[float]] = {"t": [], "tilt": [], "coh": [], "rms": [], "n": []}
    if not len(t):
        return {k: np.array(v) for k, v in out.items()}
    cum = np.vstack([np.zeros(6), np.cumsum(stats[:, cols], axis=0)])
    for tc in np.arange(np.ceil(t[0] / step) * step, t[-1] + 1, step):
        lo, hi = np.searchsorted(t, tc - half, "left"), np.searchsorted(t, tc + half, "right")
        if hi - lo < min_cover * p.angle_window_s * fps:
            continue
        found = window_axis(cum[hi] - cum[lo])
        if found is not None:
            for k, v in zip(out, (tc, *found, cum[hi, 0] - cum[lo, 0])):
                out[k].append(v)
    return {k: np.array(v) for k, v in out.items()}


# ---- decoding and flow ------------------------------------------------------------------------------------------


def penis_boxes(parts: tuple) -> tuple[np.ndarray, np.ndarray, tuple[int, int]]:
    """(times ms of the samples with a penis, their most confident penis box (x1, y1, x2, y2 in frame pixels), size)."""
    times, boxes, size = parts
    rows = [(t, max((b for b in f if b[1] == "penis"), key=lambda b: b[2])[0]) for t, f in zip(times, boxes)
            if any(b[1] == "penis" for b in f)]
    if not rows:
        return np.empty(0), np.empty((0, 4)), size
    return np.array([r[0] for r in rows]), np.array([r[1] for r in rows], float), size


def stretches(t: np.ndarray, gap_ms: float = 1500.0, pad_ms: float = 200.0) -> list[tuple[float, float]]:
    """The spans (ms) of the penis's samples `t`, joined across gaps up to gap_ms, padded."""
    out: list[list[float]] = []
    for x in t:
        if out and x - out[-1][1] <= gap_ms:
            out[-1][1] = x
        else:
            out.append([x, x])
    return [(a - pad_ms, b + pad_ms) for a, b in out]


def box_at(bt: np.ndarray, bb: np.ndarray, t_ms: float, step: float, sparse: bool) -> np.ndarray | None:
    """The penis box for a frame at t_ms: the latest sample at most 1.5 steps before it; with `sparse` boxes (one per
    second) the union of the samples either side of it (the penis moves between them), each at most 1.5 steps away."""
    k = int(np.searchsorted(bt, t_ms + 1.0, "right")) - 1
    if not sparse:
        return bb[k] if k >= 0 and t_ms - bt[k] <= 1.5 * step else None
    near = [bb[i] for i in (k, k + 1) if 0 <= i < len(bt) and abs(bt[i] - t_ms) <= 1.5 * step]
    if not near:
        return None
    return np.array([min(b[0] for b in near), min(b[1] for b in near), max(b[2] for b in near), max(b[3] for b in near)])


def scene_stats(job: dict) -> dict:
    """Per-frame statistics of one scene (see box_stats) over the stretches where its penis shows: {"t", "stats",
    "seconds_video", "seconds_cpu", "frames"}. The frames are at job["fps"]; the box of a frame is the latest sample
    of the boxes at most 1.5 sample steps before it."""
    cv2.setNumThreads(1)
    bt, bb, size = penis_boxes(job["parts"])
    step = float(np.median(np.diff(job["parts"][0]))) if len(job["parts"][0]) > 1 else 100.0
    t_all, rows = [], []
    start, frames, video_s = time.process_time(), 0, 0.0
    for a, b in stretches(bt, gap_ms=job["gap_ms"]):
        a, b = max(a, job["start_ms"]), min(b, job["end_ms"])
        video_s += (b - a) / 1000.0
        prev = None
        for f in iter_frames(job["video"], target_fps=job["fps"], max_side=640, start_ms=a, end_ms=b):
            h0, w0 = f.image.shape[:2]
            fw = min(FLOW_WIDTH, w0)
            fh = max(16, round(h0 * fw / w0))
            gray = cv2.cvtColor(cv2.resize(f.image, (fw, fh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
            frames += 1
            box = box_at(bt, bb, f.t_ms, step, job["sparse"])
            if prev is not None and box is not None:
                flow = cv2.calcOpticalFlowFarneback(prev, gray, None, *FARNEBACK)
                s = box_stats(flow, tuple(box * (fw / size[0])), job["grow"])
                if s is not None:
                    t_all.append(f.t_ms)
                    rows.append(s)
            prev = gray
    return {"t": np.array(t_all), "stats": np.array(rows).reshape(-1, 12), "seconds_video": video_s,
            "seconds_cpu": time.process_time() - start, "frames": frames}


def _worker(job: dict) -> tuple[str, dict]:
    path: Path = job["cache"]
    if path.exists():
        return job["key"], pickle.loads(path.read_bytes())
    result = scene_stats(job)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pickle.dumps(result))
    return job["key"], result


# ---- the comparison ---------------------------------------------------------------------------------------------


def circ_std(deg: np.ndarray) -> float:
    """The standard deviation (degrees) of lines' angles around their circular mean (modulo 180)."""
    d = roll.wrap_line(np.asarray(deg, float) - roll.line_mean(deg))
    return float(np.sqrt(np.mean(d ** 2)))


def rotation_of(win: dict[str, np.ndarray], keep: np.ndarray, p: roll.RollParams) -> roll.Rotation | None:
    """roll.rotation's reference and smoothing on already measured windows (`keep`: the usable ones)."""
    if not keep.any():
        return None
    t, tilt = win["t"][keep], win["tilt"][keep]
    step = p.angle_step_s * 1000.0
    need = max(1, int(round(p.init_min_s * 1000.0 / step)))
    for i in range(len(t)):
        inside = (t >= t[i]) & (t <= t[i] + p.init_s * 1000.0)
        if inside.sum() >= need:
            raw = roll.wrap_line(tilt - roll.line_mean(tilt[inside]))
            half = p.smooth_s * 500.0
            lo, hi = np.searchsorted(t, t - half, "left"), np.searchsorted(t, t + half, "right")
            total = np.concatenate([[0.0], np.cumsum(raw)])
            delta = (total[hi] - total[lo]) / (hi - lo)
            z = np.zeros((len(t), 4))
            return roll.Rotation(t, tilt, delta, z, np.ones(len(t)), roll.line_mean(tilt[inside]), float(t[i]), None, 1.0, step)
    return None


_DETECTOR = None


def detector():
    """The part detector (loaded once; the box cache answers most spans without calling it)."""
    global _DETECTOR
    if _DETECTOR is None:
        from funscript_gen.tracking.parts import PartDetector

        _DETECTOR = PartDetector(gpu=False)
    return _DETECTOR


def main(argv: list[str]) -> None:
    from funscript_gen.validate import clips as manifest_clips
    from funscript_gen.validate import load_manifest

    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+", type=Path)
    ap.add_argument("--clips", default="dev,test,dev2")
    ap.add_argument("--fps", type=float, default=10.0)
    ap.add_argument("--grow", type=float, default=1.2)
    ap.add_argument("--gap", type=float, default=1500.0, help="ms: penis samples closer than this share one stretch")
    ap.add_argument("--detect", action="store_true", help="the scenes without part boxes get roll's whole-scene boxes")
    ap.add_argument("--scan", action="store_true",
                    help="boxes from the 1 fps scan at part_conf alone (every scene with a stroke; the union of the "
                         "neighbouring samples' boxes), not the 10 / 5 fps boxes")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0, help="only the first N scenes (a try)")
    ap.add_argument("--cache", type=Path, default=Path("out/experiments/penis_flow"))
    args = ap.parse_args(argv)
    manifest = load_manifest()
    wanted = [c for g in args.clips.split(",") for c in manifest["groups"].get(g, [])]
    videos = {c.name: c.video.resolve() for c in manifest_clips(manifest, ",".join(wanted))}
    p = roll.DEFAULT_PARAMS

    jobs, scenes = [], {}
    for clip in dict.fromkeys(wanted):
        pkl = next((r / f"{clip}.analysis.pkl" for r in args.runs if (r / f"{clip}.analysis.pkl").exists()), None)
        if pkl is None or clip not in videos:
            continue
        analysis = pipeline.load_analysis(pkl)
        if args.detect and pipeline.roll_todo(analysis.plans):
            scan = pipeline.PartScan([], videos[clip], pipeline.PipelineOptions(), defer=True)
            try:
                pipeline.collect_roll_parts(analysis.plans, scan)
            finally:
                scan.close()
        for plan in pipeline.render(analysis, pipeline.PipelineOptions()).plans:
            if not roll.eligible(plan):
                continue
            if args.scan:
                from funscript_gen.tracking.parts import cached_detect_span

                parts = cached_detect_span(detector(), videos[clip], plan.scene.start_ms, plan.scene.end_ms, 1.0,
                                           conf=pipeline.PipelineOptions().part_conf)
            else:
                parts = plan.parts_found or plan.roll_parts
            if not parts:
                continue
            key = f"{clip}/{plan.scene.index}"
            tag = f"fps{args.fps:g}-g{args.grow:g}-gap{args.gap:g}" + ("-scan" if args.scan else "")
            jobs.append(dict(key=key, video=videos[clip], start_ms=plan.scene.start_ms, end_ms=plan.scene.end_ms, parts=parts,
                             fps=args.fps, grow=args.grow, gap_ms=args.gap, sparse=args.scan,
                             cache=args.cache / tag / f"{clip}-{plan.scene.index}.pkl"))
            scenes[key] = plan
    jobs = [j for j in jobs if len(penis_boxes(j["parts"])[0])]
    if args.limit:
        jobs = jobs[:args.limit]
    print(f"{len(jobs)} scenes with penis boxes ({sum(1 for j in jobs if scenes[j['key']].parts_found)} from the part check)")
    wall = time.time()
    with mp.get_context("spawn").Pool(args.workers) as pool:
        stats = dict(pool.imap_unordered(_worker, jobs))
    print(f"flow: {time.time() - wall:.0f} s wall")

    report(jobs, scenes, stats, p, args.fps)


def paired(jobs: list[dict], scenes: dict, wins: dict, box_win: dict, p: roll.RollParams, coh: float, rms: float) -> None:
    """The windows where both axes exist (within 1 s): the scene's constant offset between them (the two references are
    different lines: the penis's motion and its position against the vulva), and what is left of the difference once it
    is taken off, which is what roll's rotation (from each method's own reference) would differ by."""
    offsets, residual, per_scene = [], [], []
    spread_box, spread_flow = [], []
    for j in jobs:
        w, bw = wins[j["key"]], box_win[j["key"]]
        if bw is None:
            continue
        keep = (w["coh"] >= coh) & (w["rms"] >= rms)
        pairs = []
        for t, tilt in zip(w["t"][keep], w["tilt"][keep]):
            k = int(np.argmin(np.abs(bw["t"] - t)))
            if abs(bw["t"][k] - t) <= MATCH_MS:
                pairs.append((t, tilt, bw["tilt"][k]))
        if len(pairs) < 6:
            continue
        d = roll.wrap_line(np.array([a - b for _, a, b in pairs]))
        off = roll.line_mean(d)
        res = roll.wrap_line(d - off)
        offsets.append(abs(off))
        residual += list(np.abs(res))
        per_scene.append((j["key"], len(pairs) * p.angle_step_s, off, float(np.median(np.abs(res)))))
        spread_box.append(circ_std(np.array([b for _, _, b in pairs])))
        spread_flow.append(circ_std(np.array([a for _, a, _ in pairs])))
    r = np.array(residual)
    print(f"-- paired (coherence >= {coh}, rms >= {rms}): {len(per_scene)} scenes with >= 3 s of both, {len(r) * p.angle_step_s:.0f} s")
    print(f"   scene offset |median| {np.median(offsets):.1f} deg (p90 {np.percentile(offsets, 90):.1f}); "
          f"after taking it off: median {np.median(r):.1f}, p90 {np.percentile(r, 90):.1f} deg, <=5 deg {np.mean(r <= 5):.0%}, <=10 deg {np.mean(r <= 10):.0%}")
    print(f"   angle's std inside the scenes (circular, the paired windows): box axis median {np.median(spread_box):.1f} deg, "
          f"flow axis {np.median(spread_flow):.1f} deg")
    worst = sorted(per_scene, key=lambda x: -abs(x[2]))[:6]
    print("   largest offsets: " + ", ".join(f"{k} {off:+.0f} deg ({sec:.0f} s)" for k, sec, off, _ in worst))


def report(jobs: list[dict], scenes: dict, stats: dict, p: roll.RollParams, fps: float) -> None:
    flow_s_cost = video_s = 0.0
    frames = 0
    for j in jobs:
        s = stats[j["key"]]
        video_s += s["seconds_video"]
        flow_s_cost += s["seconds_cpu"]
        frames += s["frames"]
    print(f"cost: {video_s:.0f} s of video in the penis stretches, {flow_s_cost:.0f} CPU s "
          f"({flow_s_cost / max(video_s, 1):.2f} CPU s per s of video, {frames / max(flow_s_cost, 1e-9):.0f} frames/s per core)")
    total_s = sum((scenes[j["key"]].scene.end_ms - scenes[j["key"]].scene.start_ms) / 1000 for j in jobs)
    print(f"{len(jobs)} scenes, {total_s:.0f} s of scene time")

    box_cov = 0.0
    box_win = {}
    for j in jobs:
        plan = scenes[j["key"]]
        w = roll.angle_windows(plan.parts_found or plan.roll_parts, p)
        box_win[j["key"]] = w
        box_cov += 0 if w is None else len(w["t"]) * p.angle_step_s
    print(f"box axis (penis -> vulva): {box_cov:.0f} s with an angle, in these scenes")

    for variant, name in ((0, "all pixels"), (1, f"pixels moving >= {MIN_MAG} px")):
        wins = {j["key"]: windows(stats[j["key"]]["t"], stats[j["key"]]["stats"], variant, fps, p) for j in jobs}
        allcoh = np.concatenate([w["coh"] for w in wins.values()])
        allrms = np.concatenate([w["rms"] for w in wins.values()])
        print(f"\n== {name}: {len(allcoh)} windows with enough frames; coherence percentiles "
              + " ".join(f"p{q}={np.percentile(allcoh, q):.2f}" for q in (10, 25, 50, 75, 90))
              + "; rms flow px " + " ".join(f"p{q}={np.percentile(allrms, q):.2f}" for q in (10, 25, 50, 75, 90)))
        print("coh   rms | coverage s (of stroke time %) | both  median|diff|  <=10deg  <=15deg  p90 | "
              "scenes with a rotation | within-scene std (median / p90) of rotation")
        for coh in (0.3, 0.4, 0.5, 0.6, 0.7, 0.8):
            for rms in (0.0, 0.5, 1.0):
                cover, diffs, with_rot, spreads = 0.0, [], 0, []
                for j in jobs:
                    w = wins[j["key"]]
                    keep = (w["coh"] >= coh) & (w["rms"] >= rms)
                    cover += keep.sum() * p.angle_step_s
                    bw = box_win[j["key"]]
                    if bw is not None and keep.any():
                        for t, tilt in zip(w["t"][keep], w["tilt"][keep]):
                            k = int(np.argmin(np.abs(bw["t"] - t)))
                            if abs(bw["t"][k] - t) <= MATCH_MS:
                                diffs.append(abs(float(roll.wrap_line(tilt - bw["tilt"][k]))))
                    rot = rotation_of(w, keep, p)
                    if rot is not None:
                        with_rot += 1
                        spreads.append(float(np.sqrt(np.mean(rot.delta ** 2))))
                d = np.array(diffs)
                print(f"{coh:.1f} {rms:5.1f} | {cover:6.0f} ({cover / max(total_s, 1):5.1%}) | {len(d) * p.angle_step_s:5.0f} "
                      f"{np.median(d) if len(d) else float('nan'):6.1f} {np.mean(d <= 10) if len(d) else float('nan'):8.1%} "
                      f"{np.mean(d <= 15) if len(d) else float('nan'):8.1%} {np.percentile(d, 90) if len(d) else float('nan'):6.1f} | "
                      f"{with_rot:4d} | {np.median(spreads) if spreads else float('nan'):5.1f} / "
                      f"{np.percentile(spreads, 90) if spreads else float('nan'):5.1f}")
        paired(jobs, scenes, wins, box_win, p, 0.6, 0.5)
        bspread = []
        for j in jobs:
            bw = box_win[j["key"]]
            if bw is not None:
                rot = rotation_of(bw, np.ones(len(bw["t"]), bool), p)
                if rot is not None:
                    bspread.append(float(np.sqrt(np.mean(rot.delta ** 2))))
        print(f"-- the box axis's own smoothed rotation, rms per scene: median {np.median(bspread):.1f}, p90 {np.percentile(bspread, 90):.1f} "
              f"deg over {len(bspread)} scenes")


if __name__ == "__main__":
    main(sys.argv[1:])
