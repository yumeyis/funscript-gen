"""Multi-axis research (PLAN 2026-11-16): which measurements of the picture follow the other axes of hand-made scripts?

Eight validation clips come with a hand-made multi-axis script (L1 surge, L2 sway, R0 twist, R1 roll, R2 pitch
besides the stroke L0). Per flow scene of a finished run the whole-frame flow field is computed again (as the run
did; camera motion = the median cell) and, inside the scene's region, these per-frame velocities are taken:

  pc1          the run's own stroke component (first principal component of the region's cells)
  pc2          the second principal component
  tx, ty       the region's mean flow, right and up positive
  along, perp  the mean flow along the stroke's net direction in the picture and across it (clockwise of it)
  div, curl    expansion and rotation of the flow, a least-squares affine fit over the region's cells
               (pixels/frame at the region's edge); `_m`: the same over the cells that move most (top half by RMS)
  sh1, sh2     the fit's two shear terms

each integrated to a position (drift slower than 3 s removed) and also kept as a slow track (the plain running sum,
low-passed). `report` compares them with every axis of the hand-made script: per clip the correlation above 0.4 Hz
(the strokes) at lag 0 and the best within +-150 ms, with the 95th percentile of the same number for the cue shifted
by 5..60 s (what chance gives); per scene the same, to see whether a relation keeps its sign from scene to scene.
The hand-made stroke (`gtL0`) and the run's own output (`outL0`) are in the table as cues too: a script axis that
only follows the stroke needs no picture.

`fit` (per scene, how pitch R2 and surge L1 relate to the hand-made stroke): the scene's linear fit axis = a + b * L0
and its correlation, the scenes sorted into opposite (r < -0.5), same (r > 0.5), other and at rest, with the time of
each. `eval` scores candidate generators on whole clips, as the best correlation within +-100 ms and the mean absolute
error in positions against the hand-made axis; "rest" (a constant 50) is the bar: "anti.45(gt)" is 50 - 0.45 * the
hand-made stroke, "anti.45" the same from the run's own stroke, the lateral candidates are flow cues scaled to the
stroke's size. `handmade` is the check with no run at all: 50 - gain * hand-made stroke against the hand-made axis
over the whole clip, for any clips by their code (it reads only the scripts, so it is the one command that may be given
the held-out groups, once, to confirm a choice that was made without them).

usage: uv run python scripts/experiments/multiaxis_cues.py dump OUT_DIR RUN:CLIP [RUN:CLIP ...] [--workers 6]
       uv run python scripts/experiments/multiaxis_cues.py report OUT_DIR
       uv run python scripts/experiments/multiaxis_cues.py fit OUT_DIR
       uv run python scripts/experiments/multiaxis_cues.py eval OUT_DIR
       uv run python scripts/experiments/multiaxis_cues.py handmade CLIP [CLIP ...] [--gain 0.5]
RUN is the config directory of a validation run (out/runs/NAME/default). Never give dump/report/fit/eval the held-out
groups; fit and eval take their runs from the `run` stored in each dump.
"""

import json
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from scipy.signal import butter, filtfilt

FPS = 30.0
MIN_S = 3.0
HP_HZ = 0.4
LAGS = 5  # frames: +-150 ms
AXES = ("L1", "L2", "R0", "R1", "R2")
CUES = ("pc1", "pc2", "tx", "ty", "along", "perp", "div", "curl", "sh1", "sh2", "div_m", "curl_m")


def affine_terms(f: np.ndarray, weight: np.ndarray | None = None) -> dict[str, np.ndarray]:
    """(T, rows, cols, 2) flow of a region -> div, curl and the two shear terms per frame of the least-squares fit
    u = t + A x with x in -1..1 across the region (so the terms are pixels/frame at its edge). `weight` (rows, cols)
    restricts the fit to its non-zero cells."""
    n, rows, cols, _ = f.shape
    y, x = np.mgrid[0:rows, 0:cols].astype(np.float32)
    x = (x - (cols - 1) / 2) / max((cols - 1) / 2, 1)
    y = (y - (rows - 1) / 2) / max((rows - 1) / 2, 1)
    keep = np.ones(rows * cols, bool) if weight is None else weight.reshape(-1) > 0
    design = np.stack([np.ones(rows * cols, np.float32), x.reshape(-1), y.reshape(-1)], axis=1)[keep]
    pinv = np.linalg.pinv(design)  # (3, cells)
    pu = f[..., 0].reshape(n, -1)[:, keep] @ pinv.T  # (T, 3): t, du/dx, du/dy
    pv = f[..., 1].reshape(n, -1)[:, keep] @ pinv.T
    return {"div": pu[:, 1] + pv[:, 2], "curl": pv[:, 1] - pu[:, 2], "sh1": pu[:, 1] - pv[:, 2], "sh2": pu[:, 2] + pv[:, 1]}


def cue_velocities(fields: np.ndarray, roi) -> dict[str, np.ndarray]:
    """The per-frame velocities of the docstring from a scene's (T, rows, cols, 2) cell flow."""
    from funscript_gen.tracking.flow import FlowTracker

    n, rows, cols, _ = fields.shape
    f = fields.astype(np.float32)
    f = f - np.median(f.reshape(n, -1, 2), axis=1)[:, None, None]
    ys, xs = FlowTracker._cells(rows, cols, tuple(roi) if roi else None)
    inside = f[:, ys, xs]
    x = inside.reshape(n, -1)
    x = x - x.mean(axis=0)
    u, s, vt = np.linalg.svd(x, full_matrices=False)
    out = {}
    for k, name in enumerate(("pc1", "pc2")):
        load = vt[k].reshape(-1, 2)
        out[name] = u[:, k] * s[k] / max(np.abs(load).sum(), 1e-9)
    load = vt[0].reshape(-1, 2)
    weight = np.abs(load).sum(axis=1)
    net = (load * weight[:, None]).sum(axis=0)  # the stroke's net direction in the picture (x right, y down)
    if -net[1] < 0:  # as FlowTracker.component without a direction: up is positive
        net, out["pc1"] = -net, -out["pc1"]
    d = net / max(np.hypot(*net), 1e-9)
    mean = inside.reshape(n, -1, 2).mean(axis=1)
    out["tx"], out["ty"] = mean[:, 0], -mean[:, 1]
    out["along"], out["perp"] = mean @ d, mean @ np.array([-d[1], d[0]])
    out.update(affine_terms(inside))
    rms = np.sqrt((inside ** 2).sum(axis=3).mean(axis=0))
    moving = affine_terms(inside, (rms >= np.median(rms)).astype(np.float32))
    out["div_m"], out["curl_m"] = moving["div"], moving["curl"]
    out["_angle"] = np.full(n, np.degrees(np.arctan2(-d[1], d[0])))  # the stroke's direction, 90 = straight up
    out["_margin"] = np.full(n, np.hypot(*net) / max((np.hypot(load[:, 0], load[:, 1]) * weight).sum(), 1e-9))
    return out


def _clip(task):
    import cv2

    cv2.setNumThreads(1)
    from funscript_gen.tracking.flow import FlowTracker
    from funscript_gen.validate import clips, load_manifest
    from funscript_gen.video.decoder import iter_frames

    out_dir, run, name = task
    c = clips(load_manifest(), name)[0]
    debug = json.load(open(Path(run) / f"{name}.debug.json"))["scenes"]
    cols: dict[str, list] = {k: [] for k in ("t_ms", "scene", *CUES, "_angle", "_margin")}
    for k, s in enumerate(debug):
        t0, t1 = s["start_ms"], s["end_ms"]
        if s["mode"] != "flow" or s["skip"] or s["rest"] or t1 - t0 < MIN_S * 1000:
            continue
        tracker = FlowTracker(None, flow_width=480)
        for fr in iter_frames(c.video, target_fps=FPS, max_side=480, start_ms=t0, end_ms=t1):
            if fr.t_ms >= t1:
                break
            tracker.update(fr.t_ms, fr.image)
        if len(tracker.t_ms) < MIN_S * FPS * 0.8:
            continue
        v = cue_velocities(np.stack(tracker.fields), s.get("roi"))
        cols["t_ms"].append(np.array(tracker.t_ms))
        cols["scene"].append(np.full(len(tracker.t_ms), k))
        for key in (*CUES, "_angle", "_margin"):
            cols[key].append(v[key])
    np.savez_compressed(Path(out_dir) / f"{name}.npz", run=str(run), **{k: np.concatenate(v) for k, v in cols.items()})
    return name, sum(len(v) for v in cols["t_ms"])


def track(acts: list, t_ms: np.ndarray) -> np.ndarray:
    t = np.array([a["at"] for a in acts], float)
    p = np.array([a["pos"] for a in acts], float)
    order = np.argsort(t)
    return np.interp(t_ms, t[order], p[order])


def corr(a: np.ndarray, b: np.ndarray) -> float:
    a, b = a - a.mean(), b - b.mean()
    s = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / s) if s > 0 else 0.0


def best_lag(a: np.ndarray, b: np.ndarray, lags: int = LAGS) -> tuple[float, int]:
    """The correlation of largest size with b shifted by -lags..lags frames (positive: b is late)."""
    n = len(a)
    return max(((corr(a[max(0, -k): n - max(0, k)], b[max(0, k): n - max(0, -k)]), k) for k in range(-lags, lags + 1)),
               key=lambda z: abs(z[0]))


def chance(a: np.ndarray, b: np.ndarray) -> float:
    """95th percentile of |best_lag| with b rolled by 5..60 s."""
    rng = np.random.default_rng(0)
    shifts = rng.integers(int(5 * FPS), max(int(5 * FPS) + 1, min(int(60 * FPS), len(a) - int(5 * FPS))), 40)
    return float(np.percentile([abs(best_lag(a, np.roll(b, int(k)))[0]) for k in shifts], 95))


def load_clip(out_dir: Path, name: str) -> dict:
    """Per scene (frames on the 30 fps grid): the cue positions, the script axes and the run's output."""
    from funscript_gen.multiaxis import load_merged
    from funscript_gen.tracking.flow import integrate
    from funscript_gen.validate import clips, load_manifest

    z = np.load(out_dir / f"{name}.npz")
    c = clips(load_manifest(), name)[0]
    gt = load_merged(c.reference)
    own = json.load(open(Path(str(z["run"])) / f"{name}.funscript"))["actions"]
    scenes = []
    for k in np.unique(z["scene"]):
        m = z["scene"] == k
        t = z["t_ms"][m]
        row = {"scene": int(k), "t": t, "angle": float(z["_angle"][m][0]), "margin": float(z["_margin"][m][0])}
        row["cue"] = {key: integrate(z[key][m], 3.0, FPS) for key in CUES}
        row["slow"] = {key: np.cumsum(z[key][m]) for key in CUES}
        row["cue"]["gtL0"], row["cue"]["outL0"] = track(gt.actions, t), track(own, t)
        row["gt"] = {a: track(gt.axes[a], t) for a in AXES if a in gt.axes}
        scenes.append(row)
    return {"name": name, "scenes": scenes}


def highpass(x: np.ndarray) -> np.ndarray:
    b, a = butter(2, HP_HZ / (FPS / 2), "high")
    return filtfilt(b, a, x) if len(x) > 20 else x - x.mean()


def report(out_dir: str) -> None:
    out = Path(out_dir)
    names = sorted(p.stem for p in out.glob("*.npz"))
    cues = ("gtL0", "outL0", *CUES)
    for name in names:
        clip = load_clip(out, name)
        axes = [a for a in AXES if a in clip["scenes"][0]["gt"]]
        sec = sum(len(s["t"]) for s in clip["scenes"]) / FPS
        print(f"\n== {name}: {len(clip['scenes'])} flow scenes, {sec:.0f} s. Per axis: mean over scenes of |r| above "
              f"{HP_HZ} Hz (best lag within +-{LAGS * 1000 / FPS:.0f} ms), weighted by length / the signed mean / chance")
        print("       " + "".join(f"{c:>19s}" for c in cues))
        for a in axes:
            cells = []
            for c in cues:
                rs, ws, ch = [], [], []
                for s in clip["scenes"]:
                    g = highpass(s["gt"][a])
                    if g.std() < 0.5:  # the axis rests in this scene
                        continue
                    x = highpass(s["cue"][c])
                    rs.append(best_lag(g, x)[0])
                    ws.append(len(g))
                    ch.append(chance(g, x) if len(g) > 12 * FPS else np.nan)
                if not rs:
                    cells.append(f"{'-':>19s}")
                    continue
                w = np.array(ws, float) / sum(ws)
                cells.append(f"  {np.abs(rs) @ w:.2f}/{np.array(rs) @ w:+.2f}/{np.nanmean(ch) if np.isfinite(ch).any() else 0:.2f}")
            active = sum(len(s["t"]) for s in clip["scenes"] if highpass(s["gt"][a]).std() >= 0.5) / FPS
            print(f"{a} {active:4.0f}s" + "".join(f"{c:>19s}" for c in cells))


def fit(out_dir: str) -> None:
    """Per scene where the hand-made stroke moves: the linear fit of pitch and surge on it, and the time per class."""
    from funscript_gen.multiaxis import load_merged
    from funscript_gen.validate import clips, load_manifest

    out = Path(out_dir)
    total: dict[str, dict[str, float]] = {}
    for name in sorted(p.stem for p in out.glob("*.npz")):
        z = np.load(out / f"{name}.npz")
        gt = load_merged(clips(load_manifest(), name)[0].reference)
        scenes = json.load(open(Path(str(z["run"])) / f"{name}.debug.json"))["scenes"]
        angle = {int(k): float(z["_angle"][z["scene"] == k][0]) for k in np.unique(z["scene"])}
        print("==", name)
        for k, sc in enumerate(scenes):
            t = np.arange(sc["start_ms"], sc["end_ms"], 1000 / FPS)
            if len(t) < 3 * FPS:
                continue
            l0 = track(gt.actions, t)
            if l0.std() < 5:  # the stroke itself rests
                continue
            cells = []
            for ax in ("R2", "L1"):
                if ax not in gt.axes:
                    continue
                x = track(gt.axes[ax], t)
                if x.std() < 1.5:
                    cls = "rest"
                    cells.append(f"{ax} rest          ")
                else:
                    slope, icpt = np.polyfit(l0, x, 1)
                    r = np.corrcoef(l0, x)[0, 1]
                    cls = "opposite" if r < -0.5 else "same" if r > 0.5 else "other"
                    cells.append(f"{ax} {icpt:5.1f}{slope:+.2f}*L0 r{r:+.2f}")
                total.setdefault(ax, {}).setdefault(cls, 0.0)
                total[ax][cls] += len(t) / FPS
            gen = (sc.get("analysis") or {})
            gen = gen.get("general") or gen
            print(f" {k:2d} {len(t) / FPS:3.0f}s L0 m{l0.mean():3.0f} sd{l0.std():3.0f} | " + " | ".join(cells)
                  + f" | ang {angle.get(k, float('nan')):+5.0f} axis={gen.get('motion_axis')} dir={sc.get('direction')}")
    print("== seconds per class (scenes where the stroke moves)")
    for ax, classes in total.items():
        print(f"  {ax}: " + ", ".join(f"{c} {v:.0f}" for c, v in sorted(classes.items())))


def _scored(g: np.ndarray, x: np.ndarray) -> tuple[float, float]:
    """(best correlation within +-100 ms, mean absolute error) of candidate x against the hand-made axis g."""
    r = max(corr(g[max(0, -k): len(g) - max(0, k)], x[max(0, k): len(g) - max(0, -k)]) for k in range(-3, 4)) \
        if x.std() > 0 and g.std() > 0 else float("nan")
    return r, float(np.abs(g - x).mean())


def evaluate(out_dir: str) -> None:
    """Candidate generators of every axis on whole clips; the mean over clips at the end."""
    from funscript_gen.multiaxis import load_merged
    from funscript_gen.tracking.flow import integrate
    from funscript_gen.validate import clips, load_manifest

    out = Path(out_dir)
    agg: dict[tuple[str, str], list[tuple[float, float]]] = {}
    for name in sorted(p.stem for p in out.glob("*.npz")):
        z = np.load(out / f"{name}.npz")
        gt = load_merged(clips(load_manifest(), name)[0].reference)
        own = json.load(open(Path(str(z["run"])) / f"{name}.funscript"))["actions"]
        grid = np.arange(0, max(a["at"] for a in gt.actions), 1000 / FPS)
        g0 = track(gt.actions, grid)
        o0 = track(own, grid)
        lat = {k: np.zeros(len(grid)) for k in ("tx", "perp", "curl")}  # in stroke units, 0 outside the flow scenes
        for k in np.unique(z["scene"]):
            m = z["scene"] == k
            t = z["t_ms"][m]
            scale = np.interp(t, grid, o0).std() / max(integrate(z["pc1"][m], 3.0, FPS).std(), 1e-6)
            i = (grid >= t[0]) & (grid <= t[-1])
            for key in lat:
                lat[key][i] = np.interp(grid[i], t, integrate(z[key][m], 3.0, FPS) * scale)
        rest = 50 + 0 * grid
        clamp = lambda v: np.clip(v, 0, 100)  # noqa: E731
        cands = {
            "R2": {"rest": rest, "anti.45(gt)": 50 - .45 * g0, "anti.45": 50 - .45 * o0, "anti.3": 50 - .3 * o0,
                   "anti.6": 50 - .6 * o0, "in.45": 27.5 + .45 * o0},
            "L1": {"rest": rest, "anti.35(gt)": 50 - .35 * g0, "anti.35": 50 - .35 * o0, "anti.2": 50 - .2 * o0},
            "L2": {"rest": rest, "-tx": clamp(50 - lat["tx"]), "-tx/3": clamp(50 - lat["tx"] / 3),
                   "-perp/3": clamp(50 - lat["perp"] / 3), "curl/3": clamp(50 + lat["curl"] / 3)},
            "R1": {"rest": rest, "+tx/3": clamp(50 + lat["tx"] / 3), "curl/3": clamp(50 + lat["curl"] / 3),
                   "-curl/3": clamp(50 - lat["curl"] / 3)},
        }
        print(f"== {name}  L0 r(out,gt)={_scored(g0, o0)[0]:+.2f}")
        for ax, cs in cands.items():
            if ax not in gt.axes:
                continue
            g = track(gt.axes[ax], grid)
            line = []
            for cn, x in cs.items():
                r, mae = _scored(g, x)
                line.append(f"{cn} r{r:+.2f} mae{mae:4.1f}")
                agg.setdefault((ax, cn), []).append((r, mae))
            print(f"  {ax}: " + " | ".join(line))
    print("== mean over clips")
    for (ax, cn), v in agg.items():
        v = np.array(v)
        print(f"  {ax} {cn:12s} r {np.nanmean(v[:, 0]):+.3f}  mae {v[:, 1].mean():5.2f}  n={len(v)}")


def handmade(names: list[str], gain: float) -> None:
    """50 - gain * the hand-made stroke against the hand-made pitch and surge over the whole clip, with "rest" beside it."""
    from funscript_gen.multiaxis import load_merged
    from funscript_gen.validate import clips, load_manifest

    for name in names:
        gt = load_merged(clips(load_manifest(), name)[0].reference)
        grid = np.arange(0, max(a["at"] for a in gt.actions), 1000 / FPS)
        g0 = track(gt.actions, grid)
        for ax in ("R2", "L1"):
            if ax in gt.axes:
                g = track(gt.axes[ax], grid)
                (r, mae), (_, mae_rest) = _scored(g, 50 - gain * g0), _scored(g, 50 + 0 * grid)
                print(f"{name} {ax}: 50-{gain:g}*L0 r{r:+.3f} mae {mae:5.2f}   rest mae {mae_rest:5.2f}   ({len(grid) / FPS:.0f} s)")


def main() -> None:
    if sys.argv[1] == "report":
        return report(sys.argv[2])
    if sys.argv[1] == "fit":
        return fit(sys.argv[2])
    if sys.argv[1] == "eval":
        return evaluate(sys.argv[2])
    if sys.argv[1] == "handmade":
        gain = float(sys.argv[sys.argv.index("--gain") + 1]) if "--gain" in sys.argv else 0.5
        return handmade([a for a in sys.argv[2:] if not a.startswith("--") and a != str(gain)], gain)
    args = [a for a in sys.argv[3:] if not a.startswith("--")]
    workers = int(sys.argv[sys.argv.index("--workers") + 1]) if "--workers" in sys.argv else 6
    args = [a for a in args if ":" in a]
    Path(sys.argv[2]).mkdir(parents=True, exist_ok=True)
    with Pool(workers) as pool:
        for name, n in pool.imap_unordered(_clip, [(sys.argv[2], *a.rsplit(":", 1)) for a in args]):
            print(f"{name}: {n} frames", flush=True)


if __name__ == "__main__":
    main()
