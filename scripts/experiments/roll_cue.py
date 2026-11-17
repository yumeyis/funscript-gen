"""Roll (R1) research (PLAN 2026-11-17): does the gated sideways-shift cue of roll.py meet the hand-made roll axis?

Hand-made roll sits at 50 almost everywhere (PLAN 2026-11-16), so the bar is a constant 50 ("rest") and the generator
writes roll only where roll.py finds a clear sideways shift of the penis against the vulva in the saved part boxes
(`ScenePlan.parts_found` of an analysis, `<run>/<clip>.analysis.pkl`). No video is read.

`diag` lists per scene what the gate sees (parts in view, segments, stroke axis ratio and length, the largest
offset in stroke lengths) so thresholds can be chosen on the dev clips. `eval` scores the generator against the
clip's hand-made R1: per clip how many seconds fire, the mean absolute error (positions) of the generator and of a
constant 50 over the whole clip and inside the fired stretches, the correlation inside the fired stretches (at lag 0
and the best within +-100 ms) and the sign agreement there (share of the fired time with the hand-made roll off 50 by
more than 3 in which the two are on the same side of 50). `fires` only counts the fired seconds, for clips without a
hand-made roll (how selective the gate is); `dist` shows how much time passes each test and how large the sideways
offsets get. Parameters of roll.RollParams can be set with `--set name=value`.

usage: uv run python scripts/experiments/roll_cue.py diag RUN:CLIP [RUN:CLIP ...] [--set name=value ...]
       uv run python scripts/experiments/roll_cue.py eval RUN:CLIP [RUN:CLIP ...] [--set name=value ...] [--gain 20]
       uv run python scripts/experiments/roll_cue.py fires RUN:CLIP [RUN:CLIP ...] [--set name=value ...]
       uv run python scripts/experiments/roll_cue.py dist RUN:CLIP [RUN:CLIP ...] [--set name=value ...]
RUN is the config directory of a validation run (out/runs/NAME/default). Never give diag or fires the held-out groups;
eval may be given a held-out clip once, with the parameters already fixed (and the use noted in holdout-log.md).
"""

import dataclasses
import sys
from pathlib import Path

import numpy as np

STEP = 100.0  # ms


def _params(args: list[str]):
    from funscript_gen.roll import DEFAULT_PARAMS

    fields = {f.name: f for f in dataclasses.fields(DEFAULT_PARAMS)}
    kw = {}
    for a in args:
        k, v = a.split("=")
        kw[k] = type(getattr(DEFAULT_PARAMS, k))(float(v))
        assert k in fields, k
    return dataclasses.replace(DEFAULT_PARAMS, **kw)


def _split(argv: list[str]):
    sets, gain, tasks, i = [], 20.0, [], 0
    while i < len(argv):
        if argv[i] == "--set":
            sets.append(argv[i + 1])
            i += 2
        elif argv[i] == "--gain":
            gain = float(argv[i + 1])
            i += 2
        else:
            tasks.append(argv[i])
            i += 1
    return tasks, _params(sets), gain


def _load(task: str):
    from funscript_gen import pipeline

    run, name = task.rsplit(":", 1)
    return name, pipeline.load_analysis(Path(run) / f"{name}.analysis.pkl")


def _scenes(analysis):
    return [p for p in analysis.plans if not p.skip and not p.rest and p.parts_found]


def diag(tasks: list[str], params) -> None:
    from funscript_gen import roll

    for task in tasks:
        name, analysis = _load(task)
        print(f"== {name}")
        for p in _scenes(analysis):
            times, boxes, size = p.parts_found
            pen, pus = roll.centres(boxes, size)
            both = ~np.isnan(pen).any(axis=1)
            line = (f"  sc{p.scene.index} {p.scene.start_ms / 1000:.0f}-{p.scene.end_ms / 1000:.0f}s "
                    f"n={len(times)} both={both.mean():.2f}")
            stretches = roll.track(np.asarray(times, float), pen - pus, params)
            segs = _segments(np.asarray(times, float), pen - pus, params)
            for s in segs:
                line += f"\n     segment {s}"
            for s in stretches:
                line += (f"\n     STRETCH {s.t_ms[0] / 1000:.1f}-{s.t_ms[-1] / 1000:.1f}s offset "
                         f"{s.offset.min():+.2f}..{s.offset.max():+.2f} ratio {s.ratio:.2f} stroke {s.stroke:.3f}")
            print(line)


def _segments(t, vec, p) -> list[str]:
    """Text of every segment the boxes' tests pass, with what the axis and shift tests see."""
    from funscript_gen import roll

    fps = 1000.0 / max(float(np.median(np.diff(t))), 1e-6)
    out = []
    for lo, hi, cover, v in roll.segments(t, vec, p):
        axis, ratio, stroke, slow = roll.stroke_axis(v, fps, p)
        off = roll.lateral_offset(slow, axis, max(stroke, 1e-9), fps, p)
        out.append(f"{t[lo] / 1000:.1f}-{t[hi] / 1000:.1f}s ({(hi - lo + 1) / fps:.1f}s) cover {cover:.2f} ratio "
                   f"{ratio:.2f} stroke {stroke:.3f} axis ({axis[0]:+.2f},{axis[1]:+.2f}) "
                   f"offset {off.min():+.2f}..{off.max():+.2f} (|99%| {np.percentile(np.abs(off), 99):.2f})")
    return out


def dist(tasks: list[str], params) -> None:
    """Over all the clips: how much time the boxes' tests pass, how much of it also has a stroke axis, and the
    distribution of the largest sideways offset (stroke lengths) in the segments that do."""
    from funscript_gen import roll

    tot = seg = axis_ok = 0.0
    peaks, abs_px = [], []
    for task in tasks:
        _, analysis = _load(task)
        for p in analysis.plans:
            tot += (p.scene.end_ms - p.scene.start_ms) / 1000 if not (p.skip or p.rest) else 0
            if p.skip or p.rest or not p.parts_found:
                continue
            times, boxes, size = p.parts_found
            pen, pus = roll.centres(boxes, size)
            t = np.asarray(times, float)
            if len(t) < 3:
                continue
            fps = 1000.0 / max(float(np.median(np.diff(t))), 1e-6)
            for lo, hi, cover, v in roll.segments(t, pen - pus, params):
                dur = (hi - lo + 1) / fps
                seg += dur
                axis, ratio, stroke, slow = roll.stroke_axis(v, fps, params)
                if ratio >= params.min_axis_ratio and stroke >= params.min_stroke:
                    axis_ok += dur
                    off = roll.lateral_offset(slow, axis, 1.0, fps, params)
                    peaks.append((float(np.abs(off).max() / stroke), dur))
                    abs_px.append(float(np.abs(off).max()))
    print(f"scene time {tot:.0f} s; boxes' tests pass {seg:.0f} s ({seg / max(tot, 1) * 100:.1f}%); also a stroke axis "
          f"{axis_ok:.0f} s in {len(peaks)} segments")
    if peaks:
        pk = np.array([x[0] for x in peaks])
        print("max |offset| in stroke lengths, percentiles 10/50/90/99/max:",
              "/".join(f"{x:.2f}" for x in np.percentile(pk, [10, 50, 90, 99, 100])))
        print("max |offset| in frame diagonals, percentiles 10/50/90/99/max:",
              "/".join(f"{x:.3f}" for x in np.percentile(abs_px, [10, 50, 90, 99, 100])))


def _generate(analysis, gain: float, params, end_ms: float):
    from funscript_gen import roll

    parts = [p.parts_found for p in analysis.plans if not p.skip and not p.rest]
    return roll.roll_actions(parts, gain, 0, end_ms, params)


def _track(acts, grid):
    t = np.array([a["at"] if isinstance(a, dict) else a.at for a in acts], float)
    p = np.array([a["pos"] if isinstance(a, dict) else a.pos for a in acts], float)
    return np.interp(grid, t, p)


def _corr(a, b) -> float:
    a, b = a - a.mean(), b - b.mean()
    s = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / s) if s > 0 else float("nan")


def _best(a, b, lags: int = 10) -> float:
    n = len(a)
    return max((_corr(a[max(0, -k): n - max(0, k)], b[max(0, k): n - max(0, -k)]) for k in range(-lags, lags + 1)),
               key=lambda r: abs(r) if r == r else -1)


def evaluate(tasks: list[str], params, gain: float) -> None:
    from funscript_gen.multiaxis import load_merged
    from funscript_gen.validate import clips, load_manifest

    tot = dict(n=0, fired=0, mae_gen=0.0, mae_rest=0.0, f_gen=0.0, f_rest=0.0, agree=0, off=0)
    for task in tasks:
        name, analysis = _load(task)
        gt = load_merged(clips(load_manifest(), name)[0].reference)
        ref_acts = gt.axes.get("R1")
        if not ref_acts:
            print(f"{name}: no hand-made roll")
            continue
        end = max(a["at"] for a in gt.actions)
        grid = np.arange(0, end, STEP)
        ref = _track(ref_acts, grid)
        gen = _track(_generate(analysis, gain, params, end), grid)
        # a stretch counts as fired over its whole length, also where the taper or the offset is near 50
        from funscript_gen import roll

        inside = np.zeros(len(grid), bool)
        for p in analysis.plans:
            for s in roll.scene_stretches(p.parts_found, params) if not (p.skip or p.rest) else []:
                inside |= (grid >= s.t_ms[0]) & (grid <= s.t_ms[-1])
        secs = inside.sum() * STEP / 1000
        mae_gen, mae_rest = np.abs(gen - ref).mean(), np.abs(50 - ref).mean()
        line = (f"{name:5s} {len(grid) * STEP / 1000:6.0f} s  fired {secs:5.1f} s  mae gen {mae_gen:5.2f} "
                f"rest {mae_rest:5.2f}")
        if inside.any():
            fg, fr = np.abs(gen[inside] - ref[inside]).mean(), np.abs(50 - ref[inside]).mean()
            moved = np.abs(ref[inside] - 50) > 3
            agree = int(((gen[inside] - 50) * (ref[inside] - 50) > 0)[moved & (np.abs(gen[inside] - 50) > 0.5)].sum())
            off = int((moved & (np.abs(gen[inside] - 50) > 0.5)).sum())
            r0, rb = _corr(gen[inside], ref[inside]), _best(gen[inside], ref[inside])
            line += (f" | inside: mae gen {fg:5.2f} rest {fr:5.2f}  r {r0:+.2f} (best {rb:+.2f})  hand-made off 50 "
                     f"{moved.sum() * STEP / 1000:.1f} s, sign agrees {agree * STEP / 1000:.1f} of {off * STEP / 1000:.1f} s")
            tot["f_gen"] += np.abs(gen[inside] - ref[inside]).sum()
            tot["f_rest"] += np.abs(50 - ref[inside]).sum()
            tot["agree"] += agree
            tot["off"] += off
        tot["fired"] += inside.sum()
        tot["n"] += len(grid)
        tot["mae_gen"] += np.abs(gen - ref).sum()
        tot["mae_rest"] += np.abs(50 - ref).sum()
        print(line)
    if tot["n"]:
        f = max(tot["fired"], 1)
        print(f"== total {tot['n'] * STEP / 1000:.0f} s, fired {tot['fired'] * STEP / 1000:.1f} s: whole-clip mae gen "
              f"{tot['mae_gen'] / tot['n']:.3f} rest {tot['mae_rest'] / tot['n']:.3f}; inside fired mae gen "
              f"{tot['f_gen'] / f:.2f} rest {tot['f_rest'] / f:.2f}; sign agrees {tot['agree'] * STEP / 1000:.1f} of "
              f"{tot['off'] * STEP / 1000:.1f} s where the hand-made roll is off 50")


def fires(tasks: list[str], params) -> None:
    from funscript_gen import roll

    total = secs = 0.0
    for task in tasks:
        name, analysis = _load(task)
        dur = 0.0
        fired = 0.0
        for p in analysis.plans:
            if p.skip or p.rest:
                continue
            dur += (p.scene.end_ms - p.scene.start_ms) / 1000
            for s in roll.scene_stretches(p.parts_found, params):
                fired += (s.t_ms[-1] - s.t_ms[0]) / 1000
        print(f"{name:6s} {dur:6.0f} s  fired {fired:5.1f} s")
        total += dur
        secs += fired
    print(f"== {total:.0f} s, fired {secs:.1f} s ({secs / max(total, 1) * 100:.1f}%)")


def main() -> None:
    if len(sys.argv) < 3 or sys.argv[1] not in ("diag", "eval", "fires", "dist"):
        raise SystemExit(__doc__)
    tasks, params, gain = _split(sys.argv[2:])
    {"diag": lambda: diag(tasks, params), "eval": lambda: evaluate(tasks, params, gain),
     "fires": lambda: fires(tasks, params), "dist": lambda: dist(tasks, params)}[sys.argv[1]]()


if __name__ == "__main__":
    main()
