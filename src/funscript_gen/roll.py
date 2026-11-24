"""The roll axis (R1): how far the penis has rotated in the picture from where it started in the scene.

Roll follows the penis's rotation in the picture. Every scene's initial axis (the line of the penis in the picture
when it first shows in the scene) is the reference: it is 0 degrees, and the roll level is 50 plus `gain` points per
degree that the penis's axis has turned from it since (positive when the axis turned so that its top leans further
to the right of the picture; the same sign as the tilt, see tilt_of; not checked against a device or a hand-made
script, PLAN 2026-11-17). Each scene starts at 50 by construction. The picture's vertical is not a reference: a
scene that begins tilted stays at 50 until the penis turns.

The angle over time has two sources, one per scene (scene_rotation). The part boxes (the penis and the vulva,
`ScenePlan.parts_found`, or for a scene that has none `ScenePlan.roll_parts`, detected through the whole scene when roll
is on: pipeline.collect_roll_parts): per window (`angle_window_s`, one every `angle_step_s`) the principal direction of
the fast part of the penis-to-vulva vector (its linear trend removed: the penis against the vulva, so the camera's
motion cancels, the direction the penis strokes along is the line of its shaft). A window counts when that direction
explains at least `angle_ratio` of the vector's variance and the stroke is at least `angle_min_stroke` of the frame
diagonal long (the experiment of PLAN 2026-11-17: 5-8 degrees of standard deviation within a scene). It needs both
boxes, and the vulva's recall limits it (9% of the strokes' time). The penis box's motion (`ScenePlan.roll_motion`,
tracking/penisflow.py, pipeline.collect_roll_motion): per window the orientation tensor of the optical flow inside
the penis box without the camera's motion (a stroke back and forth reinforces itself: an axis is a line), whose
principal direction is the axis when its coherence is at least `motion_coherence` (about 4 times the coverage, within a
scene its angle varies half as much; PLAN 2026-11-17). A scene uses the source that measures the angle for more seconds
(the boxes on a tie): both lines are the penis's axis, but they differ by a few degrees and up to dozens in a scene
(perspective), so a series with one source's angles and the other's reference would jump. The line is an axis, not a
direction (a line, so 170 and -10 degrees are 20 apart: angles are compared modulo 180 degrees, around the reference).
The reference is the circular mean of the first `init_s` seconds of such windows from the first one that has
`init_min_s` of them (like first_window). The angle is the slow component of the windows: a moving mean over
`smooth_s`, then a dead band (the setting PipelineOptions.roll_deadband, 0 by default: any rotation counts; with a
value below it the roll stays at 50 so that the boxes' jitter stays out and the degrees above it count), the gain, and
at most `max_swing` points either way.

Where no angle is measured (the penis or the vulva is out of sight, no clear stroke) the last value holds for
`hold_s` and then eases back to 50 over `ease_s` (the next measured angle eases in the same way); a gap shorter than
twice `hold_s` is bridged straight. Every scene's level moves to the next scene's over `cut_ramp_s` centred on the cut
(it goes straight from one to the other, not through 50). Rest and skipped scenes, scenes without a stroke and scenes
that never have a measurable angle are 50.

The initial axis that roll uses is the reference above (the boxes or the penis motion). The AI's shaft (one line, the
first frame) and the penis box's flow pattern (one for the whole scene) give no angle over time, so they are only
shown when no angle series exists (source_axis, tried in the order SOURCES: the table's "initial axis" column is
informative then and the scene stays 50); where a series exists its own reference is the zero, so that the zero and
the angle come from the same method.

Pure (no video, no AI): everything comes from the boxes, the motion sums, the shaft and the pattern the analysis
saved. A scene with neither source (no penis box, no coherent motion), a rest scene and a scene whose parts were not
detected stay at 50: the action region alone has no position track (the analysis keeps its integrated stroke signal,
not a 2D position), so there is no fallback for it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from funscript_gen.export.funscript import Action

NEUTRAL = 50


@dataclass(frozen=True)
class RollParams:
    """Every threshold of the roll axis (the gain is a setting, PipelineOptions.roll_gain)."""

    # detection (pipeline.PartScan._detect_roll): the scenes without part boxes, around where a scan sees the penis
    fps: float = 5.0  # boxes per second (the angle is slow; part_fps is 10)
    pad_s: float = 3.0  # detected this long either side of a sighting of the scan (a window is 3 s)
    # the boxes' track
    max_gap_s: float = 0.5  # a gap without both boxes up to this long is bridged
    min_cover: float = 0.6  # share of a window's samples with both boxes
    jump: float = 0.15  # frame diagonals: a jump of the vector between two samples that big breaks the track
    # the angle over time
    angle_window_s: float = 3.0  # one angle per window of this length ...
    angle_step_s: float = 0.5  # ... one every this long
    angle_ratio: float = 0.8  # share of the fast part's variance along the stroke direction that makes a window usable
    angle_min_stroke: float = 0.01  # frame diagonals: shortest stroke (5th to 95th percentile along the axis)
    smooth_s: float = 2.5  # the slow component: moving mean over this long
    hold_s: float = 3.0  # without an angle the last one holds this long ...
    ease_s: float = 3.0  # ... then eases back to 50 over this long
    max_swing: int = 30  # most points either side of 50 (hand-made roll moves go 20..80)
    step_ms: int = 500  # one point this often (the angle is slow)
    cut_ramp_s: float = 1.0  # the level moves to the next scene's over this long, centred on the cut
    # the penis box's motion (tracking/penisflow.py, pipeline.collect_roll_motion): the angle where the vulva box is missing
    motion_fps: float = 10.0  # frames per second the flow is computed at
    motion_grow: float = 1.2  # the penis box is grown by this much for the flow
    motion_gap_s: float = 2.5  # sightings of the scan this close are one stretch of frames
    motion_min_cover: float = 0.6  # share of a window's frames with a box
    motion_coherence: float = 0.6  # (l1 - l2) / (l1 + l2) of a window's orientation tensor: at least this
    motion_min_rms: float = 0.5  # px of the 480-wide frame per step: the vectors' rms; below it nothing moves
    motion_min_pixels: int = 4  # pixels in a window's box over its frames
    # the initial axis (the reference of the rotation, or alone when no angle series exists)
    min_axis_ratio: float = 0.8  # share of the fast part's variance along the stroke axis (the boxes source)
    min_stroke: float = 0.015  # frame diagonals: shortest stroke (5th to 95th percentile along the axis)
    min_shaft_px: float = 20.0  # the AI's shaft must be this long (pixels of the video; the frame size is not saved)
    init_s: float = 6.0  # the first window of this length in the scene in which the penis shows ...
    init_min_s: float = 2.0  # ... for at least this long (first_window); the reference's usable windows too
    late_s: float = 1.0  # a window that starts this long after the scene's start is "from a later time" (shown, drawn from there)
    min_offset: float = 0.02  # frame diagonals: the mean penis-to-vulva vector must be this long to give an axis
    min_consistency: float = 0.8  # ... and point one way (|mean| / mean |v|)
    min_coherence: float = 0.6  # the flow pattern: (l1 - l2) / (l1 + l2) of its orientation tensor
    min_box_cells: int = 4  # the penis box must hold at least this many cells of the flow pattern ...
    min_box_cover: float = 0.5  # ... and the pattern must be non-zero in this share of them (it is 0 outside its region)


DEFAULT_PARAMS = RollParams()


def centres(frames: Sequence[Sequence], size: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
    """Per frame the most confident penis box's centre and the nearest vulva ("pussy") box's centre, in frame
    diagonals ((n, 2) each, NaN where the frame has none; the vulva is NaN when the penis is)."""
    diag = float(np.hypot(*size)) or 1.0
    pen = np.full((len(frames), 2), np.nan)
    pus = np.full((len(frames), 2), np.nan)
    for i, boxes in enumerate(frames):
        p = [b for b in boxes if b[1] == "penis"]
        v = [b for b in boxes if b[1] == "pussy"]
        if not p or not v:
            continue
        (x1, y1, x2, y2), _, _ = max(p, key=lambda b: b[2])
        c = np.array([(x1 + x2) / 2, (y1 + y2) / 2]) / diag
        cv = np.array([[(b[0][0] + b[0][2]) / 2, (b[0][1] + b[0][3]) / 2] for b in v]) / diag
        pen[i], pus[i] = c, cv[np.argmin(np.hypot(*(cv - c).T))]
    return pen, pus


def _runs(valid: np.ndarray, max_gap: int) -> list[tuple[int, int]]:
    """(first, last) index of the runs of valid samples, joined across gaps of at most `max_gap` samples."""
    idx = np.flatnonzero(valid)
    if len(idx) == 0:
        return []
    out, start, prev = [], idx[0], idx[0]
    for i in idx[1:]:
        if i - prev - 1 > max_gap:
            out.append((int(start), int(prev)))
            start = i
        prev = i
    out.append((int(start), int(prev)))
    return out


def segments(t_ms: np.ndarray, vec: np.ndarray, p: RollParams = DEFAULT_PARAMS, min_s: float | None = None,
             min_cover: float | None = None) -> list[tuple[int, int, float, np.ndarray]]:
    """The tracks of one scene's penis-to-vulva vector (`vec`: (n, 2) frame diagonals, NaN where a box is missing, one
    row per sample of `t_ms`) that pass the boxes' tests: (first sample, last sample, share of samples with both
    boxes, the vector with the gaps bridged). Each is at least `min_s` (default angle_window_s) seconds long, has at
    least `min_cover` (default p.min_cover) of its samples with both boxes and no jump."""
    n = len(t_ms)
    if n < 3:
        return []
    min_s = p.angle_window_s if min_s is None else min_s
    min_cover = p.min_cover if min_cover is None else min_cover
    fps = 1000.0 / max(float(np.median(np.diff(t_ms))), 1e-6)
    ok = ~np.isnan(vec).any(axis=1)
    # a jump between two consecutive samples with boxes: another box was taken, not a move
    last = np.flatnonzero(ok)
    cuts = {int(b) for a, b in zip(last, last[1:]) if np.hypot(*(vec[b] - vec[a])) > p.jump}
    out = []
    for a, b in _runs(ok, int(round(p.max_gap_s * fps))):
        pieces, lo = [], a
        for c in sorted(cuts):
            if a < c <= b:
                pieces.append((lo, c - 1))
                lo = c
        pieces.append((lo, b))
        for lo, hi in pieces:
            if hi - lo + 1 < min_s * fps:
                continue
            valid = ok[lo:hi + 1]
            if valid.mean() < min_cover:
                continue
            idx = np.arange(lo, hi + 1)
            v = np.stack([np.interp(idx, idx[valid], vec[idx[valid], j]) for j in (0, 1)], axis=1)
            out.append((lo, hi, float(valid.mean()), v))
    return out


SOURCES = ("ai", "boxes", "penis")  # where an initial axis can come from, in the order tried: the AI's shaft, the
# penis and vulva boxes, the penis box's own motion. Always the penis: the action region is not a source.


@dataclass(frozen=True)
class InitialAxis:
    """A scene's initial penis axis: the line's tilt from the picture's vertical (degrees in (-90, 90], positive when
    its top leans to the right; the angle roll measures the rotation from), where it came from (SOURCES), how sure that source was (0..1) and where the line is
    (`line`: the top point's x and y, the bottom point's x and y, in 0..1 of the picture; the AI's shaft points, else
    through the median penis box's centre, 0.8 of the box's longer side long; None when not known) and `from_ms`: the
    video time (ms) where the window the line was judged from starts, when that is `late_s` or more after the scene's
    start (the penis was not in sight before it); None when it is at the start, and for the AI's shaft (the first frame)."""

    tilt: float
    source: str
    confidence: float
    line: tuple[float, float, float, float] | None = None
    from_ms: float | None = None


def tilt_of(vector: Sequence[float]) -> float:
    """The tilt of the line along `vector` (x right, y down, any length) from the picture's vertical: degrees in
    (-90, 90], positive when the line's top leans to the right ("/"), 90 for a horizontal line."""
    dx, dy = float(vector[0]), float(vector[1])
    if dy > 0 or (dy == 0 and dx < 0):  # point it up
        dx, dy = -dx, -dy
    return float(np.degrees(np.arctan2(dx, -dy)))


def pattern_axis(pattern: np.ndarray, p: RollParams = DEFAULT_PARAMS) -> tuple[np.ndarray, float] | None:
    """(unit axis, coherence) of a flow pattern ((rows, cols, 2) cell vectors, zero outside the region): the principal
    axis of the cells' orientation tensor sum(v v^T), which treats a vector and its opposite as one line, and its
    coherence (l1 - l2) / (l1 + l2): 1 when every cell moves along one line, 0 when the directions are spread evenly.
    None when it is below min_coherence or nothing moves."""
    v = np.asarray(pattern, float).reshape(-1, 2)
    tensor = v.T @ v
    if not np.isfinite(tensor).all() or tensor.trace() <= 1e-12:
        return None
    values, vectors = np.linalg.eigh(tensor)
    coherence = float((values[1] - values[0]) / (values[1] + values[0]))
    return (vectors[:, 1], coherence) if coherence >= p.min_coherence else None


def first_window(parts: tuple | None, p: RollParams = DEFAULT_PARAMS) -> tuple[float, float] | None:
    """(start ms, end ms) of the first window of init_s seconds of a scene's part detection (times, boxes, frame size)
    in which a penis box shows for at least init_min_s seconds: the window from the first sample's time if it does,
    else from the first sample with a penis, then each later one, until one does. The window ends init_s after its
    start, whatever has been detected (the end may be past the last sample). None when there is no such window."""
    if not parts:
        return None
    times, boxes, _ = parts
    if len(times) < 1 or not boxes:
        return None
    t = np.asarray(times, float)
    has = np.array([any(b[1] == "penis" for b in f) for f in boxes])
    fps = 1000.0 / max(float(np.median(np.diff(t))), 1e-6) if len(t) > 1 else 1.0
    need = max(1.0, p.init_min_s * fps)
    reach = p.init_s * 1000.0
    for start in [t[0], *t[has]]:
        if has[(t >= start) & (t <= start + reach)].sum() >= need:
            return float(start), float(start + reach)
    return None


def penis_box(parts: tuple | None, p: RollParams = DEFAULT_PARAMS, window: tuple[float, float] | None = None,
              ) -> tuple[tuple[float, float, float, float], tuple[int, int]] | None:
    """(box, frame size) of the penis in a scene's part detection over `window` (default: first_window): the median
    of each frame's most confident penis box (x1, y1, x2, y2 in frame pixels); None without a window or a box."""
    if not parts:
        return None
    times, boxes, size = parts
    if len(times) < 1 or not boxes or not size[0] or not size[1]:
        return None
    window = window or first_window(parts, p)
    if window is None:
        return None
    found = [max((b for b in f if b[1] == "penis"), key=lambda b: b[2])[0]
             for f, ti in zip(boxes, times) if window[0] <= ti <= window[1] and any(b[1] == "penis" for b in f)]
    if not found:
        return None
    x0, y0, x1, y1 = (float(v) for v in np.median(np.asarray(found, float), axis=0))
    return (x0, y0, x1, y1), (int(size[0]), int(size[1]))


def box_line(box: tuple[float, float, float, float], size: tuple[int, int], tilt: float,
             ) -> tuple[float, float, float, float]:
    """The line of an axis with `tilt` through the centre of `box` (frame pixels of `size`), 0.8 of the box's longer
    side long: (top x, top y, bottom x, bottom y) in 0..1 of the picture."""
    x1, y1, x2, y2 = box
    w, h = size
    cx, cy, half = (x1 + x2) / 2, (y1 + y2) / 2, 0.4 * max(x2 - x1, y2 - y1)
    a = np.radians(tilt)
    dx, dy = np.sin(a) * half, np.cos(a) * half
    return (float((cx + dx) / w), float((cy - dy) / h), float((cx - dx) / w), float((cy + dy) / h))


def penis_pattern_axis(pattern: np.ndarray | None, box: tuple[float, float, float, float], size: tuple[int, int],
                       p: RollParams = DEFAULT_PARAMS) -> tuple[np.ndarray, float] | None:
    """(axis, coherence) of the flow pattern restricted to the cells inside the penis `box` (frame pixels of `size`):
    the motion of the penis itself, not of the whole action region. None when the box holds fewer than min_box_cells
    cells, the pattern is non-zero in fewer than min_box_cover of them (it does not cover the box) or it is not
    coherent (pattern_axis)."""
    if pattern is None:
        return None
    pattern = np.asarray(pattern, float)
    rows, cols = pattern.shape[:2]
    x1, y1, x2, y2 = box
    w, h = size
    cx = (np.arange(cols) + 0.5) / cols * w
    cy = (np.arange(rows) + 0.5) / rows * h
    inside = ((cy >= y1) & (cy <= y2))[:, None] & ((cx >= x1) & (cx <= x2))[None, :]
    if inside.sum() < p.min_box_cells:
        return None
    vectors = pattern[inside]
    if (np.abs(vectors).sum(axis=1) > 0).mean() < p.min_box_cover:
        return None
    return pattern_axis(vectors, p)


def boxes_axis(parts: tuple | None, p: RollParams = DEFAULT_PARAMS, window: tuple[float, float] | None = None,
               ) -> tuple[np.ndarray, float] | None:
    """(axis, confidence) of the penis-to-vulva vector over `window` (default: first_window) of a scene's part
    detection (`ScenePlan.parts_found` or `roll_parts`), from the samples with both boxes (at least init_min_s of them). The axis
    is the stroke's (the principal direction of the vector without its linear trend, when it explains at least
    min_axis_ratio of the variance over a stroke of min_stroke; the confidence is that share); else the direction of
    the mean vector when it is min_offset long and points one way (min_consistency; the confidence is that
    consistency); else None."""
    if not parts:
        return None
    times, boxes, size = parts
    if len(times) < 3 or not boxes:
        return None
    window = window or first_window(parts, p)
    if window is None:
        return None
    t = np.asarray(times, float)
    pen, pus = centres(boxes, size)
    vec = pen - pus
    ok = ~np.isnan(vec).any(axis=1) & (t >= window[0]) & (t <= window[1])
    fps = 1000.0 / max(float(np.median(np.diff(t))), 1e-6)
    if ok.sum() < max(3, p.init_min_s * fps):
        return None
    v, tt = vec[ok], t[ok]
    fast = v - np.stack([np.polyval(np.polyfit(tt, v[:, j], 1), tt) for j in (0, 1)], axis=1)
    centred = fast - fast.mean(axis=0)
    values, vectors = np.linalg.eigh(centred.T @ centred / len(v))
    if values[1] > 1e-12:
        ratio = float(values[1] / values.sum())
        along = centred @ vectors[:, 1]
        if ratio >= p.min_axis_ratio and np.percentile(along, 95) - np.percentile(along, 5) >= p.min_stroke:
            return vectors[:, 1], ratio
    mean = v.mean(axis=0)
    length, spread = float(np.hypot(*mean)), float(np.hypot(v[:, 0], v[:, 1]).mean())
    if length >= p.min_offset and length / max(spread, 1e-9) >= p.min_consistency:
        return mean, length / spread
    return None


def eligible(plan: Any) -> bool:
    """Whether the scene can have an axis: a flow scene with a stroke (actions), not skipped and not resting. `plan` is
    a pipeline.ScenePlan (a rendered one: it needs its signal)."""
    return not (plan.skip or plan.rest or plan.mode != "flow" or plan.signal is None or not len(plan.signal.actions))


def source_axis(plan: Any, p: RollParams = DEFAULT_PARAMS) -> InitialAxis | None:
    """The scene's initial penis axis from the first usable source (see the module docstring); None for a scene that
    is not eligible and when no source is usable (no penis in sight). `plan` is a pipeline.ScenePlan."""
    if not eligible(plan):
        return None
    d = plan.direction
    if d is not None and np.hypot(*d) >= p.min_shaft_px:
        line = None
        if plan.shaft is not None:  # base -> tip in 0..1: the top point first
            bx, by, tx, ty = plan.shaft
            line = (bx, by, tx, ty) if by <= ty else (tx, ty, bx, by)
        return InitialAxis(tilt_of(d), "ai", 1.0, line)
    parts = plan.parts_found or plan.roll_parts
    window = first_window(parts, p)
    if window is None:
        return None
    late = window[0] if window[0] - plan.scene.start_ms >= p.late_s * 1000.0 else None
    if (found := boxes_axis(parts, p, window)) is not None:
        tilt, at = tilt_of(found[0]), penis_box(parts, p, window)
        return InitialAxis(tilt, "boxes", float(found[1]), box_line(*at, tilt) if at else None, late)
    if (at := penis_box(parts, p, window)) is not None and \
            (found := penis_pattern_axis(plan.sign_pattern, *at, p)) is not None:
        tilt = tilt_of(found[0])
        return InitialAxis(tilt, "penis", float(found[1]), box_line(*at, tilt), late)
    return None




@dataclass(frozen=True)
class Rotation:
    """The angle of a scene's penis axis over time, from its reference: `t_ms` the centres of the usable windows,
    `tilt` the windows' own angles (degrees from the picture's vertical, tilt_of's convention), `delta` the rotation
    from `ref` (degrees in [-90, 90), the slow component: smoothed; positive: the top turned further to the right),
    `lines` the penis's line at each window as the axis then is (`ref + delta` through the median penis box of the
    window: top x, top y, bottom x, bottom y in 0..1 of the picture), `ref_from_ms` where the reference starts, `ref_line`
    and `ref_ratio` (the reference's line and how clear its strokes are, the windows' median ratio); `step_ms` is
    the windows' spacing (what each window counts for in `measured_s`)."""

    t_ms: np.ndarray
    tilt: np.ndarray
    delta: np.ndarray
    lines: np.ndarray
    ratio: np.ndarray
    ref: float
    ref_from_ms: float
    ref_line: tuple[float, float, float, float] | None
    ref_ratio: float
    step_ms: float
    source: str = "boxes"  # "boxes": the penis-to-vulva vector (angle_windows); "penis": the motion in the penis box (motion_windows)

    @property
    def measured_s(self) -> float:
        """Seconds of the scene with a measured angle (the windows' count times their spacing)."""
        return len(self.t_ms) * self.step_ms / 1000.0

    def span(self) -> tuple[float, float]:
        """The smallest and largest rotation (degrees)."""
        return float(self.delta.min()), float(self.delta.max())

    def initial(self, scene_start_ms: float, p: RollParams = DEFAULT_PARAMS) -> InitialAxis:
        """The reference as the scene's initial axis (source "boxes" or "penis", where the angles come from)."""
        late = self.ref_from_ms if self.ref_from_ms - scene_start_ms >= p.late_s * 1000.0 else None
        return InitialAxis(self.ref, self.source, float(self.ref_ratio), self.ref_line, late)


def wrap_line(deg: np.ndarray | float) -> np.ndarray | float:
    """An angle difference of lines (modulo 180 degrees) in [-90, 90)."""
    return (np.asarray(deg, float) + 90.0) % 180.0 - 90.0


def angle_windows(parts: tuple | None, p: RollParams = DEFAULT_PARAMS) -> dict[str, np.ndarray] | None:
    """The usable windows of a scene's part detection (times, boxes per frame, frame size; see the module docstring):
    {"t": centre ms, "tilt": degrees from the picture's vertical, "ratio", "box": the median penis box in frame pixels
    (n, 4), "size": (w, h), "step": the windows' spacing in ms (the hop is a whole number of samples)}; None without any."""
    if not parts:
        return None
    times, boxes, size = parts
    if len(times) < 3 or not boxes or not size[0] or not size[1]:
        return None
    t = np.asarray(times, float)
    pen, pus = centres(boxes, size)
    vec = pen - pus
    fps = 1000.0 / max(float(np.median(np.diff(t))), 1e-6)
    win = max(3, int(round(p.angle_window_s * fps)))
    hop = max(1, int(round(p.angle_step_s * fps)))
    rows: list[tuple[float, float, float, np.ndarray]] = []
    x = np.arange(win)[:, None] - (win - 1) / 2
    for lo, hi, _cover, v in segments(t, vec, p):
        for a in range(0, len(v) - win + 1, hop):
            w = v[a:a + win]
            centred = w - w.mean(axis=0)
            fast = centred - x * ((x * centred).sum(axis=0) / (x * x).sum())  # the linear trend out
            values, vectors = np.linalg.eigh(fast.T @ fast / win)
            if values[1] <= 1e-12:
                continue
            ratio = float(values[1] / values.sum())
            along = fast @ vectors[:, 1]
            if ratio < p.angle_ratio or np.percentile(along, 95) - np.percentile(along, 5) < p.angle_min_stroke:
                continue
            first = lo + a
            seen = [max((b for b in boxes[i] if b[1] == "penis"), key=lambda b: b[2])[0]
                    for i in range(first, first + win) if any(b[1] == "penis" for b in boxes[i])]
            if not seen:
                continue
            rows.append((float(t[first + win // 2]), tilt_of(vectors[:, 1]), ratio,
                         np.median(np.asarray(seen, float), axis=0)))
    if not rows:
        return None
    return {"t": np.array([r[0] for r in rows]), "tilt": np.array([r[1] for r in rows]),
            "ratio": np.array([r[2] for r in rows]), "box": np.stack([r[3] for r in rows]),
            "size": np.array([int(size[0]), int(size[1])]), "step": hop * 1000.0 / fps}


def line_mean(deg: np.ndarray) -> float:
    """The mean of lines' angles (modulo 180 degrees, so -89 and 89 are 2 apart): degrees in (-90, 90]."""
    a = np.radians(np.asarray(deg, float)) * 2
    mean = float(np.degrees(np.arctan2(np.sin(a).sum(), np.cos(a).sum())) / 2)
    return 90.0 if mean <= -90.0 else mean


def motion_windows(motion: tuple | None, p: RollParams = DEFAULT_PARAMS) -> dict[str, np.ndarray] | None:
    """The usable windows of a scene's penis-box motion (`ScenePlan.roll_motion`: times ms, rows of penisflow.COLUMNS, the
    boxes' frame size), as angle_windows gives them ("ratio" is the coherence): per window (angle_window_s long, one
    every angle_step_s on the multiples of the step) the frames' sums are added into one orientation tensor with its
    mean taken off (a steady drift does not count; a stroke back and forth reinforces itself, an axis is a line), whose
    principal direction is the axis; a window counts with at least motion_min_cover of its frames, motion_min_pixels
    pixels, a coherence of motion_coherence and a vector rms of motion_min_rms. None without any."""
    if not motion:
        return None
    t, rows, size = motion
    if len(t) < 3 or not size[0] or not size[1]:
        return None
    t = np.asarray(t, float)
    rows = np.asarray(rows, float)
    step, half = p.angle_step_s * 1000.0, p.angle_window_s * 500.0
    cum = np.vstack([np.zeros(6), np.cumsum(rows[:, 4:10], axis=0)])
    out: list[tuple[float, float, float, np.ndarray]] = []
    for tc in np.arange(np.ceil(t[0] / step) * step, t[-1] + 1.0, step):
        lo, hi = np.searchsorted(t, tc - half, "left"), np.searchsorted(t, tc + half, "right")
        if hi - lo < p.motion_min_cover * p.angle_window_s * p.motion_fps:
            continue
        n, sx, sy, sxx, sxy, syy = cum[hi] - cum[lo]
        if n < p.motion_min_pixels:
            continue
        mx, my = sx / n, sy / n
        values, vectors = np.linalg.eigh(np.array([[sxx / n - mx * mx, sxy / n - mx * my],
                                                   [sxy / n - mx * my, syy / n - my * my]]))
        total = float(values.sum())
        if total <= 1e-12 or np.sqrt(total) < p.motion_min_rms:
            continue
        coherence = float((values[1] - values[0]) / total)
        if coherence < p.motion_coherence:
            continue
        out.append((float(tc), tilt_of(vectors[:, 1]), coherence, np.median(rows[lo:hi, :4], axis=0)))
    if not out:
        return None
    return {"t": np.array([r[0] for r in out]), "tilt": np.array([r[1] for r in out]),
            "ratio": np.array([r[2] for r in out]), "box": np.stack([r[3] for r in out]),
            "size": np.array([int(size[0]), int(size[1])]), "step": step}


def rotation_of(found: dict[str, np.ndarray] | None, p: RollParams = DEFAULT_PARAMS, source: str = "boxes"
                ) -> Rotation | None:
    """The scene's rotation from usable windows (angle_windows or motion_windows): the reference is the mean angle of
    the first init_s seconds of usable windows from the first window that has init_min_s of them, the rotation the
    windows' angles from it, smoothed over smooth_s. None when there are no usable windows or no reference."""
    if found is None:
        return None
    t, tilt, ratio = found["t"], found["tilt"], found["ratio"]
    step = float(found["step"])
    need = max(1, int(round(p.init_min_s * 1000.0 / step)))
    ref = None
    for i in range(len(t)):
        inside = (t >= t[i]) & (t <= t[i] + p.init_s * 1000.0)
        if inside.sum() >= need:
            ref = (line_mean(tilt[inside]), i, inside)
            break
    if ref is None:
        return None
    angle, first, inside = ref
    raw = wrap_line(tilt - angle)
    half = p.smooth_s * 500.0
    lo, hi = np.searchsorted(t, t - half, "left"), np.searchsorted(t, t + half, "right")  # t is sorted
    total = np.concatenate([[0.0], np.cumsum(raw)])
    delta = (total[hi] - total[lo]) / (hi - lo)
    size = (int(found["size"][0]), int(found["size"][1]))
    lines = np.array([box_line(tuple(b), size, angle + d) for b, d in zip(found["box"], delta)])
    mid = np.flatnonzero(inside)[inside.sum() // 2]
    return Rotation(t, tilt, delta, lines, ratio, angle, float(t[first] - p.angle_window_s * 500.0),
                    box_line(tuple(found["box"][mid]), size, angle), float(np.median(ratio[inside])), step, source)


def rotation(parts: tuple | None, p: RollParams = DEFAULT_PARAMS) -> Rotation | None:
    """The scene's rotation from the penis-to-vulva vector of its part detection (angle_windows, rotation_of)."""
    return rotation_of(angle_windows(parts, p), p, "boxes")


def motion_rotation(motion: tuple | None, p: RollParams = DEFAULT_PARAMS) -> Rotation | None:
    """The scene's rotation from the motion in its penis box (motion_windows, rotation_of; source "penis")."""
    return rotation_of(motion_windows(motion, p), p, "penis")


def scene_rotation(plan: Any, p: RollParams = DEFAULT_PARAMS) -> Rotation | None:
    """The rotation of a scene, from one source: the part boxes' penis-to-vulva vector (`parts_found`, or for a scene
    without, `roll_parts`) or the motion in the penis box (`roll_motion`), whichever measures the angle for more seconds
    (the box axis on a tie). One source for the whole scene, so that the reference and the angles are of the same line
    (the two lines differ by a few degrees, up to dozens, and each has its own zero). None for a scene that is not
    eligible (a rest or skipped scene, no stroke) and one with neither."""
    if not eligible(plan):
        return None
    boxes = rotation(plan.parts_found or plan.roll_parts, p)
    moved = motion_rotation(getattr(plan, "roll_motion", None), p)
    return moved if moved is not None and (boxes is None or moved.measured_s > boxes.measured_s) else boxes


def scene_axes(plan: Any, p: RollParams = DEFAULT_PARAMS) -> tuple[InitialAxis | None, Rotation | None]:
    """(the scene's initial axis, its rotation). With a rotation the axis is its reference (the zero of the rotation:
    source "boxes" or "penis": where the angles come from); without, the first usable source (source_axis),
    informative only (the scene stays at 50)."""
    rot = scene_rotation(plan, p)
    return (rot.initial(plan.scene.start_ms, p), rot) if rot is not None else (source_axis(plan, p), None)


def soft_deadband(delta: np.ndarray, deadband: float) -> np.ndarray:
    """The degrees beyond the dead band (0 inside it), with the sign of `delta`."""
    return np.sign(delta) * np.maximum(np.abs(delta) - deadband, 0.0)


def scene_level(rot: Rotation | None, start_ms: float, end_ms: float, gain: float, p: RollParams = DEFAULT_PARAMS,
                *, deadband: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """The roll level of one scene as a polyline (times, levels), one point per step_ms over start_ms..end_ms: 50 plus
    `gain` points per degree of the rotation beyond the dead band `deadband` degrees, 0: all of it (at most max_swing either way), where the angle is
    measured; across a gap shorter than twice hold_s straight between the two sides; otherwise each side's last value
    holds for hold_s, then it eases to 50 over ease_s by a raised cosine. 50 throughout without a rotation."""
    grid = np.unique(np.concatenate([np.arange(start_ms, end_ms, p.step_ms), [end_ms]]))
    if rot is None or not len(rot.t_ms):
        return grid, np.full(len(grid), float(NEUTRAL))
    d = soft_deadband(rot.delta, deadband)
    t = rot.t_ms
    hold, ease = p.hold_s * 1000.0, max(p.ease_s * 1000.0, 1.0)
    right = np.clip(np.searchsorted(t, grid), 0, len(t) - 1)
    left = np.clip(right - 1, 0, len(t) - 1)
    near_left, near_right = np.abs(grid - t[left]), np.abs(t[right] - grid)
    gap = np.abs(t[right] - t[left])
    bridge = (gap <= 2 * hold) & (right != left) & (t[right] >= grid) & (t[left] <= grid)
    lin = np.interp(grid, t, d)
    nearest = np.where(near_left <= near_right, d[left], d[right])
    value = np.where(bridge, lin, nearest)
    dist = np.where(bridge, 0.0, np.minimum(near_left, near_right))
    weight = np.where(dist <= hold, 1.0, 0.5 + 0.5 * np.cos(np.pi * np.clip((dist - hold) / ease, 0.0, 1.0)))
    return grid, NEUTRAL + np.clip(gain * value, -p.max_swing, p.max_swing) * weight


def join_levels(scenes: Sequence[tuple[float, float, tuple[np.ndarray, np.ndarray]]], p: RollParams = DEFAULT_PARAMS
                ) -> tuple[np.ndarray, np.ndarray]:
    """The scenes' levels (start ms, end ms, (times, levels) of scene_level; every scene, those at 50 too) as one polyline
    (times, levels). Each scene's level moves to the next scene's over cut_ramp_s centred on the cut by a raised cosine
    (at most half of either scene, so ramps never overlap): the line goes straight from one level to the other, not
    through 50."""
    rows = sorted(scenes, key=lambda r: r[0])
    if not rows:
        return np.empty(0), np.empty(0)
    half = [min(p.cut_ramp_s * 500.0, (b - a) / 2) for a, b, _ in rows]
    t_out: list[float] = []
    y_out: list[float] = []
    for k, (a, b, (t, y)) in enumerate(rows):
        lo = a + (half[k - 1] if k and half[k - 1] >= 1 and rows[k - 1][1] >= a else 0.0)
        hi = b - (half[k + 1] if k + 1 < len(rows) and half[k + 1] >= 1 else 0.0)
        keep = (t >= lo) & (t <= hi)
        t_out += list(t[keep])
        y_out += list(y[keep])
        if k + 1 < len(rows):
            na = rows[k + 1][0]
            h = min(half[k], half[k + 1])
            nt, ny = rows[k + 1][2]
            y0, y1 = float(np.interp(na - h, t, y)), float(np.interp(na + h, nt, ny))
            if h >= 1:
                ramp = np.linspace(na - h, na + h, 9)
                t_out += list(ramp)
                y_out += list(y0 + (y1 - y0) * (0.5 - 0.5 * np.cos(np.pi * (ramp - ramp[0]) / (ramp[-1] - ramp[0]))))
            else:
                t_out += [na, na + 1e-3]
                y_out += [float(np.interp(na, t, y)), float(np.interp(na, nt, ny))]
    t_arr = np.maximum.accumulate(np.asarray(t_out, float))
    return t_arr, np.asarray(y_out, float)


def roll_actions(scenes: Sequence[tuple[float, float, Rotation | None]], gain: float, start_ms: float, end_ms: float,
                 p: RollParams = DEFAULT_PARAMS, *, deadband: float = 0.0) -> list[Action]:
    """The roll axis over start_ms..end_ms: `scenes` (start ms, end ms, rotation or None; every scene, those at 50
    too) each as scene_level (with the dead band `deadband`), joined (join_levels), rounded to whole points."""
    end_ms = max(end_ms, start_ms)
    line = join_levels([(a, b, scene_level(r, a, b, gain, p, deadband=deadband)) for a, b, r in scenes], p)
    grid = {float(start_ms), float(end_ms)}
    if len(line[0]):
        grid.update(float(x) for x in line[0] if start_ms <= x <= end_ms)
    times = np.array(sorted(grid))
    level = np.interp(times, *line) if len(line[0]) else np.full(len(times), float(NEUTRAL))
    out: dict[int, int] = {}  # two points that round to one time: the later one stays
    for a, v in zip(times, level):
        out[int(round(a))] = int(round(min(100, max(0, v))))
    return [Action(a, v) for a, v in out.items()]
