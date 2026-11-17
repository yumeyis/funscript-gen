"""Initial penis axis and tilt coverage (PLAN 2026-11-17): how many scenes get an initial axis, from which source, and
how many tilts are clear. Coverage only, not accuracy: the other axes are not scored against hand-made scripts here.

Each clip's saved analysis (`<run>/<clip>.analysis.pkl`, the first run given that has it) is rendered with the default
settings (no video, no AI), and `roll.initial_axis` is asked of every scene. Held-out groups (`holdout*`) are left out.
The sources are the penis only: the AI's shaft, the part boxes (penis and vulva), the penis box with the flow inside it.
With --detect the scenes of an analysis made without roll that have no boxes get the head detection roll does
(pipeline.collect_roll_parts; the videos are found through validation.toml), and the coverage is told without and with it.

usage: uv run python scripts/experiments/roll_tilt.py RUN [RUN ...] [--set name=value ...] [--clips dev,test,dev2,dev3]
                                                      [--detect]
RUN is the config directory of a validation run (out/runs/NAME/default).
"""

import argparse
import collections
import dataclasses
import sys
import time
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
    ap.add_argument("--detect", action="store_true", help="detect the head boxes of scenes without boxes (needs the videos)")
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
    detected = {}
    if args.detect:
        from funscript_gen.validate import clips as manifest_clips

        videos = {c.name: c.video for c in manifest_clips(manifest, ",".join(sorted(seen)))}
        start = time.time()
        n_heads = 0
        for clip, pkl in sorted(seen.items()):
            analysis = pipeline.load_analysis(pkl)
            todo = pipeline.roll_todo(analysis.plans)
            if not todo:
                detected[clip] = analysis
                continue
            opts = pipeline.PipelineOptions()
            scan = pipeline.PartScan([], videos[clip].resolve(), opts, defer=True)
            try:
                pipeline.collect_roll_parts(analysis.plans, scan)
            finally:
                scan.close()
            n_heads += len(todo)
            detected[clip] = analysis
        print(f"head detection: {n_heads} scenes in {time.time() - start:.0f} s")
    rows = []  # (clip, plan, seconds) of every scene with a stroke, rendered
    for clip, pkl in sorted(seen.items()):
        analysis = detected.get(clip) or pipeline.load_analysis(pkl)
        result = pipeline.render(analysis, pipeline.PipelineOptions())
        for p in result.plans:
            stroke = not (p.skip or p.rest) and p.signal is not None and len(p.signal.actions) > 0
            if stroke:
                rows.append((clip, p, (p.scene.end_ms - p.scene.start_ms) / 1000))
    for label, extra in (("without the head detection", False), ("with the head detection", True)):
        if extra and not args.detect:
            break
        saved = [p.roll_parts for _, p, _ in rows]
        if not extra:
            for _, p, _ in rows:
                p.roll_parts = None
        report(label, rows, params, seen)
        for (_, p, _), parts_ in zip(rows, saved):
            p.roll_parts = parts_


def available(plan, params) -> dict:
    """Every usable source of the scene with its tilt (for the agreement between them)."""
    from funscript_gen import roll

    both = {}
    if plan.direction is not None and np.hypot(*plan.direction) >= params.min_shaft_px:
        both["ai"] = roll.tilt_of(plan.direction)
    parts = plan.parts_found or plan.roll_parts
    if (f := roll.boxes_axis(parts, params)) is not None:
        both["boxes"] = roll.tilt_of(f[0])
    if (at := roll.penis_box(parts, params)) is not None \
            and (f := roll.penis_pattern_axis(plan.sign_pattern, *at, params)) is not None:
        both["penis"] = roll.tilt_of(f[0])
    return both


def report(label: str, rows: list, params, seen: dict) -> None:
    from funscript_gen import roll

    n_scenes = collections.Counter()
    seconds = collections.Counter()
    tilts: dict[str, list[float]] = collections.defaultdict(list)
    clear = collections.Counter()
    pair: dict[tuple[str, str], list[float]] = collections.defaultdict(list)
    clear_s = 0.0
    later = collections.Counter()  # scenes whose axis comes from a window later than the scene's start, by source
    total_s = sum(dur for _, _, dur in rows)
    n_total = len(rows)
    for _, p, dur in rows:
        both = available(p, params)
        for a, b in (("ai", "boxes"), ("ai", "penis"), ("boxes", "penis")):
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
        if axis.from_ms is not None:
            later[axis.source] += 1
            later["clear"] += not axis.reason(params)
        why = axis.reason(params) or "clear"
        clear[(axis.source, why)] += 1
        if why == "clear":
            clear_s += dur
    print(f"== {label}")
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
    print(f"axis from a later window (the penis was not in sight at the start): {sum(later[s] for s in roll.SOURCES)} scenes "
          f"({', '.join(f'{s} {later[s]}' for s in roll.SOURCES)}), {later['clear']} of them with a clear tilt")
    print(f"scenes with a clear tilt (drive roll): {sum(v for (s, w), v in clear.items() if w == 'clear')} "
          f"of {n_total} ({clear_s:.0f} s, {clear_s / max(total_s, 1):.1%} of the time)")


if __name__ == "__main__":
    main(sys.argv[1:])
