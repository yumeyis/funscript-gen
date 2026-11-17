"""Penis axis research (PLAN 2026-11-17): does the penis's orientation in the picture follow the hand-made other axes?

The hand-made multi-axis scripts (L1 surge, L2 sway, R0 twist, R1 roll, R2 pitch) leave most axes near 50 (PLAN
2026-11-16). Option 1 of "can we recognise the penis's axis": the part boxes (penis and vulva, `ScenePlan.parts_found`
or a whole-clip detection at part_fps) give, per sliding window, the direction the penis moves against the vulva while
it strokes, which approximates the penis's axis.

Per segment of consecutive samples with both boxes (roll.segments: gaps up to 0.5 s bridged, jumps of the box split it;
a scene cut splits it too) and per window (`--window` s long, one every `--step` s) over the penis-to-vulva vector:

  stroke tilt   the principal direction of the detrended vector (its linear trend removed), turned to point from the
                penis toward the vulva; degrees, 0 = the vulva straight below the penis (as the picture's y goes down),
                +90 = to the right, unwrapped within the segment. Quality: the share of the variance along that
                direction (`ratio`) and the stroke's length along it (frame diagonals). A window is usable when
                ratio >= --ratio (0.6) and the stroke is >= --min-stroke (0.01).
  mean tilt     the direction of the window's mean penis-to-vulva vector (the offset of the two boxes' centres).
  aspect        (secondary cue) log(height / width) of the most confident penis box, the median over the window, from
                every window where the penis box shows in 60% of the samples (the vulva is not needed); a long side that
                is vertical is > 0, horizontal < 0.

Each cue is also taken as its change from the segment's start (the median of its first 2.5 s of usable windows). They
are compared with the hand-made axes on a 100 ms grid inside the covered stretches only:

  r        correlation of the cue with the axis, the axis averaged over 3 s as the cue is (the cue is slow), best of
           lag -100, 0, +100 ms; `ch95` is the 95th percentile of |r| when the cue (with its coverage) is shifted by
           5..60 s (what chance gives)
  sign     of the seconds where the axis is off 50 by more than 3 and the cue's change is over 3 degrees (aspect: 0.1),
           the share where their signs agree
  map      axis = 50 + k * change, k fitted over the other clips' covered samples (least squares through 50),
           leave-one-clip-out: the mean absolute error (MAE, positions) on the held-out clip's covered samples against
           a constant 50 and, for R2 and L1, against the stroke-derived axis (50 - gain * the run's own stroke)

usage: uv run python scripts/experiments/penis_axis.py detect CLIP [CLIP ...]        (whole-clip boxes, CPU, cached)
       uv run python scripts/experiments/penis_axis.py heldout CLIP [CLIP ...] --train A,B,C [--source ...]
                                                       (the mapping fitted on the train clips, scored on these)
       uv run python scripts/experiments/penis_axis.py cover CLIP [CLIP ...] [--source saved|full]
       uv run python scripts/experiments/penis_axis.py report CLIP [CLIP ...] [--source saved|full] [--window 3]
                                                       [--step 0.5] [--ratio 0.6] [--min-stroke 0.01]
`saved` takes the boxes of the clip's saved analysis (RUNS below), `full` those of `detect`. The held-out groups
(C03, M04) are only given once at the end, with everything fixed (noted in holdout-log.md).
"""

import json
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

STEP_MS = 100.0
RUNS = {  # a run that has each clip's analysis (the boxes do not depend on the configuration)
    "AX01": "dev3-ai/default", "D11": "dev3-ai/default", "D12": "dev3-ai-partial/default",
    "BG03": "dev3-ai-partial/default", "BO01": "dev3-ai/default", "C04": "r3-final/default",
    "C03": "full-1112/default", "M04": "roll-ho3/default",
}
OUT = Path("out/penis_axis")
AXES = ("R1", "R2", "L2", "L1", "R0")
CUES = ("stroke", "mean", "aspect")
MIN_DELTA = {"stroke": 3.0, "mean": 3.0, "aspect": 0.1}  # a change smaller than this has no sign
PITCH_GAIN = {"R2": 0.5, "L1": 0.35}  # the stroke-derived axes' defaults (options.py)
SLOW_S = 3.0


@dataclass
class Piece:
    """One scene's samples: times (ms), the boxes of each, the frame size."""

    t: np.ndarray
    boxes: list
    size: tuple[int, int]


# ---------------------------------------------------------------- data

def _run_dir(clip: str) -> Path:
    return Path("out/runs") / RUNS[clip]


def _analysis(clip: str):
    from funscript_gen import pipeline

    return pipeline.load_analysis(_run_dir(clip) / f"{clip}.analysis.pkl")


def detect(clips: list[str]) -> None:
    """The boxes of the whole clip at part_fps (the pipeline's settings), with the scenes' bounds, into OUT."""
    from concurrent.futures import ThreadPoolExecutor

    from funscript_gen.tracking.parts import PartDetector, cached_detect_span
    from funscript_gen.validate import clips as get_clips, load_manifest

    OUT.mkdir(parents=True, exist_ok=True)
    detector = PartDetector(gpu=False, threads=4)
    manifest = load_manifest()
    with ThreadPoolExecutor(3) as pool:
        for clip in clips:
            video = get_clips(manifest, clip)[0].video
            plans = _analysis(clip).plans
            end = plans[-1].scene.end_ms
            times, boxes, size = cached_detect_span(detector, video, 0, end, 10.0, conf=0.15, pool=pool)
            data = {"times": times, "boxes": boxes, "size": size,
                    "scenes": [[p.scene.start_ms, p.scene.end_ms, bool(p.skip), bool(p.rest)] for p in plans]}
            (OUT / f"{clip}.json").write_text(json.dumps(data), encoding="utf-8")
            n_pen = sum(any(b[1] == "penis" for b in f) for f in boxes)
            n_both = sum(any(b[1] == "penis" for b in f) and any(b[1] == "pussy" for b in f) for f in boxes)
            print(f"{clip}: {len(times)} frames to {end / 1000:.0f} s, penis in {n_pen}, both in {n_both}", flush=True)


def pieces_of(clip: str, source: str) -> tuple[list[Piece], float]:
    """(the scenes' sample pieces, the clip's length in s). `saved`: the saved analysis's scenes that have boxes;
    `full`: the whole-clip detection cut at the scenes' bounds (every scene, resting ones too)."""
    plans = _analysis(clip).plans
    end = plans[-1].scene.end_ms / 1000
    if source == "saved":
        out = []
        for p in plans:
            if p.skip or p.rest or not p.parts_found:
                continue
            times, boxes, size = p.parts_found
            if len(times) >= 3:
                out.append(Piece(np.asarray(times, float), list(boxes), tuple(size)))
        return out, end
    data = json.loads((OUT / f"{clip}.json").read_text(encoding="utf-8"))
    t = np.asarray(data["times"], float)
    boxes = [[(tuple(b), lab, c) for b, lab, c in f] for f in data["boxes"]]
    out = []
    for s, e, _skip, _rest in data["scenes"]:
        i = np.flatnonzero((t >= s) & (t < e))
        if len(i) >= 3:
            out.append(Piece(t[i], [boxes[k] for k in i], tuple(data["size"])))
    return out, end


# ---------------------------------------------------------------- cues

def _unwrap(deg: np.ndarray) -> np.ndarray:
    return np.degrees(np.unwrap(np.radians(deg))) if len(deg) > 1 else deg


def angle_windows(piece: Piece, window_s: float, step_s: float) -> list[dict]:
    """Per window over each both-boxes segment of the piece: centre time (ms), the stroke tilt, the mean tilt (degrees,
    unwrapped within the segment), the stroke's ratio and length, the segment id. See the module docstring."""
    from funscript_gen import roll

    pen, pus = roll.centres(piece.boxes, piece.size)
    vec = pen - pus
    fps = 1000.0 / max(float(np.median(np.diff(piece.t))), 1e-6)
    n = int(round(window_s * fps))
    hop = max(1, int(round(step_s * fps)))
    params = roll.RollParams(min_segment_s=window_s, min_cover=0.6)
    out = []
    for lo, hi, _cover, v in roll.segments(piece.t, vec, params):
        rows = []
        for a in range(0, len(v) - n + 1, hop):
            w = v[a:a + n]
            x = np.arange(n)[:, None] - (n - 1) / 2
            fast = w - w.mean(axis=0) - x * ((x * (w - w.mean(axis=0))).sum(axis=0) / (x * x).sum())  # linear trend out
            values, vectors = np.linalg.eigh(fast.T @ fast / n)
            axis = vectors[:, 1]
            ratio = float(values[1] / values.sum()) if values[1] > 1e-12 else 0.0
            stroke = float(np.percentile(fast @ axis, 95) - np.percentile(fast @ axis, 5))
            toward = -w.mean(axis=0)  # penis -> vulva
            if axis @ toward < 0:
                axis = -axis
            rows.append((float(piece.t[lo + a + n // 2]), np.degrees(np.arctan2(axis[0], axis[1])),
                         np.degrees(np.arctan2(toward[0], toward[1])), ratio, stroke, float(np.hypot(*toward))))
        if rows:
            r = np.array(rows)
            # the axis is a line (mod 180 degrees): unwrapped over the segment with that period, then turned as a whole
            # to point the way the segment's mean penis-to-vulva vector does (a window's own mean vector is too
            # unstable for that when it is across the stroke)
            line = np.degrees(np.unwrap(np.radians(r[:, 1]) * 2)) / 2
            toward = -v.mean(axis=0)
            seg_dir = np.degrees(np.arctan2(toward[0], toward[1]))
            line = line + 180 * np.round((seg_dir - np.median(line)) / 180)
            out.append({"t": r[:, 0], "stroke": line, "mean": _unwrap(r[:, 2]), "ratio": r[:, 3],
                        "len": r[:, 4], "norm": r[:, 5]})
    return out


def aspect_windows(piece: Piece, window_s: float, step_s: float) -> list[dict]:
    """Per window where the penis box shows in 60% of the samples (gaps up to 0.5 s bridged): the median log(h / w) of
    the most confident penis box."""
    from funscript_gen import roll

    fps = 1000.0 / max(float(np.median(np.diff(piece.t))), 1e-6)
    ar = np.full(len(piece.t), np.nan)
    for i, boxes in enumerate(piece.boxes):
        p = [b for b in boxes if b[1] == "penis"]
        if p:
            (x1, y1, x2, y2), _, _ = max(p, key=lambda b: b[2])
            if x2 > x1 and y2 > y1:
                ar[i] = np.log((y2 - y1) / (x2 - x1))
    n = int(round(window_s * fps))
    hop = max(1, int(round(step_s * fps)))
    out = []
    for lo, hi in roll._runs(~np.isnan(ar), int(round(0.5 * fps))):
        rows = []
        for a in range(lo, hi - n + 2, hop):
            w = ar[a:a + n]
            if len(w) == n and (~np.isnan(w)).mean() >= 0.6:
                rows.append((float(piece.t[a + n // 2]), float(np.nanmedian(w))))
        if rows:
            r = np.array(rows)
            out.append({"t": r[:, 0], "aspect": r[:, 1]})
    return out


def delta(values: np.ndarray, usable: np.ndarray, first: int) -> np.ndarray:
    """The change from the median of the first `first` usable windows of the segment."""
    idx = np.flatnonzero(usable)[:first]
    return values - (np.median(values[idx]) if len(idx) else values[0])


@dataclass
class Series:
    """Per grid step (STEP_MS): the cue's change and absolute value (NaN where the cue is not usable), its segment."""

    grid: np.ndarray
    stroke: np.ndarray
    stroke_abs: np.ndarray
    mean: np.ndarray
    mean_abs: np.ndarray
    aspect: np.ndarray
    aspect_abs: np.ndarray
    weight: np.ndarray  # the stroke's ratio where the stroke tilt is usable
    vertical: np.ndarray  # median aspect where there is one (for the long-side label)


def build_series(clip: str, source: str, window_s: float, step_s: float, ratio: float, min_stroke: float
                 ) -> tuple[Series, list[dict], float]:
    pieces, end = pieces_of(clip, source)
    grid = np.arange(0, end * 1000, STEP_MS)
    s = Series(grid, *(np.full(len(grid), np.nan) for _ in range(8)))
    wins = []
    first = max(1, int(round(2.5 / step_s)))
    half = step_s * 500
    for piece in pieces:
        for seg in angle_windows(piece, window_s, step_s):
            ok = (seg["ratio"] >= ratio) & (seg["len"] >= min_stroke)
            d_stroke, d_mean = delta(seg["stroke"], ok, first), delta(seg["mean"], ok, first)
            for k in np.flatnonzero(ok):
                m = (grid >= seg["t"][k] - half) & (grid < seg["t"][k] + half)
                s.stroke[m], s.stroke_abs[m] = d_stroke[k], seg["stroke"][k]
                s.mean[m], s.mean_abs[m] = d_mean[k], seg["mean"][k]
                s.weight[m] = seg["ratio"][k]
            wins.append({"t": seg["t"], "ok": ok, "ratio": seg["ratio"], "len": seg["len"], "stroke": seg["stroke"],
                         "mean": seg["mean"], "norm": seg["norm"]})
        for seg in aspect_windows(piece, window_s, step_s):
            d = delta(seg["aspect"], np.ones(len(seg["t"]), bool), first)
            for k in range(len(seg["t"])):
                m = (grid >= seg["t"][k] - half) & (grid < seg["t"][k] + half)
                s.aspect[m], s.aspect_abs[m] = d[k], seg["aspect"][k]
    return s, wins, end


# ---------------------------------------------------------------- scoring

def track(acts: list, grid: np.ndarray) -> np.ndarray:
    t = np.array([a["at"] for a in acts], float)
    p = np.array([a["pos"] for a in acts], float)
    o = np.argsort(t)
    return np.interp(grid, t[o], p[o])


def smooth(x: np.ndarray, seconds: float) -> np.ndarray:
    k = max(1, int(round(seconds * 1000 / STEP_MS)) | 1)
    pad = np.pad(x, (k // 2, k // 2), mode="edge")
    return np.convolve(pad, np.ones(k) / k, mode="valid")


def corr(a: np.ndarray, b: np.ndarray) -> float:
    if len(a) < 5:
        return float("nan")
    a, b = a - a.mean(), b - b.mean()
    s = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / s) if s > 1e-12 else float("nan")


def best_corr(cue: np.ndarray, axis: np.ndarray, lags: int = 1) -> float:
    """Correlation over the grid steps where the cue exists, the best (largest size) of lag -lags..lags steps."""
    best = float("nan")
    for k in range(-lags, lags + 1):
        c = np.roll(cue, k)
        ok = ~np.isnan(c)
        if k > 0:
            ok[:k] = False
        elif k < 0:
            ok[k:] = False
        r = corr(c[ok], axis[ok])
        if r == r and (best != best or abs(r) > abs(best)):
            best = r
    return best


def chance95(cue: np.ndarray, axis: np.ndarray) -> float:
    rng = np.random.default_rng(0)
    lo, hi = int(5000 / STEP_MS), min(int(60000 / STEP_MS), max(len(cue) - int(5000 / STEP_MS), int(5000 / STEP_MS) + 1))
    rs = [abs(best_corr(np.roll(cue, int(k)), axis)) for k in rng.integers(lo, max(hi, lo + 1), 40)]
    rs = [r for r in rs if r == r]
    return float(np.percentile(rs, 95)) if rs else float("nan")


def manual(clip: str, end_s: float) -> dict[str, np.ndarray]:
    """The hand-made axes (and the stroke L0) on the grid; the run's own stroke as `own`."""
    from funscript_gen.multiaxis import load_merged
    from funscript_gen.validate import clips, load_manifest

    gt = load_merged(clips(load_manifest(), clip)[0].reference)
    grid = np.arange(0, end_s * 1000, STEP_MS)
    out = {a: track(acts, grid) for a, acts in gt.axes.items()}
    out["L0"] = track(gt.actions, grid)
    own = _run_dir(clip) / f"{clip}.funscript"
    if own.exists():
        out["own"] = track(json.loads(own.read_text())["actions"], grid)
    return out


def cover_text(clip: str, s: Series, wins: list[dict], end: float, ratio: float, min_stroke: float) -> str:
    cov = lambda x: float((~np.isnan(x)).sum() * STEP_MS / 1000)  # noqa: E731
    seg_s = sum(len(w["t"]) for w in wins) * 0  # (kept for symmetry)
    strict = 0.0
    both = 0.0
    for w in wins:
        step = float(np.median(np.diff(w["t"]))) / 1000 if len(w["t"]) > 1 else 0.5
        both += len(w["t"]) * step
        strict += float(((w["ratio"] >= 0.8) & (w["len"] >= 0.015)).sum() * step)
    del seg_s
    st = s.stroke
    return (f"{clip:5s} {end:5.0f} s | both boxes (windows) {both:5.1f} s {both / end * 100:4.1f}% | usable stroke tilt "
            f"{cov(st):5.1f} s {cov(st) / end * 100:4.1f}% (ratio>=0.8, stroke>=0.015: {strict:5.1f} s) | aspect "
            f"{cov(s.aspect):5.1f} s {cov(s.aspect) / end * 100:4.1f}%")


def spread_text(s: Series) -> str:
    out = []
    for name, x in (("stroke", s.stroke), ("mean", s.mean), ("aspect", s.aspect)):
        v = x[~np.isnan(x)]
        out.append(f"{name} change sd {v.std():5.2f} range {np.ptp(v) if len(v) else 0:6.2f}" if len(v) else f"{name} -")
    return "; ".join(out)


def cover(clips: list[str], source: str, args) -> None:
    tot = np.zeros(4)
    for clip in clips:
        try:
            s, wins, end = build_series(clip, source, *args)
        except FileNotFoundError:
            print(f"{clip}: no boxes for source {source}")
            continue
        print(cover_text(clip, s, wins, end, args[2], args[3]))
        print("      " + spread_text(s))
        valid = np.concatenate([w["stroke"][w["ok"]] for w in wins]) if wins else np.array([])
        if len(valid):
            tilt = np.mod(valid + 180, 360) - 180
            near_v = (np.abs(np.abs(tilt) - 180) < 30) | (np.abs(tilt) < 30)
            print(f"      usable windows' absolute stroke tilt: |tilt|<30 or >150 (vertical) {near_v.mean() * 100:.0f}%, "
                  f"median {np.median(tilt):+.0f}")
        tot += [end, (~np.isnan(s.stroke)).sum() * STEP_MS / 1000, (~np.isnan(s.aspect)).sum() * STEP_MS / 1000,
                sum(len(w["t"]) for w in wins) * 0.5]
    print(f"== total {tot[0]:.0f} s: usable stroke tilt {tot[1]:.1f} s ({tot[1] / max(tot[0], 1) * 100:.1f}%), aspect "
          f"{tot[2]:.1f} s ({tot[2] / max(tot[0], 1) * 100:.1f}%)")


def _stats(clip: str, s: Series, man: dict[str, np.ndarray]) -> list[dict]:
    rows = []
    for cue in CUES:
        for absolute in (False, True):
            if cue == "mean" and absolute:
                continue
            x = getattr(s, cue + ("_abs" if absolute else ""))
            used = ~np.isnan(x)
            name = cue + ("_abs" if absolute else "")
            for ax in AXES:
                if ax not in man:
                    continue
                g = man[ax]
                gs = smooth(g, SLOW_S)
                r = best_corr(x, gs)
                row = {"clip": clip, "cue": name, "axis": ax, "n": int(used.sum()), "r": r,
                       "ch95": chance95(x, gs) if used.sum() >= 100 else float("nan"),
                       "sd_in": float(g[used].std()) if used.any() else float("nan"),
                       "sd_out": float(g[~used].std()) if (~used).any() else float("nan"),
                       "off_in": float((np.abs(g[used] - 50) > 3).sum() * STEP_MS / 1000),
                       "off_out": float((np.abs(g[~used] - 50) > 3).sum() * STEP_MS / 1000)}
                if not absolute:
                    both = used & (np.abs(g - 50) > 3) & (np.abs(x) > MIN_DELTA[cue])
                    row["sign_n"] = float(both.sum() * STEP_MS / 1000)
                    row["sign_ok"] = float((np.sign(x[both]) == np.sign(g[both] - 50)).sum() * STEP_MS / 1000)
                rows.append(row)
    return rows


def _fit(xs: list[np.ndarray], gs: list[np.ndarray]) -> float:
    num = sum(float((x * (g - 50)).sum()) for x, g in zip(xs, gs))
    den = sum(float((x * x).sum()) for x in xs)
    return num / den if den > 0 else 0.0


def report(clips: list[str], source: str, args, label: str = "") -> None:
    data = {}
    for clip in clips:
        try:
            s, wins, end = build_series(clip, source, *args)
        except FileNotFoundError:
            print(f"{clip}: no boxes for source {source}")
            continue
        data[clip] = (s, manual(clip, end))
        print(cover_text(clip, s, wins, end, args[2], args[3]))
    allrows = []
    for clip, (s, man) in data.items():
        allrows += _stats(clip, s, man)
    print(f"\n== per clip, per cue and axis ({label or source}): n = seconds covered, r with ch95 (shifted-cue 95th "
          f"percentile of |r|), sd of the hand-made axis inside/outside the covered stretches, seconds off 50 by "
          f"more than 3 inside/outside, sign agreement seconds")
    for r in allrows:
        if r["n"] == 0:
            continue
        sign = f"sign {r['sign_ok']:5.1f}/{r['sign_n']:5.1f}s" if "sign_n" in r else " " * 18
        print(f"{r['clip']:5s} {r['cue']:10s} {r['axis']}  n {r['n'] * STEP_MS / 1000:6.1f}s  r {r['r']:+.2f} "
              f"(ch95 {r['ch95']:.2f})  sd in {r['sd_in']:5.2f} out {r['sd_out']:5.2f}  off50 in {r['off_in']:5.1f}s "
              f"out {r['off_out']:6.1f}s  {sign}")
    print(f"\n== leave-one-clip-out mapping axis = 50 + k * change (MAE over the held-out clip's covered samples; "
          f"const = 50; stroke = 50 - gain * the run's stroke for R2/L1); pooled over clips with covered samples")
    for cue in CUES:
        for ax in AXES:
            tot = {"n": 0, "map": 0.0, "const": 0.0, "stroke": 0.0, "nstroke": 0}
            ks, parts = [], []
            for clip, (s, man) in data.items():
                x = getattr(s, cue)
                if ax not in man or (~np.isnan(x)).sum() < 30:
                    continue
                parts.append(clip)
            for held in parts:
                s, man = data[held]
                x = getattr(s, cue)
                used = ~np.isnan(x)
                others = [c for c in parts if c != held]
                if not others:
                    continue
                k = _fit([getattr(data[c][0], cue)[~np.isnan(getattr(data[c][0], cue))] for c in others],
                         [data[c][1][ax][~np.isnan(getattr(data[c][0], cue))] for c in others])
                ks.append(k)
                g = man[ax][used]
                pred = np.clip(50 + k * x[used], 0, 100)
                tot["n"] += len(g)
                tot["map"] += float(np.abs(pred - g).sum())
                tot["const"] += float(np.abs(50 - g).sum())
                if ax in PITCH_GAIN and "own" in man:
                    tot["stroke"] += float(np.abs(np.clip(50 - PITCH_GAIN[ax] * man["own"][used], 0, 100) - g).sum())
                    tot["nstroke"] += len(g)
            if tot["n"] == 0:
                continue
            n = tot["n"]
            line = (f"{cue:7s} {ax}  clips {len(parts)} ({','.join(parts)})  n {n * STEP_MS / 1000:6.1f}s  MAE map "
                    f"{tot['map'] / n:6.2f}  const {tot['const'] / n:6.2f}")
            if tot["nstroke"]:
                line += f"  stroke-derived {tot['stroke'] / tot['nstroke']:6.2f}"
            line += "  k per fold " + ",".join(f"{k:+.2f}" for k in ks)
            print(line)
    # the per-clip slope and r of the pooled fit, for sign consistency across clips
    print("\n== per clip: least-squares slope k (points per degree; aspect: per log unit) and r of the change against the axis")
    for cue in CUES:
        for ax in AXES:
            cells = []
            for clip, (s, man) in data.items():
                x = getattr(s, cue)
                used = ~np.isnan(x)
                if ax in man and used.sum() >= 30 and man[ax][used].std() > 0.5:
                    cells.append(f"{clip} k{_fit([x[used]], [man[ax][used]]):+.2f} r{corr(x[used], man[ax][used]):+.2f}")
            if cells:
                print(f"{cue:7s} {ax}: " + " | ".join(cells))
    # the angle against the independent aspect cue
    xs, ys = [], []
    for clip in data:
        s = data[clip][0]
        ok = ~np.isnan(s.stroke_abs) & ~np.isnan(s.aspect_abs)
        xs.append(np.abs(np.sin(np.radians(s.stroke_abs[ok])))), ys.append(s.aspect_abs[ok])
    if xs and sum(len(x) for x in xs):
        x, y = np.concatenate(xs), np.concatenate(ys)
        print(f"\n== sanity: |sin(stroke tilt)| (0 vertical, 1 horizontal) against the penis box's log(h/w): r "
              f"{corr(x, y):+.2f} over {len(x) * STEP_MS / 1000:.0f} s (negative = the two cues agree)")


def heldout(clips: list[str], train: list[str], source: str, args) -> None:
    """The per-clip numbers of `report` for held-out clips, the mapping's k fitted only on the train clips."""
    data = {c: (lambda s_e: (s_e[0], manual(c, s_e[2])))(build_series(c, source, *args)) for c in train + clips}
    for clip in clips:
        s, man = data[clip]
        print(f"{clip}: covered stroke tilt {(~np.isnan(s.stroke)).sum() * STEP_MS / 1000:.1f} s, aspect "
              f"{(~np.isnan(s.aspect)).sum() * STEP_MS / 1000:.1f} s of {len(s.grid) * STEP_MS / 1000:.0f} s")
        for row in _stats(clip, s, man):
            if row["n"] and row["cue"] in CUES:
                sign = f"sign {row['sign_ok']:5.1f}/{row['sign_n']:5.1f}s" if "sign_n" in row else ""
                print(f"  {row['cue']:7s} {row['axis']}  n {row['n'] * STEP_MS / 1000:5.1f}s r {row['r']:+.2f} (ch95 "
                      f"{row['ch95']:.2f}) sd in {row['sd_in']:5.2f} out {row['sd_out']:5.2f} off50 in "
                      f"{row['off_in']:5.1f}s out {row['off_out']:5.1f}s {sign}")
        for cue in CUES:
            x = getattr(s, cue)
            used = ~np.isnan(x)
            for ax in AXES:
                if ax not in man or used.sum() < 30:
                    continue
                ok = [c for c in train if ax in data[c][1] and (~np.isnan(getattr(data[c][0], cue))).sum() >= 30]
                k = _fit([getattr(data[c][0], cue)[~np.isnan(getattr(data[c][0], cue))] for c in ok],
                         [data[c][1][ax][~np.isnan(getattr(data[c][0], cue))] for c in ok])
                g = man[ax][used]
                line = (f"  map {cue:7s} {ax} k {k:+.2f} (train {','.join(ok)}): MAE {np.abs(np.clip(50 + k * x[used], 0, 100) - g).mean():6.2f}"
                        f"  const {np.abs(50 - g).mean():6.2f}")
                if ax in PITCH_GAIN and "own" in man:
                    line += f"  stroke-derived {np.abs(np.clip(50 - PITCH_GAIN[ax] * man['own'][used], 0, 100) - g).mean():6.2f}"
                print(line)


def main() -> None:
    if len(sys.argv) < 3 or sys.argv[1] not in ("detect", "cover", "report", "heldout"):
        raise SystemExit(__doc__)
    argv = sys.argv[2:]

    def opt(name: str, default: float) -> float:
        if name in argv:
            i = argv.index(name)
            v = float(argv[i + 1])
            del argv[i:i + 2]
            return v
        return default

    window, step, ratio, min_stroke = opt("--window", 3.0), opt("--step", 0.5), opt("--ratio", 0.6), opt("--min-stroke", 0.01)
    source = "saved"
    if "--source" in argv:
        i = argv.index("--source")
        source = argv[i + 1]
        del argv[i:i + 2]
    train: list[str] = []
    if "--train" in argv:
        i = argv.index("--train")
        train = argv[i + 1].split(",")
        del argv[i:i + 2]
    label = ""
    if "--label" in argv:
        i = argv.index("--label")
        label = argv[i + 1]
        del argv[i:i + 2]
    args = (window, step, ratio, min_stroke)
    {"detect": lambda: detect(argv), "cover": lambda: cover(argv, source, args),
     "report": lambda: report(argv, source, args, label), "heldout": lambda: heldout(argv, train, source, args)}[sys.argv[1]]()


if __name__ == "__main__":
    main()
