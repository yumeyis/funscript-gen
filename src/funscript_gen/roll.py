"""The roll axis (R1): each scene's tilt from its initial penis axis, plus the sideways shift of the penis, where clear.

Two things drive it. Per scene the tilt of the penis's initial axis from the picture's vertical sets a held level
(initial_axis, tilt_level, tilt_track; the section below); inside the stretches of a clear sideways shift (the rest of
this docstring) the shift is added to that level.

Hand-made multi-axis scripts leave roll at 50 almost everywhere (PLAN 2026-11-16: standard deviation 1.4-8, a few
small moves), and a whole-picture cue (the flow's curl) was worse than a constant 50. So this is gated hard: the
default is 50, and roll is written for a stretch of a scene only when every one of these holds.

* The part boxes (tracking.parts: `ScenePlan.parts_found`, penis and vulva at part_fps) show both parts in
  `min_cover` of the stretch's samples (gaps up to `max_gap_s` are bridged) and the track does not jump (a jump of
  more than `jump` of the frame diagonal is a different box, not a move), for at least `min_segment_s`.
* The stroke has an axis: the principal direction of the fast part of the penis-to-vulva vector (what is left after
  removing its `slow_s` moving mean) explains at least `min_axis_ratio` of its variance, and the stroke is at least
  `min_stroke` of the diagonal long (5th to 95th percentile along the axis).
* The slow part of the vector, across that axis (the penis moving sideways against the vulva, so the camera's
  motion cancels), is at least `enter` stroke lengths (and `min_shift` of the frame diagonal) from where the track
  started, and stays there (down to `exit`) for at least `min_shift_s`. Roll is a position, so a shift that is held
  stays: the stretch lasts as long as the penis stays away from where it began.

Inside such a stretch roll is 50 + `gain` points per stroke length of that offset (at most `max_swing` either way),
tapering to 50 over `ramp_s` at both ends. Positive: the penis shifted toward the right of the picture (when the
stroke is vertical; the axis is turned so its perpendicular points right, downward when the stroke is horizontal).
That sign is not checked against hand-made scripts (they hold too few roll moves with part boxes in view), and the
whole axis is only as right as the part boxes.

Initial axis and tilt. The axis is the line of the penis in the picture when it first shows in the scene, as an angle
(a line, so base and tip do not matter), judged from the penis only (never from the action region: PLAN 2026-11-17, the
user found the region's motion inaccurate), from the first of these that is usable: the AI's shaft (`ScenePlan.shaft`,
base to tip in the first frame, at least `min_shaft_px` long); the part boxes of the scene's window with both the
penis and the vulva (the stroke axis of the penis-to-vulva vector, or when there is no clear stroke the direction of its
mean, the penis against the vulva); the penis box alone (its median over the window) together with the flow pattern the
analysis saved (`ScenePlan.sign_pattern`): the orientation tensor of the pattern's vectors in the cells inside the
box, so opposite directions do not cancel, only where the motion is clearly along one line (`min_coherence`) and the
pattern covers the box (`min_box_cover`, at least `min_box_cells` cells). That is the motion of the penis itself, over
the whole scene (the analysis keeps no per-time pattern). The box's own shape is never used: it cannot tell "/" from
"\\". The window (first_window) is the first `init_s` seconds of the scene when the penis shows for `init_min_s` of
them; when it does not (the scene opens on something else), the first `init_s` seconds from where it does, searched
forward through the scene; one window for all the box sources. The boxes come from `ScenePlan.parts_found`, or, for a
scene that has none, from `ScenePlan.roll_parts` (detected when roll is on, looking forward from the start of the scene
until the penis shows; pipeline.collect_roll_parts). A scene without a penis has no axis. The level the axis gives
still holds over the whole scene, also the time before the window (the tilt is a property of the scene, not of the
moment); the window's start is kept in the InitialAxis (`from_ms`) and shown when it is `late_s` or more after the
scene's start. The tilt is the line's angle from the picture's vertical in
degrees, positive when its top leans to the right of the picture ("/"), negative for "\\" (-90..90]. The tilt drives roll
only for a vertical-ish scene: a line more than `max_tilt` from vertical is a horizontal stroke (no roll), and a tilt
under `min_tilt` is not clear (50). Otherwise the scene's level is 50 + gain per degree of tilt (at most `max_swing`
points either way), held over the scene, moving to the next scene's level over `tilt_ramp_s` centred on the cut (it goes
straight from one level to the other, not through 50). Rest and skipped scenes, scenes without a stroke and scenes
without a usable source are 50. The sign is not checked against a device or hand-made scripts (PLAN 2026-11-17).

Pure (no video, no AI): everything comes from the boxes, the shaft and the pattern the analysis saved. A scene without both parts, a rest scene
and a scene whose parts were not detected stay at 50: the action region alone has no position track (the analysis
keeps its integrated stroke signal, not a 2D position), so there is no fallback for it.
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

    slow_s: float = 2.5  # the slow part of the track: its moving mean over this long (well above a stroke's period)
    max_gap_s: float = 0.5  # a gap without both boxes up to this long is bridged
    min_segment_s: float = 6.0  # a track needs this much time of consecutive boxes
    min_cover: float = 0.8  # share of a segment's samples with both boxes
    jump: float = 0.15  # frame diagonals: a jump of the vector between two samples that big breaks the track
    min_axis_ratio: float = 0.8  # share of the fast part's variance along the stroke axis
    min_stroke: float = 0.015  # frame diagonals: shortest stroke (5th to 95th percentile along the axis)
    enter: float = 0.75  # stroke lengths: the offset a stretch starts at
    exit: float = 0.4  # ... and the one it holds until
    min_shift: float = 0.03  # frame diagonals (about 32 px of 960): the offset must also be this far, so that a short
    # stroke does not turn the boxes' jitter into a shift (the offsets in dev clips never passed 0.015)
    min_shift_s: float = 2.0  # the offset must stay past `enter` this long
    ramp_s: float = 1.0  # taper to 50 at both ends of a stretch
    max_swing: int = 30  # most points either side of 50 (hand-made roll moves go 20..80)
    step_ms: int = 250  # one point this often inside a stretch (the offset is slow)
    # the initial axis and the tilt
    min_shaft_px: float = 20.0  # the AI's shaft must be this long (pixels of the video; the frame size is not saved)
    init_s: float = 6.0  # the part boxes of this many seconds give the axis: the first window of this length in the scene
    init_min_s: float = 2.0  # ... in which the penis shows for at least this long (first_window), both boxes for the boxes source
    late_s: float = 1.0  # a window that starts this long after the scene's start is "from a later time" (shown, drawn from there)
    scan_s: float = 30.0  # how far into a scene the detection for roll (pipeline.collect_roll_parts) looks for the penis
    max_windows: int = 3  # ... and how many windows after the first seconds it detects at most, one per sighting
    min_offset: float = 0.02  # frame diagonals: the mean penis-to-vulva vector must be this long to give an axis
    min_consistency: float = 0.8  # ... and point one way (|mean| / mean |v|)
    min_coherence: float = 0.6  # the flow pattern: (l1 - l2) / (l1 + l2) of its orientation tensor
    min_box_cells: int = 4  # the penis box must hold at least this many cells of the flow pattern ...
    min_box_cover: float = 0.5  # ... and the pattern must be non-zero in this share of them (it is 0 outside its region)
    min_tilt: float = 10.0  # degrees: a smaller tilt is not clear
    max_tilt: float = 45.0  # degrees: a line further from vertical is a horizontal stroke
    tilt_ramp_s: float = 1.0  # the level moves to the next scene's over this long, centred on the cut


DEFAULT_PARAMS = RollParams()


@dataclass
class Stretch:
    """One clear stretch of a scene: the offset in stroke lengths at each sample, and what the gate saw."""

    t_ms: np.ndarray
    offset: np.ndarray  # stroke lengths, positive: toward the right of the picture
    axis: tuple[float, float]  # the stroke's unit direction in the picture (x right, y down)
    ratio: float  # share of the fast part's variance along the axis
    stroke: float  # frame diagonals
    cover: float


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


def _smooth(x: np.ndarray, k: int) -> np.ndarray:
    """Moving mean over k samples (odd), the ends held."""
    k = max(1, int(k) | 1)
    if k == 1:
        return x.copy()
    pad = np.pad(x, ((k // 2, k // 2), (0, 0)), mode="edge")
    kernel = np.ones(k) / k
    return np.stack([np.convolve(pad[:, j], kernel, mode="valid") for j in range(x.shape[1])], axis=1)


def _perpendicular(axis: np.ndarray) -> np.ndarray:
    """The unit vector across the stroke axis that points right (down when the axis is horizontal)."""
    n = np.array([-axis[1], axis[0]])
    if n[0] < -1e-9 or (abs(n[0]) <= 1e-9 and n[1] < 0):
        n = -n
    return n


def segments(t_ms: np.ndarray, vec: np.ndarray, p: RollParams = DEFAULT_PARAMS) -> list[tuple[int, int, float, np.ndarray]]:
    """The tracks of one scene's penis-to-vulva vector (`vec`: (n, 2) frame diagonals, NaN where a box is missing, one
    row per sample of `t_ms`) that pass the boxes' tests: (first sample, last sample, share of samples with both
    boxes, the vector with the gaps bridged). Each is at least min_segment_s long, has at least min_cover and no jump."""
    n = len(t_ms)
    if n < 3:
        return []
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
            if hi - lo + 1 < p.min_segment_s * fps:
                continue
            valid = ok[lo:hi + 1]
            if valid.mean() < p.min_cover:
                continue
            idx = np.arange(lo, hi + 1)
            v = np.stack([np.interp(idx, idx[valid], vec[idx[valid], j]) for j in (0, 1)], axis=1)
            out.append((lo, hi, float(valid.mean()), v))
    return out


def stroke_axis(v: np.ndarray, fps: float, p: RollParams = DEFAULT_PARAMS) -> tuple[np.ndarray, float, float, np.ndarray]:
    """(unit axis, share of the fast part's variance along it, stroke length in frame diagonals, the slow part) of a
    segment's vector track."""
    slow = _smooth(v, round(p.slow_s * fps))
    fast = v - slow
    centred = fast - fast.mean(axis=0)
    values, vectors = np.linalg.eigh(centred.T @ centred / len(fast))
    axis = vectors[:, 1]
    along = centred @ axis
    ratio = float(values[1] / values.sum()) if values[1] > 1e-12 else 0.0
    return axis, ratio, float(np.percentile(along, 95) - np.percentile(along, 5)), slow


def lateral_offset(slow: np.ndarray, axis: np.ndarray, stroke: float, fps: float,
                   p: RollParams = DEFAULT_PARAMS) -> np.ndarray:
    """The slow part of a segment's vector across the stroke axis, from where the track starts (the median of its
    first slow_s), in stroke lengths. Positive: toward the right of the picture."""
    side = slow @ _perpendicular(axis)
    return (side - np.median(side[:max(1, round(p.slow_s * fps))])) / stroke


def track(t_ms: np.ndarray, vec: np.ndarray, p: RollParams = DEFAULT_PARAMS) -> list[Stretch]:
    """The clear stretches of one scene's penis-to-vulva vector track, see the module docstring."""
    if len(t_ms) < 3:
        return []
    fps = 1000.0 / max(float(np.median(np.diff(t_ms))), 1e-6)
    out: list[Stretch] = []
    for lo, hi, cover, v in segments(t_ms, vec, p):
        axis, ratio, stroke, slow = stroke_axis(v, fps, p)
        if ratio < p.min_axis_ratio or stroke < p.min_stroke:
            continue
        offset = lateral_offset(slow, axis, stroke, fps, p)
        t = t_ms[lo:hi + 1]
        enter = max(p.enter, p.min_shift / stroke)  # in stroke lengths
        out += [Stretch(t[a:b + 1], offset[a:b + 1], (float(axis[0]), float(axis[1])), ratio, stroke, cover)
                for a, b in _shifted(offset, fps, enter, enter * p.exit / p.enter, p.min_shift_s)]
    return out


def _shifted(offset: np.ndarray, fps: float, enter: float, exit: float, min_s: float) -> list[tuple[int, int]]:
    """(first, last) sample of the stretches where |offset| reached `enter` for at least `min_s` seconds in a row,
    widened to where it is still past `exit`."""
    mag = np.abs(offset)
    out: list[tuple[int, int]] = []
    i, n = 0, len(mag)
    while i < n:
        if mag[i] < enter:
            i += 1
            continue
        j = i
        while j + 1 < n and mag[j + 1] >= enter:
            j += 1
        if (j - i + 1) / fps >= min_s:
            a, b = i, j
            while a > 0 and mag[a - 1] >= exit and (not out or a - 1 > out[-1][1]):
                a -= 1
            while b + 1 < n and mag[b + 1] >= exit:
                b += 1
            if out and a <= out[-1][1]:
                out[-1] = (out[-1][0], b)
            else:
                out.append((a, b))
            j = b
        i = j + 1
    return out


def scene_stretches(parts: tuple | None, p: RollParams = DEFAULT_PARAMS) -> list[Stretch]:
    """The clear stretches of a scene from its saved part detection (`ScenePlan.parts_found`: times, boxes per frame,
    frame size); none without one."""
    if not parts:
        return []
    times, boxes, size = parts
    if len(times) < 3 or not boxes:
        return []
    pen, pus = centres(boxes, size)
    return track(np.asarray(times, float), pen - pus, p)


SOURCES = ("ai", "boxes", "penis")  # where an initial axis can come from, in the order tried: the AI's shaft, the
# penis and vulva boxes, the penis box's own motion. Always the penis: the action region is not a source.


@dataclass(frozen=True)
class InitialAxis:
    """A scene's initial penis axis: the line's tilt from the picture's vertical (degrees in (-90, 90], positive when
    its top leans to the right), where it came from (SOURCES), how sure that source was (0..1) and where the line is
    (`line`: the top point's x and y, the bottom point's x and y, in 0..1 of the picture; the AI's shaft points, else
    through the median penis box's centre, 0.8 of the box's longer side long; None when not known) and `from_ms`: the
    video time (ms) where the window the line was judged from starts, when that is `late_s` or more after the scene's
    start (the penis was not in sight before it); None when it is at the start, and for the AI's shaft (the first frame)."""

    tilt: float
    source: str
    confidence: float
    line: tuple[float, float, float, float] | None = None
    from_ms: float | None = None

    def reason(self, p: RollParams = DEFAULT_PARAMS) -> str:
        """"" when the tilt drives roll, else why not: "horizontal" or "small"."""
        if abs(self.tilt) > p.max_tilt:
            return "horizontal"
        return "small" if abs(self.tilt) < p.min_tilt else ""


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
    return tuple(float(v) for v in np.median(np.asarray(found, float), axis=0)), (int(size[0]), int(size[1]))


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


def initial_axis(plan: Any, p: RollParams = DEFAULT_PARAMS) -> InitialAxis | None:
    """The scene's initial penis axis from the first usable source (see the module docstring); None for a rest or
    skipped scene, a scene that is not flow or has no stroke (no actions), and when no source is usable (no penis
    in sight). `plan` is a pipeline.ScenePlan (a rendered one: it needs its signal)."""
    if plan.skip or plan.rest or plan.mode != "flow" or plan.signal is None or not len(plan.signal.actions):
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


def tilt_level(axis: InitialAxis | None, gain: float, p: RollParams = DEFAULT_PARAMS) -> float:
    """The roll level a scene holds from its initial axis: 50 + gain per degree of tilt (at most max_swing points either
    way) when the tilt is clear and the scene is not horizontal, else 50."""
    if axis is None or axis.reason(p):
        return float(NEUTRAL)
    return NEUTRAL + float(np.clip(gain * axis.tilt, -p.max_swing, p.max_swing))


def tilt_track(scenes: Sequence[tuple[float, float, float]], p: RollParams = DEFAULT_PARAMS) -> tuple[np.ndarray, np.ndarray]:
    """The scene levels (start ms, end ms, level; every scene, those at 50 too) as a polyline: (times, levels). Each
    level is held over its scene and moves to the next scene's level over tilt_ramp_s centred on the cut by a raised
    cosine (at most half of either scene, so ramps never overlap). The line goes straight from level to level: two
    scenes tilted the same way do not dip to 50 between them."""
    rows = sorted(scenes)
    if not rows:
        return np.empty(0), np.empty(0)
    t, y = [rows[0][0]], [rows[0][2]]
    for (a0, a1, a), (b0, b1, b) in zip(rows, rows[1:]):
        cut = b0
        h = min(p.tilt_ramp_s * 500.0, (a1 - a0) / 2, (b1 - b0) / 2)
        if a != b and h >= 1:
            ramp = np.linspace(cut - h, cut + h, 9)
            t += list(ramp)
            y += list(a + (b - a) * (0.5 - 0.5 * np.cos(np.pi * (ramp - ramp[0]) / (ramp[-1] - ramp[0]))))
        else:
            t += [cut, cut + 1e-3]
            y += [a, b]
    t.append(rows[-1][1])
    y.append(rows[-1][2])
    t_arr = np.maximum.accumulate(np.asarray(t, float))
    return t_arr, np.asarray(y, float)


def stretch_actions(stretch: Stretch, gain: float, p: RollParams = DEFAULT_PARAMS) -> list[Action]:
    """The stretch as actions: 50 at both ends, the offset in between (50 + gain per stroke length, at most
    max_swing), tapered by a raised cosine over ramp_s from each end, one action per step_ms."""
    t = stretch.t_ms
    if len(t) < 2:
        return []
    ramp = max(p.ramp_s * 1000.0, 1.0)
    edge = np.minimum(t - t[0], t[-1] - t) / ramp
    taper = np.where(edge >= 1, 1.0, 0.5 - 0.5 * np.cos(np.pi * np.clip(edge, 0, 1)))
    value = NEUTRAL + np.clip(gain * stretch.offset, -p.max_swing, p.max_swing) * taper
    grid = np.unique(np.concatenate([np.arange(t[0], t[-1], p.step_ms), [t[-1]]]))
    return [Action(int(round(a)), int(round(min(100, max(0, v)))))
            for a, v in zip(grid, np.interp(grid, t, value))]


def roll_actions(parts: Sequence[tuple | None], gain: float, start_ms: float, end_ms: float,
                 p: RollParams = DEFAULT_PARAMS, track: tuple[np.ndarray, np.ndarray] | None = None) -> list[Action]:
    """The roll axis over start_ms..end_ms from the scenes' part detections (one entry per non-resting scene; None
    where it has none): the scene levels of `track` (tilt_track: times, levels; 50 without one) with the clear
    sideways stretches of every scene added to it (what they differ from 50 by). Stretches of different scenes do not
    overlap (a track never crosses a cut)."""
    stretches = sorted((s for parts_ in parts for s in scene_stretches(parts_, p)), key=lambda s: s.t_ms[0])
    if stretches:
        start_ms, end_ms = min(start_ms, stretches[0].t_ms[0]), max(end_ms, max(s.t_ms[-1] for s in stretches))
    end_ms = max(end_ms, start_ms)
    shift = [stretch_actions(s, gain, p) for s in stretches]
    grid = {float(start_ms), float(end_ms)}
    grid.update(float(a.at) for acts in shift for a in acts)
    if track is not None and len(track[0]):
        grid.update(float(x) for x in track[0] if start_ms <= x <= end_ms)
    times = np.array(sorted(grid))
    level = np.interp(times, *track) if track is not None and len(track[0]) else np.full(len(times), float(NEUTRAL))
    for acts in shift:  # outside its stretch each adds nothing
        level = level + np.interp(times, [a.at for a in acts], [a.pos - NEUTRAL for a in acts], left=0.0, right=0.0)
    out: dict[int, int] = {}  # two points that round to one time: the later one stays
    for a, v in zip(times, level):
        out[int(round(a))] = int(round(min(100, max(0, v))))
    return [Action(a, v) for a, v in out.items()]
