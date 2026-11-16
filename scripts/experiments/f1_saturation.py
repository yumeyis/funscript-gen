"""R1 (PLAN 2026-11-16): does the fixed +-150 ms turning-point match saturate at fast tempos?

For every clip of a run it scores the output against the hand-made script four ways:
  f1      the real F1 (fixed 150 ms),
  f1_inv  the same output upside down (100 - pos): a clip whose direction is entirely wrong,
  f1_half the output shifted by half its own median same-kind turning-point interval (a half-period phase error),
  f1_ad   the F1 with a tolerance of min(150 ms, 0.3 x the reference's local same-kind interval).
A measure that tells direction/phase apart gives f1_inv and f1_half far below f1; saturation shows as f1_inv ~ f1.
Results are bucketed by the reference's turning points per second.

    uv run python scripts/experiments/f1_saturation.py out/runs/full-1112/default dev,test,dev2
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

from funscript_gen.evaluate import compare, simple_extrema
from funscript_gen.export.funscript import Action, Funscript
from funscript_gen.validate import clips, load_manifest

ADAPT = 0.3
TOL = 150.0


def _inverted(fs: Funscript) -> Funscript:
    return Funscript([Action(a.at, 100 - a.pos) for a in fs.actions], fs.inverted, fs.range, fs.metadata)


def _shifted(fs: Funscript, ms: float) -> Funscript:
    return Funscript([Action(int(a.at + ms), a.pos) for a in fs.actions if a.at + ms >= 0], fs.inverted, fs.range, fs.metadata)


def _same_kind_interval(t: np.ndarray, k: np.ndarray) -> np.ndarray:
    """Per turning point: the median gap to its same-kind neighbours (inf if it has none)."""
    out = np.full(len(t), np.inf)
    for kind in (-1, 1):
        idx = np.flatnonzero(k == kind)
        if len(idx) < 2:
            continue
        gaps = np.diff(t[idx])
        near = np.empty(len(idx))
        near[0], near[-1] = gaps[0], gaps[-1]
        near[1:-1] = np.minimum(gaps[:-1], gaps[1:])
        out[idx] = near
    return out


def adaptive_f1(ref: Funscript, pred: Funscript) -> float:
    rt, re, rk = simple_extrema(ref)
    pt, pe, pk = simple_extrema(pred, ratio=0.0, vibration=False)
    tol = np.minimum(TOL, ADAPT * _same_kind_interval(rt, rk))
    used = np.zeros(len(pt), bool)
    hits = 0
    for t0, t1, k, tl in zip(rt, re, rk, tol):
        gap = np.maximum(0.0, np.maximum(t0 - pe, pt - t1))
        cand = np.flatnonzero(~used & (pk == k) & (gap <= tl))
        if len(cand):
            used[cand[np.argmin(gap[cand])]] = True
            hits += 1
    p = hits / len(pt) if len(pt) else 0.0
    r = hits / len(rt) if len(rt) else 0.0
    return 2 * p * r / (p + r) if hits else 0.0


def main() -> None:
    run = Path(sys.argv[1])
    selection = sys.argv[2] if len(sys.argv) > 2 else "dev,test,dev2"
    rows = []
    for clip in clips(load_manifest(), selection):
        out = run / f"{clip.name}.funscript"
        if not out.exists():
            continue
        ref, pred = Funscript.load(clip.reference), Funscript.load(out)
        rt, _, rk = simple_extrema(ref)
        pt, _, pk = simple_extrema(pred, ratio=0.0, vibration=False)
        if len(rt) < 6 or len(pt) < 6:
            continue
        span_s = (rt[-1] - rt[0]) / 1000
        rate = len(rt) / max(span_s, 1.0)
        gaps = _same_kind_interval(pt, pk)
        gaps = gaps[np.isfinite(gaps)]
        same = float(np.median(gaps)) if len(gaps) else 1000.0
        rows.append({
            "clip": clip.name, "rate": rate,
            "f1": compare(ref, pred).f1,
            "f1_inv": compare(ref, _inverted(pred)).f1,
            "f1_half": compare(ref, _shifted(pred, same / 2)).f1,
            "f1_ad": adaptive_f1(ref, pred),
            "f1_ad_inv": adaptive_f1(ref, _inverted(pred)),
        })
    print(f"{len(rows)} clips")
    edges = [0, 1.5, 2.5, 3.5, 99]
    print(f"{'turns/s':>10} {'n':>3} {'F1':>6} {'inv':>6} {'half':>6} | {'F1ad':>6} {'inv':>6}  (gap F1-inv: fixed -> adaptive)")
    for lo, hi in zip(edges, edges[1:]):
        g = [r for r in rows if lo <= r["rate"] < hi]
        if not g:
            continue
        m = lambda key: float(np.mean([r[key] for r in g]))  # noqa: E731
        print(f"{lo:>4}-{hi:<5} {len(g):>3} {m('f1'):6.3f} {m('f1_inv'):6.3f} {m('f1_half'):6.3f} | "
              f"{m('f1_ad'):6.3f} {m('f1_ad_inv'):6.3f}  ({m('f1') - m('f1_inv'):.3f} -> {m('f1_ad') - m('f1_ad_inv'):.3f})")
    m = lambda key: float(np.mean([r[key] for r in rows]))  # noqa: E731
    print(f"{'all':>10} {len(rows):>3} {m('f1'):6.3f} {m('f1_inv'):6.3f} {m('f1_half'):6.3f} | {m('f1_ad'):6.3f} {m('f1_ad_inv'):6.3f}")


if __name__ == "__main__":
    main()
