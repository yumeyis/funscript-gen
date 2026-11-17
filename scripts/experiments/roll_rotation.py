"""Roll rotation coverage (PLAN 2026-11-17): how much of the strokes' time the penis's rotation from its initial axis
is measured, and how large the rotation is. Coverage only, not accuracy: the other axes are not scored against
hand-made scripts here.

Each clip's saved analysis (`<run>/<clip>.analysis.pkl`, the first run given that has it) is rendered with the default
settings (no video, no AI) and `roll.scene_axes` is asked of every scene with a stroke. Held-out groups (`holdout*`)
are left out. With --detect the scenes of an analysis made without roll that have no part boxes get the whole-scene
detection roll does (pipeline.collect_roll_parts; the videos are found through validation.toml, the time is printed:
run it twice to see the cost cached) and the coverage is told without and with it. With --motion the penis box's motion is computed for every scene too (pipeline.collect_roll_motion; cached on disk,
the time is printed) and the coverage is told by source: the part boxes' or the penis box's motion (the one a scene uses is
the one with more measured seconds). With --subsample the scenes with
the part check's boxes (10 per second) are also taken at 5 per second (every second sample, roll.RollParams.fps) to see
what the lower rate loses.

usage: uv run python scripts/experiments/roll_rotation.py RUN [RUN ...] [--set name=value ...] [--clips dev,test,dev2,dev3]
                                                          [--detect] [--motion] [--subsample] [--deadband DEG]
RUN is the config directory of a validation run (out/runs/NAME/default).
"""

import argparse
import dataclasses
import sys
import time
from pathlib import Path

import numpy as np

from funscript_gen import pipeline, roll

BINS = (5, 10, 20, 30, 45, 90)  # |rotation| bins, degrees


def main(argv: list[str]) -> None:
    from funscript_gen.validate import load_manifest

    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+", type=Path)
    ap.add_argument("--set", action="append", default=[], metavar="name=value")
    ap.add_argument("--clips", default="dev,test,dev2,dev3")
    ap.add_argument("--detect", action="store_true", help="detect the boxes of scenes without them (needs the videos)")
    ap.add_argument("--motion", action="store_true", help="also the penis box's motion (needs the videos)")
    ap.add_argument("--deadband", type=float, default=0.0, help="degrees of rotation below which roll is 50 (the roll_deadband setting)")
    ap.add_argument("--subsample", action="store_true", help="also the part check's boxes at every second sample")
    args = ap.parse_args(argv)
    fields = {f.name: type(getattr(roll.DEFAULT_PARAMS, f.name)) for f in dataclasses.fields(roll.DEFAULT_PARAMS)}
    params = dataclasses.replace(roll.DEFAULT_PARAMS, **{k: fields[k](float(v)) for k, v in (s.split("=") for s in args.set)})
    manifest = load_manifest()
    wanted = {c for g in args.clips.split(",") for c in manifest["groups"].get(g, [])}
    seen: dict[str, Path] = {}
    for run in args.runs:
        for pkl in sorted(run.glob("*.analysis.pkl")):
            clip = pkl.name.removesuffix(".analysis.pkl")
            if clip in wanted and clip not in seen:
                seen[clip] = pkl
    detected = {}
    if args.detect or args.motion:
        from funscript_gen.validate import clips as manifest_clips

        videos = {c.name: c.video for c in manifest_clips(manifest, ",".join(sorted(seen)))}
        start = time.time()
        n_scenes, n_seconds = 0, 0.0
        for clip, pkl in sorted(seen.items()):
            analysis = pipeline.load_analysis(pkl)
            todo = pipeline.roll_todo(analysis.plans)
            if todo or args.motion:
                scan = pipeline.PartScan([], videos[clip].resolve(), pipeline.PipelineOptions(), defer=True)
                try:
                    if args.detect:
                        pipeline.collect_roll_parts(analysis.plans, scan)
                    if args.motion:
                        pipeline.collect_roll_motion(analysis.plans, videos[clip].resolve(), pipeline.PipelineOptions(), scan)
                finally:
                    scan.close()
                n_scenes += len(todo)
                n_seconds += sum((p.scene.end_ms - p.scene.start_ms) / 1000 for p in todo)
            detected[clip] = analysis
        print(f"detection: {n_scenes} scenes ({n_seconds:.0f} s of video) in {time.time() - start:.0f} s")
    rows = []  # (clip, rendered plan, seconds) of every scene with a stroke
    for clip, pkl in sorted(seen.items()):
        result = pipeline.render(detected.get(clip) or pipeline.load_analysis(pkl), pipeline.PipelineOptions())
        for p in result.plans:
            if roll.eligible(p):
                rows.append((clip, p, (p.scene.end_ms - p.scene.start_ms) / 1000))
    for label, extra in (("without the whole-scene detection", False), ("with the whole-scene detection", True)):
        if extra and not args.detect:
            break
        saved = [(p.roll_parts, p.roll_motion) for _, p, _ in rows]
        if not extra:
            for _, p, _ in rows:
                p.roll_parts = None
                p.roll_motion = None
        report(label, rows, params, seen, args.deadband)
        if args.subsample and not extra:
            subsampled(rows, params)
        if extra and args.motion:  # the part boxes alone against the two sources
            for _, p, _ in rows:
                p.roll_motion = None
            report("the part boxes alone (without the penis box's motion)", rows, params, seen)
        for (_, p, _), (parts_, moved) in zip(rows, saved):
            p.roll_parts, p.roll_motion = parts_, moved


def level_seconds(rot, start_ms: float, end_ms: float, params, deadband: float = 0.0) -> float:
    """Seconds of the scene where the roll level (gain 1) is not 50."""
    t, y = roll.scene_level(rot, start_ms, end_ms, 1.0, params, deadband=deadband)
    step = np.diff(t, append=t[-1])
    return float(step[np.round(y) != 50].sum() / 1000)


def report(label: str, rows: list, params, seen: dict, deadband: float = 0.0) -> None:
    n_total = len(rows)
    total_s = sum(dur for _, _, dur in rows)
    print(f"== {label}")
    print(f"{len(seen)} clips, {n_total} scenes with a stroke, {total_s:.0f} s")
    by = {"parts_found": [0, 0.0, 0.0, 0.0], "roll_parts": [0, 0.0, 0.0, 0.0], "penis motion": [0, 0.0, 0.0, 0.0],
          "none": [0, 0.0, 0.0, 0.0]}
    deltas, weights = [], []
    first = {}  # source of the initial axis (informative) of the scenes without a rotation
    for _, p, dur in rows:
        axis, rot = roll.scene_axes(p, params)
        which = "none" if rot is None else "penis motion" if rot.source == "penis" else "parts_found" if p.parts_found else "roll_parts"
        row = by[which]
        row[0] += 1
        row[1] += dur
        if rot is not None:
            row[2] += rot.measured_s
            row[3] += level_seconds(rot, p.scene.start_ms, p.scene.end_ms, params, deadband)
            deltas += list(rot.delta)
            weights += [rot.step_ms / 1000] * len(rot.delta)
        else:
            first[axis.source if axis else "no axis"] = first.get(axis.source if axis else "no axis", 0) + 1
    for which, (n, dur, measured, moved) in by.items():
        print(f"{which:12s} scenes {n:5d} ({n / max(n_total, 1):5.1%})  scene seconds {dur:8.0f} ({dur / max(total_s, 1):5.1%})  "
              f"angle measured {measured:7.0f} s ({measured / max(total_s, 1):5.1%} of the strokes' time)  "
              f"roll != 50 {moved:6.0f} s ({moved / max(total_s, 1):5.1%})")
    measured = sum(r[2] for r in by.values())
    moved = sum(r[3] for r in by.values())
    print(f"total: angle measured {measured:.0f} s ({measured / max(total_s, 1):.1%}), roll != 50 for {moved:.0f} s "
          f"({moved / max(total_s, 1):.1%}); scenes without a rotation by initial-axis source: {first}")
    if deltas:
        d, w = np.abs(np.array(deltas)), np.array(weights)
        counts = np.histogram(d, [0, *BINS], weights=w)[0]
        print("rotation |deg|, seconds per bin: " + " ".join(f"<={b}:{c:.0f}" for b, c in zip(BINS, counts)))
        order = np.argsort(d)
        cum = np.cumsum(w[order]) / w.sum()
        print("rotation |deg| percentiles (by seconds): " + " ".join(
            f"p{q}={d[order][np.searchsorted(cum, q / 100)]:.1f}" for q in (50, 75, 90, 95, 99)))
        signed = np.array(deltas)
        print(f"signed: right (> {deadband:g}) {w[signed > deadband].sum():.0f} s, "
              f"left (< -{deadband:g}) {w[signed < -deadband].sum():.0f} s")


def subsampled(rows: list, params) -> None:
    """The scenes with the part check's boxes again at every second sample: the angle windows that stay, and how far the
    rotation moves."""
    full = low = both = 0.0
    diffs = []
    for _, p, _ in rows:
        if not p.parts_found:
            continue
        times, boxes, size = p.parts_found
        a = roll.rotation(p.parts_found, params)
        b = roll.rotation((times[::2], boxes[::2], size), params)
        full += a.measured_s if a else 0.0
        low += b.measured_s if b else 0.0
        if a and b:
            for t, d in zip(b.t_ms, b.delta):
                k = int(np.argmin(np.abs(a.t_ms - t)))
                if abs(a.t_ms[k] - t) <= 250:
                    both += b.step_ms / 1000
                    diffs.append(abs(float(roll.wrap_line(d - a.delta[k]))))
    print(f"-- the part check's boxes at every second sample: angle measured {full:.0f} s at 10 per second, {low:.0f} s at 5; "
          f"{both:.0f} s have both, rotation differs by median {np.median(diffs) if diffs else float('nan'):.2f} deg, "
          f"p95 {np.percentile(diffs, 95) if diffs else float('nan'):.2f} deg")


if __name__ == "__main__":
    main(sys.argv[1:])
