"""The roll axis (R1): the sideways shift of the penis against the vulva, written only where it is clear.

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

Pure (no video, no AI): everything comes from the boxes the analysis saved. A scene without both parts, a rest scene
and a scene whose parts were not detected stay at 50: the action region alone has no position track (the analysis
keeps its integrated stroke signal, not a 2D position), so there is no fallback for it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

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
                 p: RollParams = DEFAULT_PARAMS) -> list[Action]:
    """The roll axis over start_ms..end_ms from the scenes' part detections (one entry per non-resting scene; None
    where it has none): 50, with the clear stretches of every scene written into it. Stretches of different
    scenes do not overlap (a track never crosses a cut)."""
    stretches = sorted((s for parts_ in parts for s in scene_stretches(parts_, p)), key=lambda s: s.t_ms[0])
    if stretches:
        start_ms, end_ms = min(start_ms, stretches[0].t_ms[0]), max(end_ms, max(s.t_ms[-1] for s in stretches))
    out = [Action(int(round(start_ms)), NEUTRAL)]
    for s in stretches:
        out += stretch_actions(s, gain, p)
    out.append(Action(int(round(max(end_ms, start_ms))), NEUTRAL))
    return out
