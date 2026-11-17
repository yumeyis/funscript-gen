"""The roll axis (R1): the sideways shift of the penis against the vulva, written only where it is clear."""

import dataclasses

import numpy as np
import pytest

from funscript_gen import roll
from funscript_gen.axes import derive_axes, enabled
from funscript_gen.export.funscript import Action, Funscript
from funscript_gen.options import BY_NAME, UI_OPTIONS, OptionError, build, defaults, resolve, values_of
from funscript_gen.pipeline import PipelineOptions, ScenePlan
from funscript_gen.video.scenes import Scene

SIZE = (960, 540)
FPS = 10.0


def _parts(seconds: float, shift=lambda t: (0.0, 0.0), axis=(0.0, 1.0), stroke_px: float = 40.0, hz: float = 2.0,
           present=lambda i: True, vulva_at=(480.0, 300.0), start_ms: float = 0.0):
    """(times, boxes, size) like ScenePlan.parts_found: a vulva box that stays and a penis box stroking `stroke_px`
    either side along `axis` at `hz`, its centre moved by shift(seconds since the start) = (dx, dy) pixels."""
    times = [start_ms + i * 1000 / FPS for i in range(int(seconds * FPS))]
    boxes = []
    for i, t_ms in enumerate(times):
        t = t_ms / 1000
        if not present(i):
            boxes.append([])
            continue
        s = stroke_px * np.sin(2 * np.pi * hz * t)
        dx, dy = shift((t_ms - start_ms) / 1000)
        cx, cy = vulva_at[0] + axis[0] * s + dx, vulva_at[1] - 120 + axis[1] * s + dy
        boxes.append([((cx - 30, cy - 60, cx + 30, cy + 60), "penis", 0.9),
                      ((vulva_at[0] - 40, vulva_at[1] - 30, vulva_at[0] + 40, vulva_at[1] + 30), "pussy", 0.8)])
    return times, boxes, SIZE


def _sideways(t: float) -> tuple[float, float]:
    """Still for 4 s, then 3 s to 100 px to the right, and held."""
    return (100.0 * min(max((t - 4.0) / 3.0, 0.0), 1.0), 0.0)


def test_a_sideways_shift_across_the_stroke_makes_a_stretch_toward_the_shift():
    stretches = roll.scene_stretches(_parts(20, _sideways))
    assert len(stretches) == 1
    s = stretches[0]
    assert s.axis[1] == pytest.approx(1.0, abs=0.05) or s.axis[1] == pytest.approx(-1.0, abs=0.05)  # a vertical stroke
    assert s.ratio > 0.95 and s.stroke == pytest.approx(80 / np.hypot(*SIZE), rel=0.1)
    assert s.offset[-1] > 0 and s.offset.max() == pytest.approx(s.offset[-1], abs=0.2)  # to the right: positive
    assert s.offset.max() > 0.75
    left = roll.scene_stretches(_parts(20, lambda t: (-_sideways(t)[0], 0.0)))
    assert len(left) == 1 and left[0].offset.min() < -0.75 and left[0].offset[-1] < 0  # to the left: negative


def test_the_stroke_axis_is_found_wherever_it_points():
    slant = (np.cos(np.radians(45)), np.sin(np.radians(45)))  # a stroke along 45 degrees
    across = (-slant[1], slant[0])
    shifted = roll.scene_stretches(_parts(20, lambda t: tuple(across[k] * 100 * min(max((t - 4) / 3, 0), 1)
                                                                for k in (0, 1)), axis=slant))
    assert len(shifted) == 1 and abs(shifted[0].axis[0] * slant[0] + shifted[0].axis[1] * slant[1]) > 0.99
    along = roll.scene_stretches(_parts(20, lambda t: tuple(slant[k] * 100 * min(max((t - 4) / 3, 0), 1)
                                                             for k in (0, 1)), axis=slant))
    assert along == []  # the same move along the stroke is not roll


def test_motion_along_the_stroke_is_not_roll():
    assert roll.scene_stretches(_parts(20, lambda t: (0.0, 100.0 * min(max((t - 4) / 3, 0), 1)))) == []  # sliding down
    assert roll.scene_stretches(_parts(20)) == []  # nothing moves sideways


def test_the_gate_wants_the_boxes_in_view_the_whole_time_and_a_long_enough_track():
    assert len(roll.scene_stretches(_parts(20, _sideways))) == 1
    assert roll.scene_stretches(_parts(20, _sideways, present=lambda i: i % 2 == 0)) == []  # both boxes in half the samples
    assert roll.scene_stretches(_parts(5, lambda t: (100.0 * min(t / 1.0, 1.0), 0.0))) == []  # 5 s is too short a track
    gap = roll.scene_stretches(_parts(20, _sideways, present=lambda i: not 80 <= i < 100))  # 2 s gap in the middle
    assert all(s.t_ms[0] < 8000 or s.t_ms[0] > 10000 for s in gap) and len(gap) <= 1  # the track is cut, not bridged
    bridged = roll.scene_stretches(_parts(20, _sideways, present=lambda i: not 80 <= i < 83))  # 0.3 s: bridged
    assert len(bridged) == 1


def test_a_short_or_small_shift_is_not_enough():
    pulse = lambda t: (100.0 if 8.0 <= t < 9.0 else 0.0, 0.0)  # one second, then back
    assert roll.scene_stretches(_parts(20, pulse)) == []
    small = lambda t: (8.0 * min(max((t - 4) / 3, 0), 1), 0.0)  # 8 px: 0.1 stroke lengths, below the absolute floor too
    assert roll.scene_stretches(_parts(20, small)) == []
    short_stroke = lambda t: (20.0 * min(max((t - 4) / 3, 0), 1), 0.0)  # 20 px of a 16 px stroke: many strokes' worth...
    assert roll.scene_stretches(_parts(20, short_stroke, stroke_px=8.0)) == []  # ...but below min_shift (0.03 of the diagonal)


def test_an_unclear_stroke_axis_or_a_jump_of_the_boxes_is_not_roll():
    rng = np.random.default_rng(1)
    noise = rng.normal(0, 30, (200, 2))
    parts = _parts(20, _sideways, stroke_px=0.0)  # no stroke at all: the jitter has no axis
    times, boxes, size = parts
    jittered = [[((b[0][0][0] + noise[i, 0], b[0][0][1] + noise[i, 1], b[0][0][2] + noise[i, 0],
                   b[0][0][3] + noise[i, 1]), "penis", 0.9), b[1]] for i, b in enumerate(boxes)]
    assert roll.scene_stretches((times, jittered, size)) == []
    # the penis box swaps to another one 100 px away every 5 s: a jump, not a move
    times, boxes, size = _parts(20)
    swapped = [[(((b[0][0][0] + (200 if (i // 50) % 2 else 0)), b[0][0][1], b[0][0][2] + (200 if (i // 50) % 2 else 0),
                  b[0][0][3]), "penis", 0.9), b[1]] for i, b in enumerate(boxes)]
    assert roll.scene_stretches((times, swapped, size)) == []


def test_no_boxes_or_only_one_part_makes_nothing():
    assert roll.scene_stretches(None) == [] and roll.scene_stretches(([], [], SIZE)) == []
    times, boxes, size = _parts(20, _sideways)
    penis_only = [[b[0]] for b in boxes]
    assert roll.scene_stretches((times, penis_only, size)) == []  # nothing cancels the camera's motion


def test_the_stretch_tapers_to_fifty_at_both_ends_and_follows_the_offset_between():
    s = roll.scene_stretches(_parts(20, _sideways))[0]
    acts = roll.stretch_actions(s, 20.0)
    assert acts[0].pos == 50 and acts[-1].pos == 50
    assert [a.at for a in acts] == sorted({a.at for a in acts}) and acts[0].at == round(s.t_ms[0])
    ramp = [a.pos for a in acts if a.at <= acts[0].at + 1000]
    assert ramp == sorted(ramp) and ramp[0] == 50 and ramp[-1] > 50  # a rising ramp, no step
    assert max(abs(a.pos - 50) for a in acts) <= roll.DEFAULT_PARAMS.max_swing  # the swing is capped
    mid = min(acts, key=lambda a: abs(a.at - (s.t_ms[0] + s.t_ms[-1]) / 2))
    assert mid.pos == round(50 + min(20.0 * s.offset[np.argmin(abs(s.t_ms - mid.at))], 30))
    left = roll.stretch_actions(roll.scene_stretches(_parts(20, lambda t: (-_sideways(t)[0], 0.0)))[0], 20.0)
    assert min(a.pos for a in left) < 50 and max(a.pos for a in left) <= 50  # toward the left: below 50
    assert roll.stretch_actions(dataclasses.replace(s, t_ms=s.t_ms[:1], offset=s.offset[:1]), 20.0) == []


def test_roll_actions_are_fifty_outside_the_stretches_and_span_the_script():
    parts = [None, _parts(20, _sideways, start_ms=10_000.0)]
    acts = roll.roll_actions(parts, 20.0, 0, 40_000)
    assert acts[0] == Action(0, 50) and acts[-1] == Action(40_000, 50)
    assert max(abs(a.pos - 50) for a in acts) > 5
    inside = [a for a in acts if 10_000 < a.at < 30_000]
    assert inside and all(a.at == int(a.at) for a in acts) and [a.at for a in acts] == sorted(a.at for a in acts)
    assert [a.pos for a in roll.roll_actions([None, ([], [], SIZE)], 20.0, 100, 900)] == [50, 50]  # nothing clear
    assert roll.roll_actions([], 20.0, 0, 0) == [Action(0, 50)]


def _plans() -> list[ScenePlan]:
    return [ScenePlan(Scene(0, 0, 10_000), rest=True, parts_found=_parts(10, _sideways)),
            ScenePlan(Scene(1, 10_000, 30_000), parts_found=_parts(20, _sideways, start_ms=10_000.0)),
            ScenePlan(Scene(2, 30_000, 40_000))]


def _script() -> Funscript:
    return Funscript([Action(0, 0), Action(20_000, 100), Action(40_000, 0)], metadata={"title": "clip"})


def test_derive_axes_makes_roll_only_when_it_is_on_and_leaves_the_stroke_alone():
    script = _script()
    assert derive_axes(script, _plans(), PipelineOptions()) == {}
    axes = derive_axes(script, _plans(), PipelineOptions(roll=True))
    assert list(axes) == ["R1"] and axes["R1"].metadata == script.metadata
    acts = axes["R1"].actions
    assert acts[0] == Action(0, 50) and acts[-1] == Action(40_000, 50)
    assert max(abs(a.pos - 50) for a in acts) > 5 and all(a.at >= 10_000 for a in acts if a.pos != 50)  # not in the rest scene
    assert all(a.at < 10_000 or a.at > 30_000 for a in acts[:1] + acts[-1:])
    assert script.actions == _script().actions  # the stroke is not touched
    gain = derive_axes(script, _plans(), PipelineOptions(roll=True, roll_gain=40.0))["R1"].actions
    assert max(abs(a.pos - 50) for a in gain) > max(abs(a.pos - 50) for a in acts)
    # without clear boxes (no part detection, or none shifting) roll is two points at 50, written simplified
    flat = derive_axes(script, [ScenePlan(Scene(0, 0, 40_000))], PipelineOptions(roll=True))["R1"].actions
    assert flat == [Action(0, 50), Action(40_000, 50)]
    assert derive_axes(Funscript([]), [], PipelineOptions(roll=True))["R1"].actions == [Action(0, 50)]


def test_roll_comes_between_twist_and_pitch_and_is_one_option_pair():
    assert [axis for axis, _ in enabled(PipelineOptions(pitch=True, roll=True, twist=True, surge=True))] == [
        "L1", "R0", "R1", "R2"]
    assert enabled(PipelineOptions(roll=True, roll_gain=30.0)) == [("R1", 30.0)]
    assert list(derive_axes(_script(), _plans(), PipelineOptions(pitch=True, roll=True))) == ["R1", "R2"]
    assert not defaults()["roll"] and defaults()["roll_gain"] == 20.0 and BY_NAME["roll"].stage == "render"
    opts = build(resolve({"roll": True, "roll_gain": 35}))
    assert opts.roll and opts.roll_gain == 35 and values_of(opts)["roll_gain"] == 35
    assert {"roll", "roll_gain"} <= {o.name for o in UI_OPTIONS}
    for bad in ({"roll_gain": 0}, {"roll_gain": 51}):
        with pytest.raises(OptionError):
            build(resolve(bad))


def test_the_axis_is_read_back_as_roll(tmp_path):
    from funscript_gen import multiaxis
    from funscript_gen.axes import axis_path, save_script

    script = _script()
    axes = derive_axes(script, _plans(), PipelineOptions(roll=True))
    out = tmp_path / "video.funscript"
    paths = save_script(script, axes, out)
    assert paths[1] == axis_path(out, "R1") == tmp_path / "video.roll.funscript"
    plan = multiaxis.classify(paths)
    assert plan.kind == "merge" and not plan.problems and list(plan.sets[0].axes) == ["R1"]


def test_the_cli_reports_roll_apart_from_the_axes_derived_from_the_stroke(tmp_path, capsys):
    from funscript_gen import cli
    from funscript_gen.pipeline import PipelineResult

    result = PipelineResult(_script(), _plans())
    cli._report(result, PipelineOptions(roll=True, pitch=True), tmp_path / "v.funscript", False)
    out = " ".join(capsys.readouterr().out.split())
    assert "derived from the stroke" in out and "roll (R1) measured from the picture" in out and "1" in out  # 10+ s clear
    assert "initial penis axis found in 0 of 3 scenes, tilted (roll) in 0" in out
    assert (tmp_path / "v.roll.funscript").exists() and (tmp_path / "v.pitch.funscript").exists()
    cli._report(result, PipelineOptions(roll=True), tmp_path / "w.funscript", False)
    out = " ".join(capsys.readouterr().out.split())
    assert "derived from the stroke" not in out and "R1 gain 20" in out


# ---------------------------------------------------------------- the initial axis and the tilt

def _stroking(i: int = 0, start: float | None = None, end: float | None = None, **kw) -> ScenePlan:
    """A flow scene with a stroke (one action pair), the way render() leaves it."""
    from funscript_gen.signal.process import ProcessedSignal

    start = i * 10_000.0 if start is None else start
    end = start + 10_000.0 if end is None else end
    t = np.array([start, end - 1])
    sig = ProcessedSignal(t, t * 0, t * 0, t * 0, t * 0, np.ones(2, bool), [Action(int(start), 0), Action(int(end) - 1, 100)])
    return ScenePlan(Scene(i, start, end), signal=sig, **kw)


def _pattern(vectors, rows: int = 6, cols: int = 8) -> np.ndarray:
    """A flow pattern holding `vectors` in its first cells and zero elsewhere."""
    out = np.zeros((rows, cols, 2), np.float32)
    for k, v in enumerate(vectors):
        out[k // cols, k % cols] = v
    return out


def test_the_tilt_is_the_lines_angle_from_vertical_positive_when_the_top_leans_right():
    assert roll.tilt_of((0, -1)) == pytest.approx(0) and roll.tilt_of((0, 5)) == pytest.approx(0)  # either end of a vertical line
    assert roll.tilt_of((1, -1)) == pytest.approx(45)  # "/": up and to the right
    assert roll.tilt_of((-1, 1)) == pytest.approx(45)  # the same line, pointed down
    assert roll.tilt_of((-1, -1)) == pytest.approx(-45) and roll.tilt_of((1, 1)) == pytest.approx(-45)  # "\\"
    assert roll.tilt_of((1, 0)) == roll.tilt_of((-1, 0)) == pytest.approx(90)  # horizontal: 90 either way
    assert roll.tilt_of((np.sin(np.radians(23)), -np.cos(np.radians(23)))) == pytest.approx(23)


def test_opposite_vectors_do_not_cancel_in_the_orientation_tensor():
    up, down = (0.0, -2.0), (0.0, 2.0)
    axis, coherence = roll.pattern_axis(_pattern([up, down, up, down]))
    assert coherence == pytest.approx(1.0) and abs(axis[1]) == pytest.approx(1.0)  # one vertical line, not zero motion
    lean = (np.sin(np.radians(20)), -np.cos(np.radians(20)))
    axis, coherence = roll.pattern_axis(_pattern([lean, tuple(-c for c in lean), lean]))
    assert roll.tilt_of(axis) == pytest.approx(20, abs=0.1) and coherence > 0.99
    # directions spread over the circle: no axis; and an empty pattern too
    spread = [(np.cos(a), np.sin(a)) for a in np.linspace(0, 2 * np.pi, 12, endpoint=False)]
    assert roll.pattern_axis(_pattern(spread)) is None and roll.pattern_axis(np.zeros((4, 4, 2))) is None
    # strong cells decide: a weak crossing motion does not turn the line
    axis, _ = roll.pattern_axis(_pattern([(0, -3), (0, 3), (0.5, 0.0)]))
    assert abs(roll.tilt_of(axis)) < 5


def test_the_ai_shaft_gives_the_axis_first_and_must_be_long_enough():
    plan = _stroking(direction=(50.0, -100.0), parts_found=_parts(10), sign_pattern=_pattern([(0, -1), (0, 1)]))
    axis = roll.initial_axis(plan)
    assert axis.source == "ai" and axis.tilt == pytest.approx(26.57, abs=0.01) and axis.confidence == 1.0
    base_to_tip_reversed = roll.initial_axis(_stroking(direction=(-50.0, 100.0)))
    assert base_to_tip_reversed.tilt == pytest.approx(axis.tilt)  # a line: base and tip do not matter
    short = _stroking(direction=(3.0, -10.0), parts_found=_parts(20))
    assert roll.initial_axis(short).source == "boxes"  # too short: the next source
    assert roll.initial_axis(_stroking(direction=(3.0, -10.0))) is None  # ... and without one, no axis


def test_the_ai_shaft_line_runs_through_the_shaft_points_top_first():
    plan = _stroking(direction=(60.0, -120.0), shaft=(0.4, 0.7, 0.5, 0.4))  # base low and left, tip high and right
    assert roll.initial_axis(plan).line == (0.5, 0.4, 0.4, 0.7)
    reversed_ = _stroking(direction=(-60.0, 120.0), shaft=(0.5, 0.4, 0.4, 0.7))  # base at the top: the same line
    assert roll.initial_axis(reversed_).line == (0.5, 0.4, 0.4, 0.7)
    assert roll.initial_axis(_stroking(direction=(60.0, -120.0))).line is None  # an older analysis has no points


def test_the_part_boxes_give_the_stroke_axis_of_the_first_seconds():
    slant = (np.sin(np.radians(30)), -np.cos(np.radians(30)))  # a stroke leaning right at the top
    plan = _stroking(parts_found=_parts(20, axis=slant), sign_pattern=_pattern([(1, 0), (-1, 0)]))
    axis = roll.initial_axis(plan)
    assert axis.source == "boxes" and axis.tilt == pytest.approx(30, abs=1.0) and axis.confidence > 0.9
    left = roll.initial_axis(_stroking(parts_found=_parts(20, axis=(-slant[0], slant[1]))))
    assert left.tilt == pytest.approx(-30, abs=1.0)  # leaning left
    # only the first init_s seconds count: a stroke that turns later does not move the initial axis
    times, boxes, size = _parts(20, axis=(0.0, 1.0))
    times2, boxes2, _ = _parts(20, axis=(1.0, 0.0), start_ms=6_000.0)
    mixed = (times[:60] + times2[:140], boxes[:60] + boxes2[:140], size)
    assert abs(roll.initial_axis(_stroking(parts_found=mixed)).tilt) < 5


def test_without_a_stroke_the_boxes_fall_back_to_the_direction_of_the_mean_vector():
    # the penis box sits up and to the right of the vulva, still: the line through them leans right at the top
    times = [i * 100.0 for i in range(60)]
    box = lambda cx, cy, w, h, name: ((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), name, 0.9)
    boxes = [[box(520.0, 200.0, 40, 40, "penis"), box(480.0, 300.0, 40, 40, "pussy")] for _ in times]
    axis = roll.initial_axis(_stroking(parts_found=(times, boxes, SIZE)))
    assert axis.source == "boxes" and axis.tilt == pytest.approx(np.degrees(np.arctan2(40, 100)), abs=0.5)
    assert axis.confidence == pytest.approx(1.0)
    # boxes on top of each other: no direction
    on_top = [[box(480.0, 300.0, 40, 40, "penis"), box(481.0, 300.0, 40, 40, "pussy")] for _ in times]
    assert roll.initial_axis(_stroking(parts_found=(times, on_top, SIZE))) is None
    # too little time with both boxes
    sparse = [b if i < 10 else [] for i, b in enumerate(boxes)]
    assert roll.initial_axis(_stroking(parts_found=(times, sparse, SIZE))) is None


def _penis_only(seconds: float = 6.0, box=(450.0, 90.0, 510.0, 270.0), present=lambda i: True):
    """(times, boxes, size) with a penis box (frame pixels) in every frame and no vulva."""
    times = [i * 1000 / FPS for i in range(int(seconds * FPS))]
    return times, [[(box, "penis", 0.9)] if present(i) else [] for i in range(len(times))], SIZE


def _box_pattern(lean_deg: float, box=(450.0, 90.0, 510.0, 270.0), outside=(1.0, 0.0), rows: int = 6, cols: int = 8):
    """A flow pattern of the 960 x 540 frame: vectors along a line `lean_deg` from vertical in the cells whose centres
    lie inside `box` (alternating directions), `outside` in every other cell."""
    a = np.radians(lean_deg)
    along = np.array([np.sin(a), -np.cos(a)])
    out = np.zeros((rows, cols, 2), np.float32)
    for r in range(rows):
        for c in range(cols):
            x, y = (c + 0.5) / cols * SIZE[0], (r + 0.5) / rows * SIZE[1]
            inside = box[0] <= x <= box[2] and box[1] <= y <= box[3]
            out[r, c] = (along * (1 if (r + c) % 2 else -1) if inside else np.asarray(outside) * 3)
    return out


BOX = (400.0, 90.0, 560.0, 270.0)  # holds the cells at x 420, 540 and y 135, 225 of _box_pattern's grid


def _seen(lean_deg: float) -> dict:
    """ScenePlan fields for a penis in BOX whose motion leans `lean_deg` from vertical."""
    return dict(parts_found=_penis_only(box=BOX), sign_pattern=_box_pattern(lean_deg, BOX))


def test_the_penis_box_alone_gives_the_axis_of_the_motion_inside_it_only():
    # cell centres lie at x = 60 + 120 k and y = 45 + 90 k: this box holds the columns 420, 540 and the rows 135, 225
    box = (400.0, 90.0, 560.0, 270.0)
    plan = _stroking(parts_found=_penis_only(box=box), sign_pattern=_box_pattern(25, box))  # the rest moves sideways
    axis = roll.initial_axis(plan)
    assert axis.source == "penis" and axis.tilt == pytest.approx(25, abs=0.1) and axis.confidence > 0.99
    # the line goes through the box's centre, 0.8 of its longer side long, its top leaning right
    tx, ty, bx, by = axis.line
    assert (tx + bx) / 2 == pytest.approx(480 / 960) and (ty + by) / 2 == pytest.approx(180 / 540)
    assert np.hypot((tx - bx) * 960, (ty - by) * 540) == pytest.approx(0.8 * 180) and tx > bx and ty < by
    assert roll.initial_axis(_stroking(parts_found=_penis_only(box=box), sign_pattern=_box_pattern(-40, box))).tilt \
        == pytest.approx(-40, abs=0.1)
    # only the cells inside the box count: the same pattern read in a box elsewhere is the sideways motion there
    elsewhere = (600.0, 90.0, 840.0, 270.0)
    other = roll.initial_axis(_stroking(parts_found=_penis_only(box=elsewhere), sign_pattern=_box_pattern(25, box)))
    assert other.source == "penis" and other.tilt == pytest.approx(90) and other.reason() == "horizontal"


def test_the_penis_box_needs_a_pattern_that_covers_it_and_one_clear_line():
    box = (400.0, 90.0, 560.0, 270.0)
    parts = _penis_only(box=box)
    covered = _box_pattern(25, box)
    assert roll.initial_axis(_stroking(parts_found=parts, sign_pattern=covered)) is not None
    # the pattern is zero where the saved region did not reach: the box is not covered
    empty = covered.copy()
    empty[1:5, 3:5] = 0.0
    assert roll.initial_axis(_stroking(parts_found=parts, sign_pattern=empty)) is None
    half = covered.copy()
    half[1:3, 3:5] = 0.0
    half[1, 3] = covered[1, 3]  # one of the box's four cells is covered: below min_box_cover
    assert roll.penis_pattern_axis(half, box, SIZE) is None
    assert roll.initial_axis(_stroking(parts_found=parts)) is None  # no pattern at all
    # directions spread over the circle inside the box: not coherent
    spread = covered.copy()
    for k, (r, c) in enumerate([(r, c) for r in range(6) for c in range(8) if 400 <= (c + .5) * 120 <= 560
                                and 90 <= (r + .5) * 90 <= 270]):
        spread[r, c] = (np.cos(k * 2.4), np.sin(k * 2.4))
    assert roll.initial_axis(_stroking(parts_found=parts, sign_pattern=spread)) is None
    # a box of fewer than min_box_cells cells
    tiny = (450.0, 100.0, 520.0, 140.0)
    assert roll.penis_pattern_axis(_box_pattern(25, tiny), tiny, SIZE) is None
    # the penis must show for init_min_s seconds of the first seconds
    brief = _penis_only(present=lambda i: i < 10)
    assert roll.initial_axis(_stroking(parts_found=brief, sign_pattern=covered)) is None


def test_the_boxes_shape_alone_never_gives_the_sign():
    # a tall box and a flow pattern that says "\\": the axis follows the motion; without the motion there is none
    box = (400.0, 90.0, 560.0, 270.0)
    tall = _penis_only(box=box)
    assert roll.initial_axis(_stroking(parts_found=tall)) is None
    assert roll.initial_axis(_stroking(parts_found=tall, sign_pattern=_box_pattern(-30, box))).tilt < 0
    assert roll.initial_axis(_stroking(parts_found=tall, sign_pattern=_box_pattern(30, box))).tilt > 0


def test_a_scene_without_a_penis_has_no_axis_whatever_the_region_moves_like():
    pattern = _box_pattern(25, (0.0, 0.0, 960.0, 540.0))  # one clear line over the whole picture
    assert roll.initial_axis(_stroking(sign_pattern=pattern)) is None
    assert roll.initial_axis(_stroking(sign_pattern=pattern, parts_found=_penis_only(present=lambda i: False))) is None
    assert roll.initial_axis(_stroking()) is None


def test_the_sources_come_in_order_and_the_extra_boxes_stand_in_for_missing_ones():
    box = (400.0, 90.0, 560.0, 270.0)
    pattern = _box_pattern(25, box)
    both = dict(parts_found=_parts(20, axis=(np.sin(np.radians(-30)), -np.cos(np.radians(-30)))), sign_pattern=pattern)
    assert roll.initial_axis(_stroking(direction=(50.0, -100.0), **both)).source == "ai"
    assert roll.initial_axis(_stroking(**both)).source == "boxes"  # the vulva box's axis before the penis alone
    # no usable stroke in the penis-to-vulva vector: the penis alone
    on_top = [[((400, 90, 560, 270), "penis", 0.9), ((401, 90, 561, 270), "pussy", 0.9)] for _ in range(60)]
    plan = _stroking(parts_found=([i * 100.0 for i in range(60)], on_top, SIZE), sign_pattern=pattern)
    assert roll.initial_axis(plan).source == "penis" and roll.initial_axis(plan).tilt == pytest.approx(25, abs=0.1)
    # roll_parts are used only where the part check has no boxes
    head = _penis_only(box=box)
    assert roll.initial_axis(_stroking(roll_parts=head, sign_pattern=pattern)).source == "penis"
    assert roll.initial_axis(_stroking(roll_parts=_parts(20), sign_pattern=pattern)).source == "boxes"
    first = roll.initial_axis(_stroking(parts_found=_parts(20), roll_parts=head, sign_pattern=pattern))
    assert first.source == "boxes" and first.tilt == pytest.approx(0, abs=1.0)  # parts_found, not roll_parts


def test_rest_skipped_and_strokeless_scenes_have_no_axis():
    box = (400.0, 90.0, 560.0, 270.0)
    seen = dict(parts_found=_penis_only(box=box), sign_pattern=_box_pattern(25, box))
    assert roll.initial_axis(_stroking(**seen)) is not None
    assert roll.initial_axis(_stroking(rest=True, **seen)) is None
    assert roll.initial_axis(_stroking(skip=True, **seen)) is None
    assert roll.initial_axis(_stroking(mode="pose", **seen)) is None
    assert roll.initial_axis(ScenePlan(Scene(0, 0, 10_000), **seen)) is None  # no signal
    nothing = _stroking(**seen)
    nothing.signal.actions = []
    assert roll.initial_axis(nothing) is None


def test_a_clear_tilt_sets_the_level_and_a_small_or_horizontal_one_does_not():
    P = roll.DEFAULT_PARAMS
    axis = lambda tilt: roll.InitialAxis(tilt, "penis", 1.0)  # noqa: E731
    assert roll.tilt_level(None, 1.0) == 50
    assert roll.tilt_level(axis(25), 1.0) == 75 and roll.tilt_level(axis(-25), 1.0) == 25  # right: above 50
    assert roll.tilt_level(axis(25), 0.5) == 62.5 and roll.tilt_level(axis(25), 0.0) == 50
    assert roll.tilt_level(axis(40), 2.0) == 50 + P.max_swing and roll.tilt_level(axis(-40), 2.0) == 50 - P.max_swing  # capped
    assert roll.tilt_level(axis(P.min_tilt - 0.1), 1.0) == 50 and roll.tilt_level(axis(P.min_tilt), 1.0) == 50 + P.min_tilt
    assert roll.tilt_level(axis(P.max_tilt), 1.0) == 50 + P.max_swing and roll.tilt_level(axis(P.max_tilt + 0.1), 1.0) == 50
    assert roll.tilt_level(axis(P.max_tilt), 0.5) == 50 + 0.5 * P.max_tilt  # the last tilt that still counts
    assert roll.tilt_level(axis(90), 1.0) == 50  # a horizontal stroke gets no roll
    assert axis(5).reason() == "small" and axis(80).reason() == "horizontal" and axis(20).reason() == ""


def test_the_scene_levels_are_held_and_ramp_straight_across_the_cuts():
    t, y = roll.tilt_track([(0, 10_000, 70.0), (10_000, 20_000, 70.0), (20_000, 30_000, 30.0), (30_000, 40_000, 50.0)])
    at = lambda x: float(np.interp(x, t, y))  # noqa: E731
    assert at(0) == 70 and at(5_000) == 70 and at(10_000) == 70 and at(15_000) == 70  # same tilt either side: no dip
    assert min(y[(t > 5_000) & (t < 15_000)]) == 70
    assert at(19_400) == 70 and at(20_600) == 30 and at(20_000) == pytest.approx(50)  # a 1 s cosine centred on the cut
    assert all(30 <= v <= 70 for v in y) and at(25_000) == 30
    assert at(30_000) == pytest.approx(40) and at(35_000) == 50 and at(40_000) == 50
    assert list(t) == sorted(t) and roll.tilt_track([])[0].size == 0
    # a short scene: the ramps stay inside the scenes' halves
    t, y = roll.tilt_track([(0, 10_000, 70.0), (10_000, 10_400, 30.0), (10_400, 20_000, 70.0)])
    assert all(a <= b for a, b in zip(t, t[1:]))
    assert np.interp(10_200, t, y) == pytest.approx(30, abs=0.01) and np.interp(9_900, t, y) == pytest.approx(70 - 40 * (0.5 - 0.5 * np.cos(np.pi * 0.25)), abs=0.3)  # ramp 9.8-10.2 s


def test_derive_axes_holds_each_scenes_tilt_and_leaves_the_stroke_alone():
    plans = [_stroking(0, **_seen(25)),  # +25: level 75
             _stroking(1, **_seen(0)),  # vertical: 50
             _stroking(2, **_seen(90)),  # horizontal: 50
             _stroking(3, direction=(-60.0, -100.0))]  # AI, leaning left: 31 degrees: level 19
    script = Funscript([Action(0, 0), Action(20_000, 100), Action(39_999, 0)], metadata={"title": "clip"})
    before = list(script.actions)
    on = PipelineOptions(roll=True)
    acts = derive_axes(script, plans, on)["R1"].actions
    at = lambda x: float(np.interp(x, [a.at for a in acts], [a.pos for a in acts]))  # noqa: E731
    assert script.actions == before
    assert at(1_000) == 75 and at(5_000) == 75 and at(15_000) == 50 and at(25_000) == 50
    assert at(35_000) == pytest.approx(50 - round(np.degrees(np.arctan2(60, 100))), abs=1) and at(39_000) < 25
    assert 50 < at(10_100) < 75  # the ramp across the first cut
    assert [a.at for a in acts] == sorted({a.at for a in acts}) and all(0 <= a.pos <= 100 for a in acts)
    assert len(acts) < 40  # simplified: the holds are two points each
    # the tilt gain is a setting: 0 leaves the tilt out, the sideways shift is not touched by it
    flat = derive_axes(script, plans, PipelineOptions(roll=True, roll_tilt_gain=0.0))["R1"].actions
    assert flat == [Action(0, 50), Action(39_999, 50)]
    half = derive_axes(script, plans, PipelineOptions(roll=True, roll_tilt_gain=0.5))["R1"].actions
    assert max(a.pos for a in half) == round(50 + 0.5 * 25)


def test_the_sideways_shift_is_added_to_the_scenes_tilt():
    lean = (np.sin(np.radians(20)), -np.cos(np.radians(20)))
    tilted = _stroking(0, 0.0, 40_000.0, **_seen(20))  # level 70 throughout
    plain = derive_axes(_script(), [tilted], PipelineOptions(roll=True))["R1"].actions
    assert {a.pos for a in plain} == {70}
    both = _stroking(1, 0.0, 40_000.0, parts_found=_parts(40, _sideways, axis=(0.0, 1.0)))
    # the boxes' axis would win as the source (vertical: no tilt), so use the shaft to keep the tilt and the boxes for the shift
    both.direction = (lean[0] * 100, lean[1] * 100)
    acts = derive_axes(_script(), [both], PipelineOptions(roll=True))["R1"].actions
    assert acts[0].pos == 70 and max(a.pos for a in acts) > 75  # 70 plus the shift to the right
    assert all(a.pos <= 100 for a in acts)


def test_roll_actions_without_a_track_are_the_same_as_before():
    parts = [None, _parts(20, _sideways, start_ms=10_000.0)]
    flat = np.array([0.0, 40_000.0]), np.array([50.0, 50.0])
    assert roll.roll_actions(parts, 20.0, 0, 40_000) == roll.roll_actions(parts, 20.0, 0, 40_000, track=flat)


def test_the_tilt_option_is_wired_to_the_settings_and_the_ui():
    assert defaults()["roll_tilt_gain"] == 1.0 and BY_NAME["roll_tilt_gain"].stage == "render"
    opts = build(resolve({"roll": True, "roll_tilt_gain": 0.5}))
    assert opts.roll_tilt_gain == 0.5 and values_of(opts)["roll_tilt_gain"] == 0.5
    assert build(resolve({"roll_tilt_gain": 0})).roll_tilt_gain == 0
    with pytest.raises(OptionError):
        build(resolve({"roll_tilt_gain": 6}))
    assert "roll_tilt_gain" in {o.name for o in UI_OPTIONS}
    assert enabled(PipelineOptions(roll=True, roll_tilt_gain=0.5)) == [("R1", 20.0)]  # the shift's gain stays its own


def test_the_scene_table_and_the_debug_file_tell_the_tilt_and_its_source():
    import json

    from funscript_gen.pipeline import PipelineResult
    from funscript_gen.report import SCENE_COLUMNS, debug_data, scene_headers, scene_rows, tilt_text

    plans = [_stroking(0, **_seen(25)),
             _stroking(1, direction=(-5.0, -100.0)),  # 3 degrees: too small
             _stroking(2, **_seen(90)),  # horizontal
             _stroking(3),
             ScenePlan(Scene(4, 40_000, 50_000), rest=True)]
    result = PipelineResult(_script(), plans)
    col = SCENE_COLUMNS.index("tilt")
    assert [r[col] for r in scene_rows(result)] == ["+25°（陰莖動作）", "-3°（AI，太小，不滾轉）", "+90°（陰莖動作，水平動作，不滾轉）", "-", "-"]
    assert len(scene_headers()) == len(SCENE_COLUMNS) and scene_headers()[col] == "傾斜"
    assert tilt_text(plans[0]) == "+25°（陰莖動作）"
    from funscript_gen import i18n

    i18n.set_language("en")
    try:
        assert tilt_text(plans[1]) == "-3° (AI, too small, no roll)" and scene_headers()[col] == "Tilt"
    finally:
        i18n.set_language("zh-TW")
    scenes = debug_data(result)["scenes"]
    assert scenes[0]["initial_axis"]["source"] == "penis" and scenes[0]["initial_axis"]["unused"] == ""
    assert len(scenes[0]["initial_axis"]["line"]) == 4 and scenes[1]["initial_axis"]["line"] is None
    assert scenes[1]["initial_axis"]["unused"] == "small" and scenes[2]["initial_axis"]["unused"] == "horizontal"
    assert scenes[3]["initial_axis"] is None and scenes[4]["initial_axis"] is None
    json.dumps(scenes)


def test_the_cli_lists_the_tilted_scenes(tmp_path, capsys):
    from funscript_gen import cli
    from funscript_gen.pipeline import PipelineResult

    box = (400.0, 90.0, 560.0, 270.0)
    plans = [_stroking(0, parts_found=_penis_only(box=box), sign_pattern=_box_pattern(25, box)),
             _stroking(1, direction=(-5.0, -100.0))]
    cli._report(PipelineResult(_script(), plans), PipelineOptions(roll=True), tmp_path / "v.funscript", False)
    out = " ".join(capsys.readouterr().out.split())
    assert "initial penis axis found in 2 of 2 scenes, tilted (roll) in 1: 0 +25 deg (penis)" in out


# ---------------------------------------------------------------- the extra boxes for the initial axis

def _head_detect(calls: list):
    """detect_span stand-in per scene (index = start // 10000): scene 0 has a penis at every fps, scene 1 only at the
    head's rate (not in the 1 fps scan), scene 2 never."""
    from funscript_gen.tracking import parts

    def detect_span(detector, video, start_ms, end_ms, fps, conf=parts.CONF, stop=None):
        calls.append((start_ms, end_ms, fps))
        scene = int(start_ms // 10000)
        times = list(np.arange(start_ms, end_ms, 1000 / fps))
        seen = scene == 0 or (scene == 1 and fps > 1.0)
        box = ((400.0, 90.0, 560.0, 270.0), "penis", 0.9)
        return times, [[box] if seen else [] for _ in times], SIZE
    return detect_span


def _scenes_to_detect() -> list[ScenePlan]:
    t = np.arange(240) * 1000 / 30
    plans = []
    for k in range(5):
        plan = ScenePlan(Scene(k, k * 10_000.0, k * 10_000.0 + 8_000.0), source=(t + k * 10_000.0, np.sin(t)))
        plan.flow_position = plan.source
        plans.append(plan)
    plans[3].direction, plans[3].flow_position = (50.0, -100.0), None  # the AI's shaft: no boxes needed
    plans[4].rest = True
    return plans


def test_the_head_of_a_scene_without_boxes_is_detected_for_roll_apart_from_the_direction_checks(monkeypatch):
    from funscript_gen import pipeline
    from funscript_gen.tracking import parts

    calls: list = []
    monkeypatch.setattr(parts, "detect_span", _head_detect(calls))
    opts = PipelineOptions()
    plain = _scenes_to_detect()
    pipeline.collect_parts(plain, None, opts, detector=object())
    assert [p.parts_found is not None for p in plain] == [True, False, False, False, False]
    assert [p.scene.index for p in pipeline.roll_todo(plain)] == [1, 2]  # no boxes, no usable shaft, not at rest
    calls.clear()
    plans = _scenes_to_detect()
    scan = pipeline.PartScan([p.scene for p in plans], None, opts, detector=object())
    try:
        pipeline.collect_parts(plans, None, opts, scan=scan)
        before = len(calls)
        pipeline.collect_roll_parts(plans, scan)
    finally:
        scan.close()
    # the part check's boxes are exactly what they were without the roll detection
    assert [p.parts_found for p in plans] == [p.parts_found for p in plain]
    assert [p.roll_parts is not None for p in plans] == [False, True, True, False, False]
    assert plans[0].roll_parts is None  # it has the part check's boxes already
    start, end = plans[1].roll_parts[0][0], plans[1].roll_parts[0][-1]
    assert start == 10_000.0 and end < 16_000.0 and len(plans[1].roll_parts[0]) == 60  # the first 6 s at part_fps
    # scene 1 shows the penis at once; scene 2 never does, so it alone is scanned at 1 fps for a later sighting
    assert [c[:2] for c in calls[before:] if c[2] != 10.0] == [(26_000.0, 28_000.0)]
    assert plans[1].roll_parts[1][0][0][1] == "penis" and not any(plans[2].roll_parts[1])
    assert roll.penis_box(plans[1].roll_parts) is not None and roll.penis_box(plans[2].roll_parts) is None


def _blinking(spans, seconds: float = 40.0, fps: float = FPS, axis=(0.0, 1.0), with_vulva: bool = True, half_w: float = 30.0):
    """(times, boxes, size) of a scene whose penis shows only inside `spans` ((from s, to s) pairs): the penis stroking
    along `axis` (and the vulva, which stays) there, empty frames elsewhere."""
    times = [i * 1000 / fps for i in range(int(seconds * fps))]
    boxes = []
    for t_ms in times:
        t = t_ms / 1000
        if not any(a <= t < b for a, b in spans):
            boxes.append([])
            continue
        s = 40.0 * np.sin(2 * np.pi * 2.0 * t)
        cx, cy = 480.0 + axis[0] * s, 180.0 + axis[1] * s
        frame = [((cx - half_w, cy - 60, cx + half_w, cy + 60), "penis", 0.9)]
        if with_vulva:
            frame.append(((440.0, 270.0, 520.0, 330.0), "pussy", 0.8))
        boxes.append(frame)
    return times, boxes, SIZE


def test_the_first_window_is_where_the_penis_first_shows_long_enough():
    P = roll.DEFAULT_PARAMS  # 6 s windows holding at least 2 s of the penis
    assert roll.first_window(_blinking([(0, 40)])) == (0.0, 6000.0)  # in sight at the start: the first seconds
    assert roll.first_window(_blinking([(0, 3)])) == (0.0, 6000.0)
    late = roll.first_window(_blinking([(12.0, 40)]))
    assert late == (12.0 * 1000, 18.0 * 1000)  # from the first sample with a penis, init_s long
    assert roll.first_window(_blinking([(12.0, 40)]), dataclasses.replace(P, init_s=4.0)) == (12000.0, 16000.0)
    # the first window is from the start of the scene when it holds init_min_s of penis, else from the first sighting
    assert roll.first_window(_blinking([(4.5, 40)])) == (4500.0, 10_500.0)  # 1.5 s of penis in 0-6 s: not enough
    assert roll.first_window(_blinking([(3.9, 40)])) == (0.0, 6000.0)  # 2.1 s: enough
    # gaps: a short sighting (under init_min_s) does not make a window, a longer one later does
    assert roll.first_window(_blinking([(1.0, 1.8), (9.0, 12.0)])) == (9000.0, 15000.0)
    assert roll.first_window(_blinking([(1.0, 1.8), (20.0, 20.5)])) is None  # only blips
    # sightings spread over the window add up (gaps of any length inside it)
    assert roll.first_window(_blinking([(10.0, 11.0), (13.0, 14.0)])) == (10000.0, 16000.0)
    assert roll.first_window(_blinking([])) is None and roll.first_window(None) is None
    assert roll.first_window(([], [], SIZE)) is None


def test_the_axis_comes_from_the_window_where_the_penis_first_shows_and_says_when():
    slant = (np.sin(np.radians(30)), -np.cos(np.radians(30)))
    start = _stroking(parts_found=_blinking([(0, 40)], axis=slant))
    assert roll.initial_axis(start).from_ms is None and roll.initial_axis(start).tilt == pytest.approx(30, abs=1.0)
    # the penis shows from 12 s: the axis is that of the 12-18 s window, and the table, the player and the debug file say from when
    later = _stroking(parts_found=_blinking([(12.0, 40)], axis=slant), sign_pattern=_pattern([(1, 0), (-1, 0)]))
    axis = roll.initial_axis(later)
    assert axis.source == "boxes" and axis.tilt == pytest.approx(30, abs=1.0) and axis.from_ms == 12_000.0
    # the same scene seen from further into the video: the time is the video's, not the scene's
    shifted = _stroking(2, start=20_000.0, end=60_000.0)
    shifted.parts_found = (lambda t: ([x + 20_000.0 for x in t[0]], t[1], t[2]))(_blinking([(12.0, 20)], axis=slant))
    assert roll.initial_axis(shifted).from_ms == 32_000.0
    # where the window starts less than late_s after the scene's start it counts as the start
    near = _stroking(parts_found=_blinking([(0.5, 40)], axis=slant))
    assert roll.initial_axis(near).from_ms is None
    # a later window sees the strokes there, not the earlier ones: the scene's other seconds do not move it
    turning = _blinking([(0, 40)], axis=(0.0, 1.0))
    t2, b2, _ = _blinking([(0, 40)], axis=(1.0, 0.0))
    mixed = (turning[0], turning[1][:150] + b2[150:], SIZE)  # vertical for 15 s, then horizontal
    assert abs(roll.initial_axis(_stroking(parts_found=mixed)).tilt) < 5
    # the penis alone (no vulva) in the later window: the flow inside its box still gives the axis
    box = (400.0, 90.0, 560.0, 270.0)
    alone = _stroking(parts_found=_blinking([(15.0, 40)], with_vulva=False, half_w=80.0), sign_pattern=_box_pattern(-35, box))
    got = roll.initial_axis(alone)
    assert got.source == "penis" and got.tilt == pytest.approx(-35, abs=0.5) and got.from_ms == 15_000.0
    # never in sight (or only blips): no axis
    assert roll.initial_axis(_stroking(parts_found=_blinking([(1.0, 1.5), (30.0, 30.4)]), sign_pattern=_box_pattern(25, box))) is None
    # the line is on the penis of the window
    assert roll.initial_axis(later).line is not None


def test_the_roll_level_still_holds_over_the_whole_scene_also_before_the_penis_shows():
    slant = (np.sin(np.radians(25)), -np.cos(np.radians(25)))
    plan = _stroking(0, 0.0, 40_000.0, parts_found=_blinking([(20.0, 40)], axis=slant))
    acts = derive_axes(_script(), [plan], PipelineOptions(roll=True))["R1"].actions
    assert {a.pos for a in acts} == {75}  # level 75 from the very start, not 50 until 20 s


def test_the_scene_table_the_debug_file_and_the_player_data_tell_where_the_axis_comes_from():
    import json

    from funscript_gen import i18n
    from funscript_gen.pipeline import PipelineResult
    from funscript_gen.preview import scene_regions
    from funscript_gen.report import SCENE_COLUMNS, debug_data, scene_rows, tilt_text

    slant = (np.sin(np.radians(25)), -np.cos(np.radians(25)))
    later = _stroking(0, parts_found=_blinking([(12.0, 40)], axis=slant))
    at_start = _stroking(1, 10_000.0, 50_000.0, parts_found=(lambda t: ([x + 10_000.0 for x in t[0]], t[1], t[2]))(
        _blinking([(0.0, 40)], axis=slant)))
    result = PipelineResult(_script(), [later, at_start])
    col = SCENE_COLUMNS.index("tilt")
    assert [r[col] for r in scene_rows(result)] == ["+25°（部位框，12.0 s 起）", "+25°（部位框）"]
    i18n.set_language("en")
    try:
        assert tilt_text(later) == "+25° (part boxes, from 12.0 s)"
    finally:
        i18n.set_language("zh-TW")
    scenes = debug_data(result)["scenes"]
    assert scenes[0]["initial_axis"]["from_ms"] == 12_000 and scenes[1]["initial_axis"]["from_ms"] is None
    json.dumps(scenes)
    regions = scene_regions([later, at_start])
    assert regions[0]["axis"]["from"] == 12_000 and "from" not in regions[1]["axis"]


def test_the_player_draws_the_axis_line_only_from_where_the_penis_shows():
    from funscript_gen.export.funscript import Funscript
    from funscript_gen.preview import player_html

    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    assert "ax.from == null || t >= ax.from" in doc and "preview.js.tilt_from" in doc


def _sighting(calls: list, full, sparse=None):
    """detect_span stand-in for a scene whose penis shows at part_fps in the (from s, to s) pairs `full` (video time),
    and at the 1 fps scan in `sparse` (default: the same)."""
    from funscript_gen.tracking import parts

    sparse = full if sparse is None else sparse

    def detect_span(detector, video, start_ms, end_ms, fps, conf=parts.CONF, stop=None):
        calls.append((start_ms, end_ms, fps))
        spans = full if fps > 1.0 else sparse
        times = [k * 1000 / fps for k in range(int(np.ceil(start_ms * fps / 1000 - 1e-9)), int(np.ceil(end_ms * fps / 1000 - 1e-9)))]
        box = ((400.0, 90.0, 560.0, 270.0), "penis", 0.9)
        return times, [[box] if any(a * 1000 <= t < b * 1000 for a, b in spans) else [] for t in times], SIZE
    return detect_span


def _spans(calls: list, fps: float | None = None) -> list[tuple[float, float, float]]:
    """The detected spans (start, end, fps) of `calls` with the pieces a span is detected in joined again."""
    out: list[list[float]] = []
    for a, b, f in sorted((c for c in calls if fps is None or c[2] == fps), key=lambda c: (c[2], c[0])):
        if out and out[-1][2] == f and out[-1][1] == a:
            out[-1][1] = b
        else:
            out.append([a, b, f])
    return sorted((tuple(x) for x in out), key=lambda x: (x[0], x[2]))


def _scan(monkeypatch, full, sparse=None, start=0.0, end=60_000.0):
    from funscript_gen import pipeline
    from funscript_gen.tracking import parts

    calls: list = []
    monkeypatch.setattr(parts, "detect_span", _sighting(calls, full, sparse))
    plan = ScenePlan(Scene(0, start, end), source=(np.array([start, end]), np.zeros(2)))
    plan.flow_position = plan.source
    scan = pipeline.PartScan([], None, PipelineOptions(), detector=object(), defer=True)
    try:
        pipeline.collect_roll_parts([plan], scan)
    finally:
        scan.close()
    return plan, calls


def test_the_detection_looks_no_further_when_the_penis_shows_in_the_first_seconds(monkeypatch):
    plan, calls = _scan(monkeypatch, [(0.0, 60.0)])
    assert _spans(calls) == [(0.0, 6000.0, 10.0)]  # as before: the first 6 s at part_fps, no scan
    assert roll.first_window(plan.roll_parts) == (0.0, 6000.0) and len(plan.roll_parts[0]) == 60


def test_the_detection_scans_forward_and_stops_at_the_first_sighting(monkeypatch):
    plan, calls = _scan(monkeypatch, [(21.3, 60.0)])
    # the head, then one scan of the rest (to the cap) at 1 fps, then the window from the sample before the sighting
    assert _spans(calls) == [(0.0, 6000.0, 10.0), (6000.0, 30_000.0, 1.0), (21_000.0, 28_000.0, 10.0)]
    window = roll.first_window(plan.roll_parts)
    assert window is not None and 21_300.0 <= window[0] < 21_500.0 and window[1] == window[0] + 6000.0
    assert max(plan.roll_parts[0]) < 28_000.0 and roll.penis_box(plan.roll_parts) is not None  # nothing past the window
    assert len(plan.roll_parts[0]) == 60 + 70  # the head and the window (a second more than its length)


def test_a_window_found_in_the_middle_of_the_first_seconds_is_completed(monkeypatch):
    plan, calls = _scan(monkeypatch, [(3.0, 60.0)])  # 3 s of penis in the first 6 s: the window starts at once
    assert _spans(calls) == [(0.0, 6000.0, 10.0)] and len(plan.roll_parts[0]) == 60
    plan, calls = _scan(monkeypatch, [(4.5, 60.0)])  # 1.5 s of it, still showing at the end: the next seconds follow, no scan
    assert _spans(calls) == [(0.0, 12_000.0, 10.0)]
    assert roll.first_window(plan.roll_parts) == (4500.0, 10_500.0) and len(plan.roll_parts[0]) == 120


def test_the_detection_stops_at_the_cap_and_at_the_end_of_the_scene(monkeypatch):
    plan, calls = _scan(monkeypatch, [(45.0, 60.0)])  # beyond scan_s (30 s): not looked for
    assert _spans(calls) == [(0.0, 6000.0, 10.0), (6000.0, 30_000.0, 1.0)]
    assert roll.first_window(plan.roll_parts) is None and len(plan.roll_parts[0]) == 60  # only the head is kept
    plan, calls = _scan(monkeypatch, [(100.0, 101.0)], end=5_000.0)  # a scene shorter than the head: no scan at all
    assert _spans(calls) == [(0.0, 5000.0, 10.0)]
    plan, calls = _scan(monkeypatch, [(9.0, 60.0)], end=12_000.0)  # the window is cut by the scene's end
    assert _spans(calls) == [(0.0, 6000.0, 10.0), (6000.0, 12_000.0, 1.0), (8000.0, 12_000.0, 10.0)]
    assert roll.first_window(plan.roll_parts) == (9000.0, 15_000.0)


def test_a_false_sighting_is_checked_and_the_detection_goes_on_to_the_next_but_not_forever(monkeypatch):
    # the scan sees a penis at 8 s and at 15 s but the detector at part_fps only believes the one from 22 s
    scan_sees = [(8.0, 9.0), (15.0, 16.0), (22.0, 30.0)]
    plan, calls = _scan(monkeypatch, [(22.0, 60.0)], sparse=scan_sees)
    # the head, then a window (7 s: the scan's step more than the window, the sighting can be that much before) per sighting
    assert _spans(calls, 10.0) == [(0.0, 6000.0, 10.0), (7000.0, 28_000.0, 10.0)]
    assert len(plan.roll_parts[0]) == 60 + 3 * 70 and roll.first_window(plan.roll_parts) == (22_000.0, 28_000.0)
    # the number of windows is capped: with sightings that never hold up the detector looks max_windows times
    many = [(k * 3.0, k * 3.0 + 0.5) for k in range(2, 10)]
    plan, calls = _scan(monkeypatch, [], sparse=many)
    assert len(plan.roll_parts[0]) == 60 + 70 * roll.DEFAULT_PARAMS.max_windows
    assert roll.first_window(plan.roll_parts) is None


def test_an_analysis_of_a_scene_that_shows_the_penis_late_has_a_late_axis_in_the_pipeline(monkeypatch):
    from funscript_gen import pipeline

    plan, _ = _scan(monkeypatch, [(21.3, 60.0)])
    plan.mode, plan.shaft = "flow", None
    plan.signal = _stroking().signal
    plan.sign_pattern = _box_pattern(30, (400.0, 90.0, 560.0, 270.0))
    axis = roll.initial_axis(plan)
    assert axis.source == "penis" and axis.tilt == pytest.approx(30, abs=0.1) and 21_000.0 < axis.from_ms < 21_600.0


def test_collect_roll_parts_does_nothing_without_a_detector(monkeypatch):
    from funscript_gen import pipeline
    from funscript_gen.tracking import parts

    def broken(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(parts, "PartDetector", broken)
    plans = _scenes_to_detect()
    scan = pipeline.PartScan([p.scene for p in plans], None, PipelineOptions(), defer=True)
    assert scan.error == "offline"
    pipeline.collect_roll_parts(plans, scan)
    assert all(p.roll_parts is None for p in plans)


def test_an_analysis_with_roll_serves_a_run_with_or_without_it_and_one_without_serves_only_the_latter(tmp_path):
    from funscript_gen.options import analysis_key
    from funscript_gen.pipeline import VideoAnalysis

    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    st = (video.stat().st_size, video.stat().st_mtime_ns)
    key = analysis_key(resolve({}))
    from funscript_gen.pipeline import ROLL_BOXES_VERSION

    plain = VideoAnalysis(video, key, [], None, st)
    with_roll = VideoAnalysis(video, key, [], None, st, roll_boxes=ROLL_BOXES_VERSION)
    first_seconds = VideoAnalysis(video, key, [], None, st, roll_boxes=True)  # what an older analysis with roll holds
    assert plain.serves(video, key) and with_roll.serves(video, key) and first_seconds.serves(video, key)
    assert with_roll.serves(video, key, roll=True) and not plain.serves(video, key, roll=True)
    assert not first_seconds.serves(video, key, roll=True)  # it only looked at the first seconds: analyse again


def test_an_older_analysis_without_the_new_fields_still_loads(tmp_path):
    import pickle

    from funscript_gen.pipeline import ANALYSIS_FORMAT, VideoAnalysis, load_analysis, save_analysis

    plan = ScenePlan(Scene(0, 0.0, 5000.0), parts_found=([0.0, 100.0, 200.0], [[], [], []], SIZE))
    analysis = VideoAnalysis(tmp_path / "v.mp4", {"fps": 10.0}, [plan], None, stat=(1, 2))
    for obj, names in ((plan, ("shaft", "roll_parts")), (analysis, ("roll_boxes",))):
        for name in names:  # what a file saved before these fields existed holds
            obj.__dict__.pop(name, None)
    with open(tmp_path / "old.pkl", "wb") as f:
        pickle.dump({"format": ANALYSIS_FORMAT, "analysis": analysis}, f)
    loaded = load_analysis(tmp_path / "old.pkl")
    assert "shaft" not in loaded.plans[0].__dict__ and loaded.plans[0].shaft is None and loaded.plans[0].roll_parts is None
    assert loaded.roll_boxes == 0 and loaded.plans[0].parts_found[2] == SIZE
    save_analysis(loaded, tmp_path / "again.pkl")  # and it can be saved and loaded again
    assert load_analysis(tmp_path / "again.pkl").plans[0].shaft is None
    # the new fields survive a round trip
    plan.shaft, plan.roll_parts, analysis.roll_boxes = (0.1, 0.2, 0.3, 0.4), ([0.0], [[]], SIZE), 2
    save_analysis(analysis, tmp_path / "new.pkl")
    back = load_analysis(tmp_path / "new.pkl")
    assert back.plans[0].shaft == (0.1, 0.2, 0.3, 0.4) and back.plans[0].roll_parts[2] == SIZE and back.roll_boxes == 2


def test_analysing_with_roll_adds_the_head_boxes_and_changes_nothing_else(tmp_path, monkeypatch):
    from test_synthetic import synthetic_clip

    from funscript_gen import pipeline
    from funscript_gen.pipeline import analyze_video, render
    from funscript_gen.tracking import parts

    scan_confs = []

    class Detector:  # sees a penis only at the lower confidence the head's detection uses, not in the 1 fps scan
        device = "CPUExecutionProvider"

        def __call__(self, image, conf=parts.CONF, iou=0.7):
            scan_confs.append(conf)
            return [((100.0, 50.0, 140.0, 130.0), "penis", 0.2)] if conf < 0.2 else []

    monkeypatch.setattr(parts, "PartDetector", lambda **kwargs: Detector())
    synthetic_clip(tmp_path / "syn.mp4")
    base = dict(use_ai=False, flow_workers=2)
    off = analyze_video(tmp_path / "syn.mp4", PipelineOptions(**base))
    scan_confs.clear()
    on = analyze_video(tmp_path / "syn.mp4", PipelineOptions(roll=True, **base))
    assert not off.roll_boxes and on.roll_boxes == pipeline.ROLL_BOXES_VERSION
    assert all(p.roll_parts is None for p in off.plans) and all(p.roll_parts is not None for p in on.plans)
    assert [p.parts_found for p in on.plans] == [p.parts_found for p in off.plans]  # the part check's boxes: the same
    assert 0.15 in scan_confs  # the head was detected at part_conf
    assert render(on, PipelineOptions(**base)).funscript.actions == render(off, PipelineOptions(**base)).funscript.actions
    assert on.serves(tmp_path / "syn.mp4", off.key, roll=True) and not off.serves(tmp_path / "syn.mp4", off.key, roll=True)
    # without the part check the scan does not run: only the heads are detected
    scan_confs.clear()
    only = analyze_video(tmp_path / "syn.mp4", PipelineOptions(roll=True, part_sign=False, **base))
    assert only.roll_boxes == pipeline.ROLL_BOXES_VERSION and all(p.parts_found is None and p.roll_parts is not None for p in only.plans)
    assert set(scan_confs) == {0.15}  # no scan at the model's confidence
