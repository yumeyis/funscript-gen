"""The other axes of a multi-axis script: pitch R2, surge L1 and twist R0 derived from the stroke, roll R1 from the picture.

Hand-made multi-axis scripts mostly hold pitch and surge as scaled copies of the stroke, most often opposite to it
(the stroke goes up, the axis down), around the middle of the range; they twist only in bursts, over runs of shallow
strokes, one twist back and forth per stroke. This module makes those shapes; it does not measure them from the
picture (PLAN 2026-11-16 / 11-17: no picture cue followed an axis better than the stroke itself), so sway is not
generated, and these axes are only as right as the stroke's direction and size. Roll is the exception (roll.py): it
is measured from what the analysis saved: each scene holds a level from the tilt of its initial penis axis (the AI's
shaft, the part boxes or the motion's direction), and a clear sideways shift of the penis against the vulva adds to
it; a scene without a clear tilt is 50 (PLAN 2026-11-17).

Pure (no video, no AI): derive_axes() takes the finished script, so hand edits and flips carry over to the axes. The
axes are written simplified (simplify): a run of actions at the same position keeps its two ends, which plays the same
(twist is mostly one long run of 50). Only the main axis keeps an action per stroke turn.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from funscript_gen import multiaxis, roll
from funscript_gen.export.funscript import Action, Funscript
from funscript_gen.pipeline import PipelineOptions, ScenePlan

NEUTRAL = 50
MERGED_DIR = "merged"  # the folder of the file with all axes (web UI downloads)
FOLLOWS = ("opposite", "same")
MAX_HALF_MS = 1000  # twist: a longer move between two turning points is not a stroke (a pause, a slow drift)
TWIST_MIN_RUN = 4  # twist: shallow half-strokes in a row (two strokes) before the twist starts
# axis id -> the PipelineOptions switch and gain (twist: swing) that make it
AXIS_OPTIONS = {"L1": ("surge", "surge_gain"), "R0": ("twist", "twist_amount"), "R1": ("roll", "roll_gain"),
                "R2": ("pitch", "pitch_gain")}


def coupled(actions: list[Action], gain: float, follow: str, lo: int, hi: int,
            rest_spans: Sequence[tuple[float, float]] = ()) -> list[Action]:
    """One action per stroke action at the same time (derive_axes simplifies them). n is the stroke's position within the output range
    (lo..hi -> 0..100); "opposite" gives 50 - gain * n, "same" 50 + gain * (n - 50), both clamped to 0..100. An
    action inside a rest span (start ms, end ms; the end is exclusive, as a scene's) is neutral."""
    if follow not in FOLLOWS:
        raise ValueError(f"follow must be one of {', '.join(FOLLOWS)}")
    span = max(hi - lo, 1)
    out = []
    for a in actions:
        if any(s <= a.at < e for s, e in rest_spans):
            pos: float = NEUTRAL
        else:
            n = (a.pos - lo) / span * 100
            pos = NEUTRAL - gain * n if follow == "opposite" else NEUTRAL + gain * (n - NEUTRAL)
        out.append(Action(a.at, int(round(min(100, max(0, pos))))))
    return out


def _turning_points(n: Sequence[float]) -> list[int]:
    """Indexes of the turning points of a position track: both ends and every point where the direction changes (a
    plateau counts by its first point)."""
    if len(n) < 2:
        return list(range(len(n)))
    flat = [0]  # first index of each run of equal positions
    for i in range(1, len(n)):
        if n[i] != n[flat[-1]]:
            flat.append(i)
    turns = [flat[0]]
    for a, b, c in zip(flat, flat[1:], flat[2:]):
        if (n[b] - n[a]) * (n[c] - n[b]) < 0:
            turns.append(b)
    if flat[-1] != turns[-1]:
        turns.append(flat[-1])
    return turns


def twist(actions: list[Action], amount: float, shallow: float, min_run: int, lo: int, hi: int,
          rest_spans: Sequence[tuple[float, float]] = (), follow: str = "opposite") -> list[Action]:
    """The twist axis (R0): one twist back and forth per stroke, on runs of shallow strokes, 50 elsewhere.

    Hand-made scripts twist in bursts (PLAN 2026-11-17: 4-25 s, 3 dev clips) over strokes that stay small: a twist
    turn at every stroke turn, opposite to the stroke (the stroke at its lowest, the twist at its highest), a fixed
    swing (20..80 or 30..70) whatever the stroke's size. So: n is the stroke within the output range (lo..hi ->
    0..100); a half-stroke (turning point to turning point, at most MAX_HALF_MS long, outside the rest spans) is shallow
    when it moves at most `shallow`; a run of at least `min_run` shallow half-strokes twists: each of its turning
    points is 50 + amount at a low turn of the stroke and 50 - amount at a high one, the actions between move with the
    stroke (at the stroke's halfway, the twist's; a plateau holds). Every other action is 50. `shallow` 100 twists on every stroke. `follow` "same" swaps
    the sides (the twist high at a high turn; one section in the hand-made scripts did that). One action per stroke
    action at the same time (derive_axes simplifies them: the 50s between bursts are long runs)."""
    if follow not in FOLLOWS:
        raise ValueError(f"follow must be one of {', '.join(FOLLOWS)}")
    if not actions:
        return []
    span = max(hi - lo, 1)
    n = [(a.pos - lo) / span * 100 for a in actions]
    turns = _turning_points(n)
    resting = [any(s <= a.at < e for s, e in rest_spans) for a in actions]
    small = [abs(n[j] - n[i]) <= shallow and actions[j].at - actions[i].at <= MAX_HALF_MS
             and not resting[i] and not resting[j] for i, j in zip(turns, turns[1:])]
    active = [False] * len(small)
    k = 0
    while k < len(small):  # runs of shallow half-strokes
        e = k
        while e < len(small) and small[e]:
            e += 1
        if e - k >= max(min_run, 1):
            active[k:e] = [True] * (e - k)
        k = max(e, k + 1)
    value = {}  # action index of a twisting turning point -> twist position
    for h, on in enumerate(active):
        if on:
            for i, j in ((turns[h], turns[h + 1]), (turns[h + 1], turns[h])):
                up = (n[i] < n[j]) == (follow == "opposite")
                value[i] = NEUTRAL + amount if up else NEUTRAL - amount
    pos = [float(NEUTRAL)] * len(actions)
    for h, on in enumerate(active):
        if not on:
            continue
        i, j = turns[h], turns[h + 1]
        for m in range(i, j + 1):
            f = (n[m] - n[i]) / (n[j] - n[i]) if n[j] != n[i] else 0.0
            pos[m] = value[i] + (value[j] - value[i]) * f
    if turns[-1] in value:  # a plateau at the very end holds too
        pos[turns[-1]:] = [value[turns[-1]]] * (len(actions) - turns[-1])
    return [Action(a.at, int(round(min(100, max(0, p))))) for a, p in zip(actions, pos)]


def simplify(actions: Sequence[Action]) -> list[Action]:
    """The actions with every run of consecutive actions at the same position cut to its first and last (a run of one
    or two stays as it is). The line between the actions is the same, so the motion is: only the points that hold
    nothing are gone (an axis that does not move for a minute is two points, not one per stroke)."""
    out: list[Action] = []
    i = 0
    while i < len(actions):
        j = i
        while j + 1 < len(actions) and actions[j + 1].pos == actions[i].pos:
            j += 1
        out.append(actions[i])
        if j > i:
            out.append(actions[j])
        i = j + 1
    return out


def rest_spans(plans: list[ScenePlan]) -> list[tuple[float, float]]:
    """The scenes that hold at the top of the range because nobody is in the picture (start ms, end ms)."""
    return [(p.scene.start_ms, p.scene.end_ms) for p in plans if p.rest]


def enabled(opts: PipelineOptions) -> list[tuple[str, float]]:
    """(axis id, gain) of the axes that are on, in multiaxis.AXIS_IDS order."""
    return [(axis, getattr(opts, AXIS_OPTIONS[axis][1])) for axis in multiaxis.AXIS_IDS[1:]
            if axis in AXIS_OPTIONS and getattr(opts, AXIS_OPTIONS[axis][0])]


def follow_table(opts: PipelineOptions) -> dict[str, tuple[float, str]]:
    """Axis id -> (gain, follow) of the player's "follow the stroke" tool: the settings' pitch and surge gain, 0.5 for
    the other axes, and the settings' direction. The same shape as `coupled` (twist too: the player does not make
    twist's bursts)."""
    gains = {"L1": opts.surge_gain, "R2": opts.pitch_gain}
    return {axis: (gains.get(axis, 0.5), opts.axes_follow) for axis in multiaxis.AXIS_IDS[1:]}


def derive_axes(script: Funscript, plans: list[ScenePlan], opts: PipelineOptions) -> dict[str, Funscript]:
    """The axes that are on, by id (surge, twist, roll, pitch), each with the main script's header and simplified (a
    hold is two points); empty when none is. Roll comes from the plans (the scenes' initial axes and the part boxes
    of those that are not resting), the others from the script."""
    lo, hi = opts.signal.pos_low, opts.signal.pos_high
    spans = rest_spans(plans)
    out = {}
    for axis, gain in enabled(opts):
        if axis == "R1":
            track = roll.tilt_track([(p.scene.start_ms, p.scene.end_ms,
                                      roll.tilt_level(roll.initial_axis(p), opts.roll_tilt_gain)) for p in plans])
            actions = roll.roll_actions([p.parts_found for p in plans if not (p.skip or p.rest)], gain,
                                        script.actions[0].at if script.actions else 0,
                                        script.actions[-1].at if script.actions else 0, track=track)
        elif axis == "R0":
            actions = twist(script.actions, gain, opts.twist_shallow, TWIST_MIN_RUN, lo, hi, spans, opts.axes_follow)
        else:
            actions = coupled(script.actions, gain, opts.axes_follow, lo, hi, spans)
        full = Funscript(actions, script.inverted, script.range, dict(script.metadata)).normalized()
        out[axis] = Funscript(simplify(full.actions), full.inverted, full.range, full.metadata)
    return out


def axis_path(path: str | Path, axis: str) -> Path:
    """`video.funscript` -> `video.pitch.funscript` (the suffix of `axis`)."""
    path = Path(path)
    return path.with_name(f"{path.stem}.{multiaxis.AXIS_SUFFIX[axis]}{path.suffix}")


def output_files(path: str | Path, opts: PipelineOptions) -> list[Path]:
    """The files save_script writes for `path` with these settings (the main one first)."""
    path = Path(path)
    if opts.axes_merged:
        return [path]
    return [path, *(axis_path(path, axis) for axis, _ in enabled(opts))]


def save_script(script: Funscript, axes: dict[str, Funscript], path: str | Path, merged: bool = False) -> list[Path]:
    """Write the main script to `path` and its axes beside it: one file per axis (`video.pitch.funscript`), or with
    `merged` one file holding all of them (the shape multiaxis.merge writes). Returns every path written. Without axes
    this is Funscript.save."""
    path = Path(path)
    if not axes:
        script.save(path)
        return [path]
    if merged:
        data = script.to_dict()
        raw = {axis: axes[axis].to_dict()["actions"] for axis in multiaxis.AXIS_IDS[1:] if axis in axes}
        header = {k: v for k, v in data.items() if k != "actions"}
        merged_set = multiaxis.ScriptSet(path.stem, header, data["actions"], raw)
        path.write_text(multiaxis.dumps(multiaxis.merge(merged_set)), encoding="utf-8")
        return [path]
    script.save(path)
    paths = [path]
    for axis in multiaxis.AXIS_IDS[1:]:
        if axis in axes:
            paths.append(axis_path(path, axis))
            axes[axis].save(paths[-1])
    return paths


def merged_path(path: str | Path) -> Path:
    """`dir/video.funscript` -> `dir/merged/video.funscript`: the file with all axes keeps the main file's name (so it
    downloads under it), in a folder of its own."""
    path = Path(path)
    return path.parent / MERGED_DIR / path.name


def save_both(script: Funscript, axes: dict[str, Funscript], path: str | Path, skip: Sequence[Path] = ()) -> list[Path]:
    """The web UI's download set: the main script, one file per axis and, in `merged/` beside them, one file with all
    the axes under the main file's name. Without axes only the main script. Files in `skip` are not written (and not
    returned). Returns every path written, the main one first, the merged one last."""
    path = Path(path)
    script.save(path)
    paths = [path]
    if not axes:
        return paths
    for axis in multiaxis.AXIS_IDS[1:]:
        target = axis_path(path, axis)
        if axis in axes and target not in skip:
            axes[axis].save(target)
            paths.append(target)
    target = merged_path(path)
    if target not in skip:
        target.parent.mkdir(parents=True, exist_ok=True)
        save_script(script, axes, target, merged=True)
        paths.append(target)
    return paths


def download_files(path: str | Path, opts: PipelineOptions) -> tuple[list[Path], list[Path]]:
    """What save_both writes for `path` with these settings: (the main file and one file per axis, the merged file —
    empty without axes)."""
    path = Path(path)
    on = [axis for axis, _ in enabled(opts)]
    return [path, *(axis_path(path, a) for a in on)], ([merged_path(path)] if on else [])
