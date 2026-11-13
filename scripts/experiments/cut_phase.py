"""Offline: does the stroke rhythm carry on over a cut, and does that tell which side is upside down? (2026-11-14)

At a hard cut inside one action the strokes usually carry on. With the half-stroke time h before the cut, the first
turning point after it should be a peak or a trough according to how many half-strokes fit in between. If the output's
first turning point after the cut is the other kind, one of the two scenes may be upside down.

Per cut between two flow scenes of different shots, each with at least 3 turning points near the cut, the half-stroke
times on both sides within `tol`, and the gap a clear whole number of half-strokes (off by at most `frac`):
  script   how often the hand-made script itself keeps the rhythm over the cut (the cue's ceiling)
  output   how often "kept / broken" in the output agrees with the truth (both scenes the same way: r_a * r_b > 0,
           both |r| >= 0.3), against always saying "kept"

usage: uv run python scripts/experiments/cut_phase.py OUT_RUN CLIPS   (never the held-out groups)
"""

import json
import sys
from pathlib import Path

import numpy as np

from funscript_gen.pipeline import load_analysis
from funscript_gen.validate import clips, load_manifest


def turns(t: np.ndarray, p: np.ndarray) -> list[tuple[float, int]]:
    """(time, +1 peak / -1 trough) of the points where the direction changes."""
    out = []
    for k in range(1, len(p) - 1):
        a, b = p[k] - p[k - 1], p[k + 1] - p[k]
        if a * b < 0:
            out.append((float(t[k]), 1 if a > 0 else -1))
    return out


def kept(before: list[tuple[float, int]], after: list[tuple[float, int]], tol: float, frac: float) -> bool | None:
    """Whether the rhythm before the cut predicts the kind of the first turning point after it; None: no clear answer."""
    if len(before) < 3 or len(after) < 3:
        return None
    ha = float(np.median(np.diff([x[0] for x in before[-4:]])))
    hb = float(np.median(np.diff([x[0] for x in after[:4]])))
    if ha <= 0 or hb <= 0 or not 1 / tol <= ha / hb <= tol:
        return None
    h = (ha + hb) / 2
    n = (after[0][0] - before[-1][0]) / h
    if n > 6 or abs(n - round(n)) > frac:
        return None
    return after[0][1] == before[-1][1] * (-1) ** round(n)


def main(run: str, selection: str, tol: float = 1.3, frac: float = 0.25) -> None:
    chosen = clips(load_manifest(), selection)
    assert not any(c.group.startswith("holdout") for c in chosen), "held-out clips"
    tally: dict[str, dict[str, int]] = {}
    for c in chosen:
        base = Path(run) / "default"
        scored = json.load(open(Path(run) / "results.json"))["configs"]["default"]["clips"][c.name]["scenes"]
        plans = load_analysis(base / f"{c.name}.analysis.pkl").plans
        series = {}
        for tag, path in (("out", base / f"{c.name}.funscript"), ("ref", c.reference)):
            acts = json.load(open(path))["actions"]
            series[tag] = turns(np.array([a["at"] for a in acts], float), np.array([a["pos"] for a in acts], float))
        g = tally.setdefault(c.group, dict(cuts=0, ref_n=0, ref_kept=0, out_n=0, agree=0, same=0, opp=0, opp_found=0,
                                           said_broken=0))
        for (pa, a), (pb, b) in zip(zip(plans, scored), zip(plans[1:], scored[1:])):
            if pb.scene.continued or a["mode"] != "flow" or b["mode"] != "flow" or pa.skip or pb.skip:
                continue
            g["cuts"] += 1
            side = lambda tag, s: [x for x in series[tag] if s["start_ms"] <= x[0] < s["end_ms"]]  # noqa: E731
            k = kept(side("ref", a), side("ref", b), tol, frac)
            if k is not None:
                g["ref_n"] += 1
                g["ref_kept"] += k
            k = kept(side("out", a), side("out", b), tol, frac)
            ra, rb = a.get("r"), b.get("r")
            if k is None or ra is None or rb is None or abs(ra) < 0.3 or abs(rb) < 0.3:
                continue
            same = ra * rb > 0
            g["out_n"] += 1
            g["agree"] += k == same
            g["same"] += same
            g["opp"] += not same
            g["opp_found"] += (not same) and (not k)
            g["said_broken"] += not k
    for name, g in tally.items():
        print(f"{name}: {g['cuts']} cuts; script keeps the rhythm at {g['ref_kept']}/{g['ref_n']} of the clear ones; "
              f"output: cue right at {g['agree']}/{g['out_n']} (always 'kept' would be right at {g['same']}), "
              f"opposite pairs found {g['opp_found']}/{g['opp']}, said 'broken' {g['said_broken']} times")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
