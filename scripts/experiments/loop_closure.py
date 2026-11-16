"""N2 (PLAN 2026-11-16): close the loops of a looped animation instead of integrating the flow and removing drift.

The pipeline integrates the per-frame velocity of the main flow component and removes everything slower than 3 s
(`flow.integrate`): drift is cut away, and so are real slow movements. Flat animation shows the same few drawings
again and again, so a frame that looks like an earlier one is at the same position. Here that is used as a constraint
(a pose graph with loop closures): the positions p_t minimise

    sum_t (p[t+1] - p[t] - v[t])^2  +  lam * sum over similar pairs (p[t] - p[s])^2,

v the velocity the run used (first principal component, same region and sign), the pairs frames at least 0.3 s apart
whose small grey pictures of the region correlate above `tau` (the `k` best matches per frame). No detrending is
needed; the solution is compared with the hand-made script the same way the earlier experiments did (both drift
removed, |r| within +-3 frames). Per scene:

  flow     the run's own signal (debug.json `raw`)       int   the plain integral of v, detrended (no filter)
  closed.. the loop-closed solution for each (tau, lam)  err   the loop-closure inconsistency of the plain integral
                                                              (rms of P[t]-P[s] over the pairs / std P), a number that
                                                              looks at no script
  oracle   decidable.py's value for the scene (is the script a function of the picture at all)

usage: uv run python scripts/experiments/loop_closure.py OUT_RUN CLIPS OUT.json [--workers 5]
       uv run python scripts/experiments/loop_closure.py report OUT.json
Never give it the held-out groups.
"""

import json
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from scipy.ndimage import uniform_filter1d

FPS = 30.0
SIDE = 32
MIN_GAP = 9
K = 3
# (picture normalisation, correlation threshold): "raw" the small grey picture as it is, "z" every pixel standardised over
# the scene first (the still background no longer dominates the correlation, only what moves counts)
SIMS = (("raw", 0.99), ("z", 0.8), ("z", 0.9))
LAMS = (1.0, 10.0, 100.0)


def detrend(x: np.ndarray, seconds: float = 3.0) -> np.ndarray:
    return x - uniform_filter1d(x, max(3, round(seconds * FPS)), axis=0, mode="nearest")


def lag_corr(a: np.ndarray, b: np.ndarray, lags: int = 3) -> float:
    best = 0.0
    for lag in range(-lags, lags + 1):
        x = a[max(0, lag): len(a) + min(0, lag)]
        y = b[max(0, -lag): len(b) + min(0, -lag)]
        if x.std() > 1e-9 and y.std() > 1e-9:
            r = float(np.corrcoef(x, y)[0, 1])
            if abs(r) > abs(best):
                best = r
    return best


def similar_pairs(pics: np.ndarray, tau: float, mode: str = "raw", k: int = K) -> list[tuple[int, int]]:
    """Frame pairs (t, s), s - t >= MIN_GAP, that look the same: the k best matches of each frame above `tau`."""
    x = pics.reshape(len(pics), -1).astype(np.float32)
    x = x - x.mean(axis=1, keepdims=True)
    if mode == "z":
        x = (x - x.mean(axis=0)) / (x.std(axis=0) + 2.0)
    x /= np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-6)
    c = x @ x.T
    i = np.arange(len(x))
    c[np.abs(i[:, None] - i[None]) < MIN_GAP] = -2.0
    pairs = set()
    for t in range(len(x)):
        near = np.argpartition(-c[t], k)[:k] if len(x) > k else np.arange(len(x))
        for s in near:
            if c[t, s] >= tau:
                pairs.add((min(t, int(s)), max(t, int(s))))
    return sorted(pairs)


def solve(v: np.ndarray, pairs: list[tuple[int, int]], lam: float) -> np.ndarray:
    """Positions with p[t+1] - p[t] ~ v[t] (v[t]: the velocity of frame t+1) and p[t] ~ p[s] for the pairs."""
    n = len(v) + 1
    rows = [(t, t + 1, 1.0, v[t]) for t in range(n - 1)] + [(t, s, lam ** 0.5, 0.0) for t, s in pairs]
    a = np.zeros((len(rows) + 1, n))
    b = np.zeros(len(rows) + 1)
    for r, (t, s, w, d) in enumerate(rows):
        a[r, t], a[r, s], b[r] = -w, w, w * d
    a[-1, 0] = 1e-3  # the offset is free: pin it softly
    return np.linalg.lstsq(a, b, rcond=None)[0]


def _clip(task):
    import cv2

    cv2.setNumThreads(1)
    from funscript_gen import decidable
    from funscript_gen.tracking.flow import FlowTracker, integrate
    from funscript_gen.validate import clips, load_manifest
    from funscript_gen.video.decoder import iter_frames

    run, name = task
    c = clips(load_manifest(), name)[0]
    scenes = json.load(open(Path(run) / f"{name}.debug.json"))["scenes"]
    acts = json.load(open(c.reference))["actions"]
    mt, mp = np.array([a["at"] for a in acts], float), np.array([a["pos"] for a in acts], float)
    oracles = decidable.scene_oracles(c.video, c.reference, scenes)
    rows = []
    for k, s in enumerate(scenes):
        if not decidable.eligible(s, mt, mp):
            continue
        t0, t1 = s["start_ms"], s["end_ms"]
        roi = tuple(s["roi"]) if s.get("roi") else None
        direction = tuple(s["direction"]) if s.get("direction") else None
        tracker = FlowTracker(None, flow_width=480)
        ts, pics = [], []
        x1, y1, x2, y2 = roi or (0.0, 0.0, 1.0, 1.0)
        for f in iter_frames(c.video, target_fps=FPS, max_side=480, start_ms=t0, end_ms=t1):
            if f.t_ms >= t1:
                break
            tracker.update(f.t_ms, f.image)
            g = cv2.cvtColor(f.image, cv2.COLOR_BGR2GRAY)
            h, w = g.shape
            crop = g[int(y1 * h): max(int(y2 * h), int(y1 * h) + 2), int(x1 * w): max(int(x2 * w), int(x1 * w) + 2)]
            pics.append(cv2.resize(crop, (SIDE, SIDE), interpolation=cv2.INTER_AREA))
            ts.append(f.t_ms)
        if len(ts) < 6 * FPS * 0.8:
            continue
        t = np.array(ts)
        v = tracker.velocity("auto", direction, roi)
        ref_full = np.interp(t, mt, mp)
        ref_full = ref_full - ref_full.mean()
        ref = detrend(ref_full)
        dbg = detrend(np.interp(t, np.array(s["t_ms"], float), np.nan_to_num(np.array(s["raw"], float))))
        plain = integrate(v, 3.0, FPS)
        sign = 1.0 if lag_corr(plain, dbg) >= 0 else -1.0  # the run's direction (it may have flipped the scene)
        v = sign * v
        plain = sign * plain
        pics = np.stack(pics)
        row = {"clip": name, "group": c.group, "scene": k, "sec": (t1 - t0) / 1000, "tempo": s["tempo_hz"],
               "oracle": oracles.get(k), "flow": lag_corr(dbg, ref), "int": lag_corr(plain, ref),
               "flow_full": lag_corr(dbg, ref_full), "int_full": lag_corr(plain, ref_full)}
        for mode, tau in SIMS:
            tag = f"{mode}{tau}"
            pairs = similar_pairs(pics, tau, mode)
            row[f"pairs_{tag}"] = len(pairs) / len(pics)
            p0 = np.cumsum(v)
            row[f"err_{tag}"] = (float(np.sqrt(np.mean([(p0[a] - p0[b]) ** 2 for a, b in pairs])) / max(p0.std(), 1e-9))
                                 if pairs else None)
            for lam in LAMS:
                p = solve(v[1:], pairs, lam) if len(pairs) else np.cumsum(v)
                row[f"closed_{tag}_{lam:g}"] = lag_corr(detrend(p), ref)  # drift cut the way the run does
                row[f"closed_nodetrend_{tag}_{lam:g}"] = lag_corr(p - p.mean(), ref_full)  # slow movement kept
        rows.append(row)
    return rows


def report(path: str) -> None:
    rows = json.load(open(path))
    med = lambda v: float(np.median(v)) if len(v) else float("nan")  # noqa: E731
    keys = [k for k in rows[0] if k.startswith("closed_") and not k.startswith("closed_nodetrend_")]
    raw_keys = [k for k in rows[0] if k.startswith("closed_nodetrend_")]
    subsets = (("all scenes", lambda r: True),
               ("flow |r| < 0.3", lambda r: abs(r["flow"]) < 0.3),
               ("..and oracle >= 0.5", lambda r: abs(r["flow"]) < 0.3 and (r["oracle"] or 0) >= 0.5),
               ("flow |r| >= 0.3", lambda r: abs(r["flow"]) >= 0.3),
               ("no tempo", lambda r: r["tempo"] is None))
    for label, sel in subsets:
        g = [r for r in rows if sel(r)]
        if not g:
            continue
        print(f"{label:22s} n={len(g):3d}  |r| median: flow {med([abs(r['flow']) for r in g]):.2f}  "
              f"int {med([abs(r['int']) for r in g]):.2f}")
        print(f"    (slow movement kept, against the script as it is: flow {med([abs(r['flow_full']) for r in g]):.2f}  "
              f"int {med([abs(r['int_full']) for r in g]):.2f})")
        for k in keys + raw_keys:
            base = "flow_full" if k.startswith("closed_nodetrend_") else "flow"
            a = [abs(r[k]) for r in g]
            win = np.mean([abs(r[k]) > abs(r[base]) + 0.05 for r in g])
            lose = np.mean([abs(r[k]) < abs(r[base]) - 0.05 for r in g])
            print(f"    {k:30s} {med(a):.2f}   better than {base} by > 0.05: {win:.0%}, worse: {lose:.0%}")
    # does the closure error say anything about the quality of the run's signal?
    for mode, tau in SIMS:
        g = [r for r in rows if r.get(f"err_{mode}{tau}") is not None]
        if len(g) > 10:
            e, q = np.array([r[f"err_{mode}{tau}"] for r in g]), np.array([abs(r["flow"]) for r in g])
            lo = e <= np.median(e)
            print(f"closure error ({mode} {tau}, pairs/frame {med([r[f'pairs_{mode}{tau}'] for r in g]):.2f}, n={len(g)}): |r| of the run's signal {med(q[lo]):.2f} when error is low, "
                  f"{med(q[~lo]):.2f} when high; correlation {np.corrcoef(e, q)[0, 1]:+.2f}")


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
