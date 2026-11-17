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
    short = _stroking(direction=(3.0, -10.0), sign_pattern=_pattern([(0, -1), (0, 1)]))
    assert roll.initial_axis(short).source == "flow"  # too short: the next source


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


def test_the_flow_pattern_is_the_last_source_and_needs_one_clear_line():
    lean = (np.sin(np.radians(-35)), -np.cos(np.radians(-35)))
    plan = _stroking(sign_pattern=_pattern([lean, tuple(-c for c in lean)] * 3))
    axis = roll.initial_axis(plan)
    assert axis.source == "flow" and axis.tilt == pytest.approx(-35, abs=0.1) and axis.confidence > 0.99
    assert roll.initial_axis(_stroking(sign_pattern=_pattern([(1, 0), (0, 1), (-1, 0), (0, -1)]))) is None
    assert roll.initial_axis(_stroking()) is None  # no source at all


def test_rest_skipped_and_strokeless_scenes_have_no_axis():
    pattern = _pattern([(0.0, -1.0), (0.0, 1.0)])
    assert roll.initial_axis(_stroking(sign_pattern=pattern)) is not None
    assert roll.initial_axis(_stroking(sign_pattern=pattern, rest=True)) is None
    assert roll.initial_axis(_stroking(sign_pattern=pattern, skip=True)) is None
    assert roll.initial_axis(_stroking(sign_pattern=pattern, mode="pose")) is None
    assert roll.initial_axis(ScenePlan(Scene(0, 0, 10_000), sign_pattern=pattern)) is None  # no signal
    nothing = _stroking(sign_pattern=pattern)
    nothing.signal.actions = []
    assert roll.initial_axis(nothing) is None


def test_a_clear_tilt_sets_the_level_and_a_small_or_horizontal_one_does_not():
    P = roll.DEFAULT_PARAMS
    axis = lambda tilt: roll.InitialAxis(tilt, "flow", 1.0)  # noqa: E731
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
    lean = (np.sin(np.radians(25)), -np.cos(np.radians(25)))
    plans = [_stroking(0, sign_pattern=_pattern([lean, tuple(-c for c in lean)])),  # +25: level 75
             _stroking(1, sign_pattern=_pattern([(0.0, -1.0), (0.0, 1.0)])),  # vertical: 50
             _stroking(2, sign_pattern=_pattern([(1.0, 0.0), (-1.0, 0.0)])),  # horizontal: 50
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
    tilted = _stroking(0, 0.0, 40_000.0, sign_pattern=_pattern([lean, tuple(-c for c in lean)]))  # level 70 throughout
    plain = derive_axes(_script(), [tilted], PipelineOptions(roll=True))["R1"].actions
    assert {a.pos for a in plain} == {70}
    both = _stroking(1, 0.0, 40_000.0, sign_pattern=_pattern([lean, tuple(-c for c in lean)]),
                     parts_found=_parts(40, _sideways, axis=(0.0, 1.0)))
    # the boxes' axis wins as the source (vertical: no tilt), so use the shaft to keep the tilt and the boxes for the shift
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

    lean = (np.sin(np.radians(25)), -np.cos(np.radians(25)))
    plans = [_stroking(0, sign_pattern=_pattern([lean, tuple(-c for c in lean)])),
             _stroking(1, direction=(-5.0, -100.0)),  # 3 degrees: too small
             _stroking(2, sign_pattern=_pattern([(1.0, 0.0), (-1.0, 0.0)])),  # horizontal
             _stroking(3),
             ScenePlan(Scene(4, 40_000, 50_000), rest=True)]
    result = PipelineResult(_script(), plans)
    col = SCENE_COLUMNS.index("tilt")
    assert [r[col] for r in scene_rows(result)] == ["+25°（光流）", "-3°（AI，太小，不滾轉）", "+90°（光流，水平動作，不滾轉）", "-", "-"]
    assert len(scene_headers()) == len(SCENE_COLUMNS) and scene_headers()[col] == "傾斜"
    assert tilt_text(plans[0]) == "+25°（光流）"
    from funscript_gen import i18n

    i18n.set_language("en")
    try:
        assert tilt_text(plans[1]) == "-3° (AI, too small, no roll)" and scene_headers()[col] == "Tilt"
    finally:
        i18n.set_language("zh-TW")
    scenes = debug_data(result)["scenes"]
    assert scenes[0]["initial_axis"]["source"] == "flow" and scenes[0]["initial_axis"]["unused"] == ""
    assert scenes[1]["initial_axis"]["unused"] == "small" and scenes[2]["initial_axis"]["unused"] == "horizontal"
    assert scenes[3]["initial_axis"] is None and scenes[4]["initial_axis"] is None
    json.dumps(scenes)


def test_the_cli_lists_the_tilted_scenes(tmp_path, capsys):
    from funscript_gen import cli
    from funscript_gen.pipeline import PipelineResult

    lean = (np.sin(np.radians(25)), -np.cos(np.radians(25)))
    plans = [_stroking(0, sign_pattern=_pattern([lean, tuple(-c for c in lean)])), _stroking(1, direction=(-5.0, -100.0))]
    cli._report(PipelineResult(_script(), plans), PipelineOptions(roll=True), tmp_path / "v.funscript", False)
    out = " ".join(capsys.readouterr().out.split())
    assert "initial penis axis found in 2 of 2 scenes, tilted (roll) in 1: 0 +25 deg (flow)" in out
