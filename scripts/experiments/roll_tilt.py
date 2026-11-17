"""Initial penis axis and tilt coverage (PLAN 2026-11-17): how many scenes get an initial axis, from which source, and
how many tilts are clear. Coverage only, not accuracy: the other axes are not scored against hand-made scripts here.

Each clip's saved analysis (`<run>/<clip>.analysis.pkl`, the first run given that has it) is rendered with the default
settings (no video, no AI), and `roll.initial_axis` is asked of every scene. Held-out groups (`holdout*`) are left out.

usage: uv run python scripts/experiments/roll_tilt.py RUN [RUN ...] [--set name=value ...] [--clips dev,test,dev2,dev3]
RUN is the config directory of a validation run (out/runs/NAME/default).
"""

import argparse
import collections
import dataclasses
import sys
from pathlib import Path

import numpy as np

BINS = (10, 20, 30, 45, 90)  # |tilt| bins, degrees


def main(argv: list[str]) -> None:
    from funscript_gen import pipeline, roll
    from funscript_gen.validate import load_manifest

    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+", type=Path)
    ap.add_argument("--set", action="append", default=[], metavar="name=value")
    ap.add_argument("--clips", default="dev,test,dev2,dev3")
    args = ap.parse_args(argv)
    groups, runs = args.clips.split(","), args.runs
    fields = {f.name: type(getattr(roll.DEFAULT_PARAMS, f.name)) for f in dataclasses.fields(roll.DEFAULT_PARAMS)}
    params = dataclasses.replace(roll.DEFAULT_PARAMS, **{k: fields[k](float(v)) for k, v in (s.split("=") for s in args.set)})
    manifest = load_manifest()
    wanted = {c for g in groups for c in manifest["groups"].get(g, [])}
    seen: dict[str, Path] = {}
    for run in runs:
        for pkl in sorted(run.glob("*.analysis.pkl")):
            clip = pkl.name.removesuffix(".analysis.pkl")
            if clip in wanted and clip not in seen:
                seen[clip] = pkl
    n_scenes = collections.Counter()
    seconds = collections.Counter()
    tilts: dict[str, list[float]] = collections.defaultdict(list)
    clear = collections.Counter()
    pair: dict[tuple[str, str], list[float]] = collections.defaultdict(list)
    clear_s = 0.0
    total_s = 0.0
    n_total = 0
    for clip, pkl in sorted(seen.items()):
        result = pipeline.render(pipeline.load_analysis(pkl), pipeline.PipelineOptions())
        for p in result.plans:
            dur = (p.scene.end_ms - p.scene.start_ms) / 1000
            stroke = not (p.skip or p.rest) and p.signal is not None and len(p.signal.actions) > 0
            if not stroke:
                continue
            n_total += 1
            total_s += dur
            both = {}  # every usable source of the scene, for the agreement between them
            if p.direction is not None and np.hypot(*p.direction) >= params.min_shaft_px:
                both["ai"] = roll.tilt_of(p.direction)
            if (f := roll.boxes_axis(p.parts_found, params)) is not None:
                both["boxes"] = roll.tilt_of(f[0])
            if p.sign_pattern is not None and (f := roll.pattern_axis(p.sign_pattern, params)) is not None:
                both["flow"] = roll.tilt_of(f[0])
            for a, b in (("ai", "boxes"), ("ai", "flow"), ("boxes", "flow")):
                if a in both and b in both:
                    d = abs(both[a] - both[b])
                    pair[(a, b)].append(min(d, 180 - d))  # a line: 89 and -89 degrees are 2 apart
            axis = roll.initial_axis(p, params)
            if axis is None:
                n_scenes["none"] += 1
                seconds["none"] += dur
                continue
            n_scenes[axis.source] += 1
            seconds[axis.source] += dur
            tilts[axis.source].append(axis.tilt)
            why = axis.reason(params) or "clear"
            clear[(axis.source, why)] += 1
            if why == "clear":
                clear_s += dur
    print(f"{len(seen)} clips, {n_total} scenes with a stroke, {total_s:.0f} s")
    for source in (*roll.SOURCES, "none"):
        print(f"{source:6s} scenes {n_scenes[source]:5d} ({n_scenes[source] / max(n_total, 1):5.1%})  "
              f"seconds {seconds[source]:8.0f} ({seconds[source] / max(total_s, 1):5.1%})")
    print("tilt |deg| histogram, then the share that passes the dead band and the horizontal cut-off")
    for source in roll.SOURCES:
        a = np.abs(np.array(tilts[source]))
        if not len(a):
            continue
        counts = np.histogram(a, [0, *BINS])[0]
        print(f"{source:6s} " + " ".join(f"<={b}:{c}" for b, c in zip(BINS, counts))
              + f"  clear {clear[(source, 'clear')]} small {clear[(source, 'small')]} horizontal {clear[(source, 'horizontal')]}"
              + f"  signed mean {np.mean(tilts[source]):+.1f} deg, right/left {int((np.array(tilts[source]) > 0).sum())}/"
              f"{int((np.array(tilts[source]) < 0).sum())}")
    for (a, b), diffs in pair.items():
        print(f"{a} vs {b}: {len(diffs)} scenes have both, median difference {np.median(diffs):.1f} deg, "
              f"within 15 deg in {np.mean(np.array(diffs) <= 15):.0%}")
    print(f"scenes with a clear tilt (drive roll): {sum(v for (s, w), v in clear.items() if w == 'clear')} "
          f"of {n_total} ({clear_s:.0f} s, {clear_s / max(total_s, 1):.1%} of the time)")


if __name__ == "__main__":
    main(sys.argv[1:])
