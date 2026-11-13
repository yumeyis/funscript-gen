"""Offline: do the pictures themselves carry the strokes that the optical flow misses? (2026-11-14)

The pipeline integrates a velocity (the first principal component of the Farneback flow in one region). Flat-shaded
animation with few drawings per cycle gives that little to measure. Here each flow scene's frames are read again as
small grey pictures (the region the run used, and the whole frame), every pixel's slow drift is removed, and the
principal components of the pictures over time are taken as candidate position signals: a state seen in each frame,
nothing integrated. Per scene, against the hand-made script's position (drift removed the same way, +-100 ms):

  flow    the |correlation| of the signal the run used (debug.json `raw`)
  pc1     the pictures' first component
  tempo   of the first K components, the one with the clearest tempo (looks at no script)
  best    the best single component (looks at the script: an upper bound)
  ridge   a ridge regression from the K components, fitted on one half of the scene and tested on the other
  recur   how strongly frames come back (median over frames of the best picture correlation with a frame at least
          0.3 s away): close to 1 in looped animation
  knn     is the script a function of the picture at all? Each frame's script position is predicted from the script at
          the 3 frames that look most like it (at least 0.3 s away); the correlation of that with the script. Not
          linear, so an upper bound for anything that reads a position off single frames. `knn_out`: the same for the
          run's own signal (how far the measured motion is a function of the picture)

usage: uv run python scripts/experiments/appearance_signal.py OUT_RUN CLIPS OUT.json [--workers 5]
       uv run python scripts/experiments/appearance_signal.py report OUT.json
Never give it the held-out groups.
"""

import json
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from scipy.ndimage import uniform_filter1d

K = 8
SIDE = 32
MIN_S = 6.0
FPS = 30.0


def detrend(x: np.ndarray, seconds: float = 3.0) -> np.ndarray:
    return x - uniform_filter1d(x, max(3, round(seconds * FPS)), axis=0, mode="nearest")


def lag_corr(a: np.ndarray, b: np.ndarray, lags: int = 3) -> float:
    """The correlation of largest size within +-`lags` frames, signed."""
    best = 0.0
    for lag in range(-lags, lags + 1):
        x = a[max(0, lag): len(a) + min(0, lag)]
        y = b[max(0, -lag): len(b) + min(0, -lag)]
        if x.std() > 1e-9 and y.std() > 1e-9:
            r = float(np.corrcoef(x, y)[0, 1])
            if abs(r) > abs(best):
                best = r
    return best


def components(pics: np.ndarray) -> np.ndarray:
    """(T, K) time courses of the first K principal components of the (T, h, w) pictures, drift removed per pixel."""
    x = pics.reshape(len(pics), -1).astype(np.float32)
    x = x - x.mean(axis=1, keepdims=True)  # brightness flicker
    x = detrend(x)
    u, s, _ = np.linalg.svd(x - x.mean(axis=0), full_matrices=False)
    return u[:, :K] * s[:K]


def recurrence(pics: np.ndarray, min_gap: int = 9) -> float:
    x = pics.reshape(len(pics), -1).astype(np.float32)
    x = x - x.mean(axis=1, keepdims=True)
    x /= np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-6)
    c = x @ x.T
    i = np.arange(len(x))
    c[np.abs(i[:, None] - i[None]) < min_gap] = -1.0
    return float(np.median(c.max(axis=1)))


def knn_oracle(pics: np.ndarray, y: np.ndarray, k: int = 3, min_gap: int = 9) -> float:
    x = pics.reshape(len(pics), -1).astype(np.float32)
    x = x - x.mean(axis=1, keepdims=True)
    x /= np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-6)
    c = x @ x.T
    i = np.arange(len(x))
    c[np.abs(i[:, None] - i[None]) < min_gap] = -2.0
    near = np.argpartition(-c, k, axis=1)[:, :k]
    return lag_corr(y[near].mean(axis=1), y, 0)


def ridge_cv(feats: np.ndarray, y: np.ndarray, alpha: float = 0.1) -> float:
    n, half, cs = len(y), len(y) // 2, []
    for tr, te in ((slice(0, half), slice(half, n)), (slice(half, n), slice(0, half))):
        mu, sd = feats[tr].mean(0), feats[tr].std(0) + 1e-9
        a, b = (feats[tr] - mu) / sd, (feats[te] - mu) / sd
        w = np.linalg.solve(a.T @ a + alpha * len(a) * np.eye(a.shape[1]), a.T @ (y[tr] - y[tr].mean()))
        cs.append(lag_corr(b @ w, y[te], 0))
    return float(np.mean(cs))


def _clip(task):
    import cv2

    cv2.setNumThreads(1)
    from funscript_gen.signal.process import dominant_tempo
    from funscript_gen.validate import clips, load_manifest
    from funscript_gen.video.decoder import iter_frames

    run, name = task
    c = clips(load_manifest(), name)[0]
    scenes = json.load(open(Path(run) / "default" / f"{name}.debug.json"))["scenes"]
    acts = json.load(open(c.reference))["actions"]
    mt, mp = np.array([a["at"] for a in acts], float), np.array([a["pos"] for a in acts], float)
    rows = []
    for k, s in enumerate(scenes):
        t0, t1 = s["start_ms"], s["end_ms"]
        if s["mode"] != "flow" or s["skip"] or t1 - t0 < MIN_S * 1000 or not s.get("raw"):
            continue
        sel = (mt >= t0) & (mt <= t1)
        if sel.sum() < 8 or np.percentile(mp[sel], 90) - np.percentile(mp[sel], 10) < 10:
            continue  # the script hardly moves here
        ts, roi_pics, all_pics = [], [], []
        x1, y1, x2, y2 = s["roi"] or (0.0, 0.0, 1.0, 1.0)
        for f in iter_frames(c.video, target_fps=FPS, max_side=320, start_ms=t0, end_ms=t1):
            if f.t_ms >= t1:
                break
            g = cv2.cvtColor(f.image, cv2.COLOR_BGR2GRAY)
            h, w = g.shape
            crop = g[int(y1 * h): max(int(y2 * h), int(y1 * h) + 2), int(x1 * w): max(int(x2 * w), int(x1 * w) + 2)]
            roi_pics.append(cv2.resize(crop, (SIDE, SIDE), interpolation=cv2.INTER_AREA))
            all_pics.append(cv2.resize(g, (48, 27), interpolation=cv2.INTER_AREA))
            ts.append(f.t_ms)
        if len(ts) < MIN_S * FPS * 0.8:
            continue
        t = np.array(ts)
        ref = detrend(np.interp(t, mt, mp))
        flow = detrend(np.interp(t, np.array(s["t_ms"], float), np.nan_to_num(np.array(s["raw"], float))))
        row = dict(clip=name, group=c.group, scene=k, sec=(t1 - t0) / 1000, tempo=s["tempo_hz"],
                   flow=lag_corr(flow, ref))
        for tag, pics in (("roi", np.stack(roi_pics)), ("all", np.stack(all_pics))):
            pcs = components(pics)
            rs = [lag_corr(pcs[:, j], ref) for j in range(pcs.shape[1])]
            shares = [dominant_tempo(pcs[:, j], FPS, 0.5, 6.0)[1] for j in range(min(4, pcs.shape[1]))]
            row[tag] = dict(pc1=rs[0], tempo=rs[int(np.argmax(shares))], best=max(rs, key=abs),
                            ridge=ridge_cv(pcs, ref), recur=recurrence(pics),
                            knn=knn_oracle(pics, ref), knn_out=knn_oracle(pics, flow),
                            agree=lag_corr(pcs[:, 0], flow))
        rows.append(row)
    return rows


def report(path: str) -> None:
    rows = json.load(open(path))
    med = lambda v: float(np.median(v)) if len(v) else float("nan")  # noqa: E731
    for label, sel in (("all scenes", lambda r: True), ("flow |r| < 0.3", lambda r: abs(r["flow"]) < 0.3),
                       ("flow |r| >= 0.3", lambda r: abs(r["flow"]) >= 0.3),
                       ("no tempo", lambda r: r["tempo"] is None), ("tempo", lambda r: r["tempo"] is not None)):
        for group in ("dev", "test", "dev2", None):
            g = [r for r in rows if sel(r) and (group is None or r["group"] == group)]
            if not g:
                continue
            line = f"{label:16s} {group or 'all':5s} n={len(g):4d} flow {med([abs(r['flow']) for r in g]):.2f}"
            for tag in ("roi", "all"):
                a = [r[tag] for r in g]
                line += (f" | {tag}: pc1 {med([abs(x['pc1']) for x in a]):.2f} tempo {med([abs(x['tempo']) for x in a]):.2f}"
                         f" best {med([abs(x['best']) for x in a]):.2f} ridge {med([x['ridge'] for x in a]):.2f}"
                         f" recur {med([x['recur'] for x in a]):.2f}"
                         f" knn {med([x['knn'] for x in a]):.2f} (>=0.5: {np.mean([x['knn'] >= 0.5 for x in a]):.0%})"
                         f" knn_out {med([x['knn_out'] for x in a]):.2f}"
                         f" pc1>flow {np.mean([abs(x['pc1']) > abs(r['flow']) for x, r in zip(a, g)]):.0%}"
                         f" ridge>=0.5 {np.mean([x['ridge'] >= 0.5 for x in a]):.0%}")
            print(line)


if __name__ == "__main__":
    if sys.argv[1] == "report":
        report(sys.argv[2])
    else:
        from funscript_gen.validate import clips, load_manifest

        run, selection, out = sys.argv[1:4]
        workers = int(sys.argv[sys.argv.index("--workers") + 1]) if "--workers" in sys.argv else 5
        names = [c.name for c in clips(load_manifest(), selection)]
        assert not any(c.group.startswith("holdout") for c in clips(load_manifest(), selection)), "held-out clips"
        rows = []
        with Pool(workers) as pool:
            for part in pool.imap_unordered(_clip, [(run, n) for n in names]):
                rows += part
                print(len(rows), "scenes", flush=True)
        Path(out).write_text(json.dumps(rows))
        report(out)
