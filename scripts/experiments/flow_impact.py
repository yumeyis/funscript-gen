"""N3 (PLAN 2026-11-16): does the picture's own "impact" tell which way a scene is upside down?

The sound cue (`audio.onset_phase`) says where the sound onsets fall in the stroke cycle of the output; impacts
land just before the lows of a correct scene (insertion) and the cue is the asymmetry check's backing. The picture
has the same impact: the flesh around the contact ripples right after the thrust ends, and the withdrawal does not.
The time order is the one thing that tells a stroke from its mirror image (a lag of tau and of tau + half a period
look the same), so the cue has to be an *onset* in the flow field, not a lag between two signals.

Per scene (flow, not rest or skipped, >= 3 s) the flow field is computed again (as the run did, whole frame, camera
motion = the median cell) and three onset envelopes are made from it:

  roi_res   the energy of the region's cells after the main component (PC1) is taken out: secondary motion inside it
  outside   the energy of the cells outside the region (the other body, the background that is hit)
  global    the energy of all cells

each as the positive increase of the energy (z-scored, 100 Hz like the sound's), and `audio.onset_phase` of the run's
own signal (debug `raw`, the run's direction) on it: +1 = the onsets fall at the lows, -1 = at the highs. Labels:
the scene's r against the hand-made script (|r| >= 0.3: right if r > 0). `audio` is the sound cue the run stored.
The report gives, per cue, the share of scenes it exists for, the AUC of "right" against its value, and how often its
sign agrees with the label where it is clear (|value| >= 0.2) per source series (the cue has to hold across series).

usage: uv run python scripts/experiments/flow_impact.py OUT_RUN CLIPS OUT.json [--workers 5]
       uv run python scripts/experiments/flow_impact.py report OUT.json
Never give it the held-out groups.
"""

import json
import math
import re
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from scipy.ndimage import gaussian_filter1d

FPS = 30.0
MIN_S = 3.0
ENV_FPS = 100.0
ENVELOPES = ("roi_res", "outside", "global")


def energy_series(fields: np.ndarray, roi) -> dict[str, np.ndarray]:
    """(T, rows, cols, 2) cell flow -> the per-frame energies behind the three envelopes."""
    from funscript_gen.tracking.flow import FlowTracker

    n, rows, cols, _ = fields.shape
    f = fields.astype(np.float32)
    f = f - np.median(f.reshape(n, -1, 2), axis=1)[:, None, None]
    ys, xs = FlowTracker._cells(rows, cols, tuple(roi) if roi else None)
    inside = np.zeros((rows, cols), bool)
    inside[ys, xs] = True
    x = f[:, ys, xs].reshape(n, -1)
    x = x - x.mean(axis=0)
    u, s, vt = np.linalg.svd(x, full_matrices=False)
    residual = x - np.outer(u[:, 0] * s[0], vt[0])
    sq = (f ** 2).sum(axis=3)
    out_cells = sq[:, ~inside] if (~inside).any() else np.zeros((n, 1))
    return {"roi_res": (residual ** 2).sum(axis=1) / max(residual.shape[1], 1),
            "outside": out_cells.mean(axis=1), "global": sq.mean(axis=(1, 2))}


def onset_env(energy: np.ndarray, t_ms: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The positive increase of the (square-rooted) energy, z-scored, on a 100 Hz grid."""
    e = gaussian_filter1d(np.sqrt(np.maximum(energy, 0)), 1.0)
    flux = np.maximum(0, np.diff(e, prepend=e[0]))
    grid = np.arange(t_ms[0], t_ms[-1], 1000.0 / ENV_FPS)
    env = np.interp(grid, t_ms, flux)
    return grid, (env - env.mean()) / (env.std() + 1e-9)


def _clip(task):
    import cv2

    cv2.setNumThreads(1)
    from funscript_gen.export.funscript import Funscript
    from funscript_gen.signal.audio import onset_phase
    from funscript_gen.tracking.flow import FlowTracker
    from funscript_gen.validate import SIGN_MIN_R, clips, load_manifest, scene_scores
    from funscript_gen.video.decoder import iter_frames

    run, name = task
    c = clips(load_manifest(), name)[0]
    debug = json.load(open(Path(run) / f"{name}.debug.json"))["scenes"]
    scored = scene_scores(Funscript.load(c.reference), Funscript.load(Path(run) / f"{name}.funscript"), debug)
    rows = []
    for k, (s, sc) in enumerate(zip(debug, scored)):
        t0, t1 = s["start_ms"], s["end_ms"]
        r = sc["r"]
        if (s["mode"] != "flow" or s["skip"] or s["rest"] or t1 - t0 < MIN_S * 1000 or not s.get("raw")
                or r is None or not math.isfinite(r) or abs(r) < SIGN_MIN_R or s.get("tempo_hz") is None):
            continue
        tracker = FlowTracker(None, flow_width=480)
        for f in iter_frames(c.video, target_fps=FPS, max_side=480, start_ms=t0, end_ms=t1):
            if f.t_ms >= t1:
                break
            tracker.update(f.t_ms, f.image)
        if len(tracker.t_ms) < MIN_S * FPS * 0.8:
            continue
        t = np.array(tracker.t_ms)
        energies = energy_series(np.stack(tracker.fields), s.get("roi"))
        st, sx = np.array(s["t_ms"], float), np.array([np.nan if v is None else v for v in s["raw"]], float)
        row = {"clip": name, "series": re.match(r"[A-Za-z]+", name).group(), "group": c.group, "scene": k,
               "sec": (t1 - t0) / 1000, "right": int(r > 0), "audio": s.get("audio_sign")}
        for key in ENVELOPES:
            env_t, env = onset_env(energies[key], t)
            row[key] = onset_phase(st, sx, env_t, env, 0.0)
        rows.append(row)
    return rows


def auc(score: np.ndarray, y: np.ndarray) -> float:
    pos, neg = score[y == 1], score[y == 0]
    if not len(pos) or not len(neg):
        return float("nan")
    return float((pos[:, None] > neg[None, :]).mean() + 0.5 * (pos[:, None] == neg[None, :]).mean())


def report(path: str) -> None:
    rows = json.load(open(path))
    print(f"{len(rows)} labelled scenes with a tempo, {sum(1 - r['right'] for r in rows)} wrong")
    for key in ("audio",) + ENVELOPES:
        g = [r for r in rows if r[key] is not None]
        v, y = np.array([r[key] for r in g], float), np.array([r["right"] for r in g])
        clear = np.abs(v) >= 0.2
        agree = {s: [] for s in {r["series"] for r in g}}
        for r, c in zip(g, clear):
            if c:
                agree[r["series"]].append((r[key] > 0) == bool(r["right"]))
        per_series = [np.mean(a) for a in agree.values() if len(a) >= 3]
        wrong = y == 0
        print(f"{key:8s} exists {len(g) / len(rows):.0%}  AUC(right) {auc(v, y):.3f}  "
              f"clear {clear.mean():.0%} agree {np.mean([(a > 0) == b for a, b in zip(v[clear], y[clear])]):.0%}  "
              f"series with >= 3 clear: {len(per_series)}, agree > 50%: {sum(p > 0.5 for p in per_series)}  "
              f"mean value right {v[~wrong].mean():+.2f} wrong {v[wrong].mean():+.2f}")
    both = [r for r in rows if r["audio"] is not None and r["roi_res"] is not None]
    if len(both) > 10:
        a, b = np.array([r["audio"] for r in both]), np.array([r["roi_res"] for r in both])
        print(f"audio vs roi_res on {len(both)} scenes: correlation {np.corrcoef(a, b)[0, 1]:+.2f}")


if __name__ == "__main__":
    if sys.argv[1] == "report":
        report(sys.argv[2])
    else:
        from funscript_gen.validate import clips, load_manifest

        run, selection, out = sys.argv[1:4]
        workers = int(sys.argv[sys.argv.index("--workers") + 1]) if "--workers" in sys.argv else 5
        found = clips(load_manifest(), selection)
        assert not any(c.group.startswith("holdout") for c in found), "held-out clips"
        rows = []
        with Pool(workers) as pool:
            for part in pool.imap_unordered(_clip, [(run, c.name) for c in found]):
                rows += part
                print(len(rows), "scenes", flush=True)
        Path(out).write_text(json.dumps(rows))
        report(out)
