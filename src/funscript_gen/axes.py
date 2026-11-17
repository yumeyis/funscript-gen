"""The other axes of a multi-axis script, derived from the stroke (pitch R2 and surge L1).

Hand-made multi-axis scripts mostly hold these two axes as scaled copies of the stroke, most often opposite to it
(the stroke goes up, the axis down), around the middle of the range. This module makes that kind of copy; it does not
measure anything from the picture (PLAN 2026-11-16: no picture cue followed an axis better than the stroke itself), so
sway, roll and twist are not generated, and the copies are only as right as the stroke's direction.

Pure (no video, no AI): derive_axes() takes the finished script, so hand edits and flips carry over to the axes.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from funscript_gen import multiaxis
from funscript_gen.export.funscript import Action, Funscript
from funscript_gen.pipeline import PipelineOptions, ScenePlan

NEUTRAL = 50
MERGED_DIR = "merged"  # the folder of the file with all axes (web UI downloads)
FOLLOWS = ("opposite", "same")
# axis id -> the PipelineOptions switch and gain that make it
AXIS_OPTIONS = {"L1": ("surge", "surge_gain"), "R2": ("pitch", "pitch_gain")}


def coupled(actions: list[Action], gain: float, follow: str, lo: int, hi: int,
            rest_spans: Sequence[tuple[float, float]] = ()) -> list[Action]:
    """One action per stroke action at the same time. n is the stroke's position within the output range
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


def rest_spans(plans: list[ScenePlan]) -> list[tuple[float, float]]:
    """The scenes that hold at the top of the range because nobody is in the picture (start ms, end ms)."""
    return [(p.scene.start_ms, p.scene.end_ms) for p in plans if p.rest]


def enabled(opts: PipelineOptions) -> list[tuple[str, float]]:
    """(axis id, gain) of the axes that are on, in multiaxis.AXIS_IDS order."""
    return [(axis, getattr(opts, AXIS_OPTIONS[axis][1])) for axis in multiaxis.AXIS_IDS[1:]
            if axis in AXIS_OPTIONS and getattr(opts, AXIS_OPTIONS[axis][0])]


def derive_axes(script: Funscript, plans: list[ScenePlan], opts: PipelineOptions) -> dict[str, Funscript]:
    """The axes that are on, by id (surge before pitch), each with the main script's header; empty when none is."""
    lo, hi = opts.signal.pos_low, opts.signal.pos_high
    spans = rest_spans(plans)
    return {axis: Funscript(coupled(script.actions, gain, opts.axes_follow, lo, hi, spans), script.inverted,
                            script.range, dict(script.metadata)).normalized()
            for axis, gain in enabled(opts)}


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
