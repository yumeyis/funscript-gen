"""The roll axis (R1): how far the penis's axis has rotated in the picture from the scene's initial axis."""

import dataclasses
import re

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


def _turning(seconds: float, tilt=lambda t: 0.0, hz: float = 2.0, stroke_px: float = 40.0, present=lambda i: True,
             start_ms: float = 0.0, fps: float = FPS, vulva_at=(480.0, 300.0)):
    """(times, boxes, size) of a penis stroking along an axis that is `tilt(seconds since the start)` degrees from the
    picture's vertical (positive: its top leans to the right), through the vulva box that stays."""
    times = [start_ms + i * 1000 / fps for i in range(int(seconds * fps))]
    boxes = []
    for i, t_ms in enumerate(times):
        t = (t_ms - start_ms) / 1000
        if not present(i):
            boxes.append([])
            continue
        a = np.radians(tilt(t))
        up = np.array([np.sin(a), -np.cos(a)])
        cx, cy = np.asarray(vulva_at) + up * (120.0 + stroke_px * np.sin(2 * np.pi * hz * t))
        boxes.append([((cx - 30, cy - 60, cx + 30, cy + 60), "penis", 0.9),
                      ((vulva_at[0] - 40, vulva_at[1] - 30, vulva_at[0] + 40, vulva_at[1] + 30), "pussy", 0.8)])
    return times, boxes, SIZE


def _turn_at(second: float, degrees: float, seconds: float = 3.0):
    """A tilt that is 0 until `second` and then turns by `degrees` over `seconds`, and stays."""
    return lambda t: degrees * min(max((t - second) / seconds, 0.0), 1.0)


# ---------------------------------------------------------------- the rotation from the initial axis

def _rot(parts, **kw):
    return roll.rotation(parts, dataclasses.replace(roll.DEFAULT_PARAMS, **kw) if kw else roll.DEFAULT_PARAMS)


def _at(rot: roll.Rotation, seconds: float) -> float:
    """The rotation (degrees) of the window nearest to `seconds`."""
    return float(rot.delta[np.argmin(np.abs(rot.t_ms - seconds * 1000))])


def test_the_rotation_is_the_penis_axis_turned_from_its_first_seconds_positive_when_the_top_turns_right():
    rot = _rot(_turning(40, _turn_at(15, 30, 3)))
    assert rot.ref == pytest.approx(0, abs=1.0)  # a vertical stroke at the start
    assert _at(rot, 5) == pytest.approx(0, abs=1.0) and _at(rot, 25) == pytest.approx(30, abs=1.5)  # turned right: +30
    left = _rot(_turning(40, _turn_at(15, -20, 3)))
    assert _at(left, 25) == pytest.approx(-20, abs=1.5)  # the top turned left: negative
    # the reference is the scene's own start, not the picture's vertical: a scene that starts tilted is 0 there
    tilted = _rot(_turning(40, lambda t: 25.0 + _turn_at(15, 10, 3)(t)))
    assert tilted.ref == pytest.approx(25, abs=1.0) and _at(tilted, 5) == pytest.approx(0, abs=1.0)
    assert _at(tilted, 25) == pytest.approx(10, abs=1.5)
    lo, hi = rot.span()
    assert lo == pytest.approx(0, abs=1.5) and hi == pytest.approx(30, abs=1.5) and rot.measured_s > 30


def test_an_axis_is_a_line_so_the_rotation_crosses_plus_and_minus_ninety_degrees_without_a_jump():
    rot = _rot(_turning(40, lambda t: 85.0 + _turn_at(15, 10, 3)(t)))  # 85 degrees, then 95: the line at -85
    assert rot.ref == pytest.approx(85, abs=1.0)
    assert _at(rot, 5) == pytest.approx(0, abs=1.5) and _at(rot, 25) == pytest.approx(10, abs=1.5)  # +10, not -170
    down = _rot(_turning(40, lambda t: -85.0 + _turn_at(15, -10, 3)(t)))  # the other way round
    assert _at(down, 25) == pytest.approx(-10, abs=1.5)
    assert roll.line_mean(np.array([89.0, -89.0])) == pytest.approx(90.0) and roll.line_mean(np.array([10.0, 30.0])) == pytest.approx(20.0)
    assert list(roll.wrap_line([0, 90, -90, 100, -100, 179])) == [0, -90, -90, -80, 80, -1]


def test_a_window_counts_only_with_a_clear_stroke_both_boxes_and_no_jump_of_the_boxes():
    assert roll.angle_windows(None) is None and roll.angle_windows(([], [], SIZE)) is None
    assert _rot(_turning(40, stroke_px=0.0)) is None  # no stroke: no direction
    times, boxes, size = _turning(40)
    penis_only = [[b for b in f if b[1] == "penis"] for f in boxes]
    assert roll.rotation((times, penis_only, size)) is None  # nothing cancels the camera's motion
    assert _rot(_turning(40, present=lambda i: i % 2 == 0)) is None  # both boxes in half the samples: below min_cover
    rng = np.random.default_rng(1)
    noisy = [[((b[0][0][0] + dx, b[0][0][1] + dy, b[0][0][2] + dx, b[0][0][3] + dy), "penis", 0.9), b[1]]
             for b, (dx, dy) in zip(_turning(40, stroke_px=0.0)[1], rng.normal(0, 8, (400, 2)))]
    assert roll.rotation((times, noisy, size)) is None  # jitter has no axis
    swapped = [[(((b[0][0][0] + (400 if (i // 50) % 2 else 0)), b[0][0][1], b[0][0][2] + (400 if (i // 50) % 2 else 0),
                  b[0][0][3]), "penis", 0.9), b[1]] for i, b in enumerate(boxes)]
    windows = roll.angle_windows((times, swapped, size))
    assert windows is not None and all(int((w - 1500) // 5000) == int((w + 1400) // 5000) for w in windows["t"])  # never across a jump
    stroking_half = _rot(_turning(40, present=lambda i: i < 200))  # the penis leaves after 20 s: windows only before
    assert stroking_half.t_ms.max() < 21_000


def test_the_reference_needs_init_min_s_of_usable_windows_and_waits_for_the_penis_to_show():
    late = _rot(_turning(40, lambda t: 20.0, present=lambda i: i >= 150))  # in sight from 15 s
    assert late.ref == pytest.approx(20, abs=1.0) and late.ref_from_ms == pytest.approx(15_000, abs=600)
    assert _at(late, 25) == pytest.approx(0, abs=1.0)
    blip = list(_turning(40, lambda t: 20.0))
    blip[1] = [f if 20 <= i < 30 or 200 <= i else [] for i, f in enumerate(blip[1])]  # 1 s blip, then the penis from 20 s
    got = roll.rotation(tuple(blip))
    assert got.ref_from_ms >= 19_000  # the blip is under init_min_s: the reference is the later sighting


def test_the_dead_band_hold_and_ease_make_the_level():
    P = roll.DEFAULT_PARAMS
    level = lambda rot, g=1.0, db=5.0: roll.scene_level(rot, 0.0, 40_000.0, g, deadband=db)  # noqa: E731
    at = lambda line, s: float(np.interp(s * 1000, *line))  # noqa: E731
    rot = _rot(_turning(40, _turn_at(15, 30, 3)))
    line = level(rot)
    assert at(line, 0) == 50 and at(line, 5) == pytest.approx(50, abs=1.0)  # a scene starts at 50
    assert at(line, 30) == pytest.approx(50 + 30 - 5.0, abs=1.5)  # the degrees beyond the dead band, 1 point each
    assert at(level(rot, 0.5), 30) == pytest.approx(50 + 0.5 * (30 - 5.0), abs=1.0)
    assert at(level(rot, 0.0), 30) == 50
    assert max(level(rot, 5.0)[1]) == 50 + P.max_swing and min(level(_rot(_turning(40, _turn_at(15, -30, 3))), 5.0)[1]) == 50 - P.max_swing
    # below the dead band: 50
    small = _rot(_turning(40, _turn_at(15, 4, 3)))
    assert _at(small, 25) == pytest.approx(4, abs=1.0) and set(np.round(level(small)[1], 6)) == {50.0}
    # no dead band (the default): the level is 50 + gain x the rotation, with no jump and still clamped
    assert at(level(small, db=0.0), 30) == pytest.approx(54, abs=1.0) and at(level(small, db=0.0), 5) == pytest.approx(50, abs=1.0)
    assert at(level(rot, db=0.0), 30) == pytest.approx(80, abs=1.5) and at(level(rot, 0.5, 0.0), 30) == pytest.approx(65, abs=1.0)
    assert roll.scene_level(rot, 0.0, 40_000.0, 1.0)[1].tolist() == level(rot, db=0.0)[1].tolist()  # 0 is the default
    assert max(level(_rot(_turning(40, _turn_at(15, 60, 3))), db=0.0)[1]) == 50 + P.max_swing
    ramp = np.diff(level(rot, db=0.0)[1])
    assert np.abs(ramp).max() < 8  # no jump of the level at any angle (a 500 ms step of a 3 s turn)
    soft = roll.soft_deadband(np.array([-9.0, -5.0, 3.0, 5.0, 12.0]), 5.0)
    assert list(soft) == [-4.0, 0.0, 0.0, 0.0, 7.0]
    # no rotation: 50 throughout
    t, y = level(None)
    assert t[0] == 0 and t[-1] == 40_000 and set(y) == {50.0}


def test_where_no_angle_is_measured_the_last_value_holds_then_eases_to_fifty():
    P = roll.DEFAULT_PARAMS
    DB = 5.0
    # turned 30 degrees from 10 s; the penis is out of sight from 20 s to 45 s, then comes back turned the same
    parts = _turning(60, _turn_at(12, 30, 3), present=lambda i: not 200 <= i < 450)
    rot = _rot(parts)
    line = roll.scene_level(rot, 0.0, 60_000.0, 1.0, deadband=DB)
    at = lambda s: float(np.interp(s * 1000, *line))  # noqa: E731
    last = float(rot.t_ms[rot.t_ms < 21_000].max())
    held = at(last / 1000 + P.hold_s - 0.5)
    assert held == pytest.approx(50 + 30 - DB, abs=1.5)  # held for hold_s
    mid = at(last / 1000 + P.hold_s + P.ease_s / 2)
    assert 50 < mid < held and mid == pytest.approx(50 + (held - 50) / 2, abs=1.5)  # easing back
    assert at(last / 1000 + P.hold_s + P.ease_s + 0.5) == pytest.approx(50, abs=0.01) and at(33) == pytest.approx(50, abs=0.01)
    assert at(58) == pytest.approx(50 + 30 - DB, abs=1.5)  # and eases in again when the angle is back
    # a short gap is bridged straight, with no dip
    short = _rot(_turning(60, _turn_at(12, 30, 3), present=lambda i: not 300 <= i < 320))  # 2 s (5 s between the windows): under 2 * hold_s
    line = roll.scene_level(short, 0.0, 60_000.0, 1.0, deadband=DB)
    assert min(y for t, y in zip(*line) if 20_000 < t < 40_000) > 50 + 30 - DB - 1.5
    # the angle comes late: 50 until the penis shows (the first windows are the reference)
    late = roll.scene_level(_rot(_turning(60, _turn_at(25, 30, 3), present=lambda i: i >= 150)), 0.0, 60_000.0, 1.0)
    assert float(np.interp(5_000, *late)) == pytest.approx(50, abs=0.01) and float(np.interp(50_000, *late)) > 70


def test_the_scenes_levels_ramp_straight_across_the_cuts_and_each_scene_starts_at_fifty():
    rotated = _rot(_turning(30, _turn_at(10, 30, 3)))
    scenes = [(0.0, 30_000.0, roll.scene_level(rotated, 0.0, 30_000.0, 1.0)),
              (30_000.0, 40_000.0, roll.scene_level(None, 30_000.0, 40_000.0, 1.0)),
              (40_000.0, 60_000.0, roll.scene_level(_rot(_turning(20, _turn_at(10, -20, 3), start_ms=40_000.0)), 40_000.0, 60_000.0, 1.0))]
    t, y = roll.join_levels(scenes)
    at = lambda s: float(np.interp(s * 1000, t, y))  # noqa: E731
    assert list(t) == sorted(t) and at(0) == 50 and at(20) == pytest.approx(50 + 30, abs=1.5)
    end_of_first = at(29.4)
    assert end_of_first == pytest.approx(80, abs=1.5) and at(30.6) == pytest.approx(50, abs=0.01)  # a 1 s cosine on the cut
    assert at(30) == pytest.approx((end_of_first + 50) / 2, abs=1.5) and at(35) == 50
    assert at(40.6) == pytest.approx(50, abs=1.0) and at(55) == pytest.approx(50 - 20, abs=1.5) and at(60) == pytest.approx(30, abs=1.5)
    # a short scene: the ramps stay inside the scenes' halves
    short = [(0.0, 10_000.0, (np.array([0.0, 10_000.0]), np.array([70.0, 70.0]))),
             (10_000.0, 10_400.0, (np.array([10_000.0, 10_400.0]), np.array([30.0, 30.0]))),
             (10_400.0, 20_000.0, (np.array([10_400.0, 20_000.0]), np.array([70.0, 70.0])))]
    t, y = roll.join_levels(short)
    assert all(a <= b for a, b in zip(t, t[1:])) and np.interp(10_200, t, y) == pytest.approx(30, abs=0.01)
    assert roll.join_levels([])[0].size == 0


def _eligible(i: int = 0, start: float = 0.0, end: float = 40_000.0, parts=None, **kw) -> ScenePlan:
    return _stroking(i, start, end, parts_found=parts, **kw)


def _script() -> Funscript:
    return Funscript([Action(0, 0), Action(20_000, 100), Action(40_000, 0)], metadata={"title": "clip"})


def test_derive_axes_makes_roll_only_when_it_is_on_follows_the_rotation_and_leaves_the_stroke_alone():
    plan = _eligible(parts=_turning(40, _turn_at(15, 30, 3)))
    script = _script()
    assert derive_axes(script, [plan], PipelineOptions()) == {}
    axes = derive_axes(script, [plan], PipelineOptions(roll=True))
    assert list(axes) == ["R1"] and axes["R1"].metadata == script.metadata
    acts = axes["R1"].actions
    at = lambda x: float(np.interp(x, [a.at for a in acts], [a.pos for a in acts]))  # noqa: E731
    assert acts[0] == Action(0, 50) and acts[-1].at == 40_000 and at(5_000) == 50  # the scene starts at 50
    assert at(30_000) == pytest.approx(50 + 30, abs=1.5)  # no dead band by default
    assert [a.at for a in acts] == sorted({a.at for a in acts}) and all(0 <= a.pos <= 100 for a in acts)
    assert len(acts) < 50  # simplified: the holds are two points
    assert script.actions == _script().actions  # the stroke is not touched
    half = derive_axes(script, [plan], PipelineOptions(roll=True, roll_gain=0.4))["R1"].actions
    assert max(a.pos for a in half) == round(50 + 0.4 * 30)
    banded = derive_axes(script, [plan], PipelineOptions(roll=True, roll_deadband=5.0))["R1"].actions
    assert max(a.pos for a in banded) == 50 + 30 - 5  # the dead band setting reaches the level: the excess only
    assert derive_axes(script, [plan], PipelineOptions(roll=True, roll_gain=0.01))["R1"].actions == [Action(0, 50), Action(40_000, 50)]
    # the picture's vertical is not a reference: a scene that stays tilted is 50
    tilted = derive_axes(script, [_eligible(parts=_turning(40, lambda t: 25.0))], PipelineOptions(roll=True))["R1"].actions
    assert tilted == [Action(0, 50), Action(40_000, 50)]
    # a rest scene, a scene without boxes, a scene without a stroke and a scene without a usable angle are 50
    rest = _eligible(rest=True, parts=_turning(40, _turn_at(15, 30, 3)))
    nothing = [rest, _eligible(1, 40_000.0, 50_000.0), ScenePlan(Scene(2, 50_000, 60_000), parts_found=_turning(10, _turn_at(1, 30)))]
    flat = derive_axes(Funscript([Action(0, 0), Action(59_999, 100)]), nothing, PipelineOptions(roll=True))["R1"].actions
    assert flat == [Action(0, 50), Action(59_999, 50)]
    assert derive_axes(Funscript([]), [], PipelineOptions(roll=True))["R1"].actions == [Action(0, 50)]


def test_two_scenes_each_start_at_fifty_and_the_level_runs_straight_across_the_cut():
    a = _eligible(0, 0.0, 40_000.0, _turning(40, _turn_at(10, 30, 3)))
    b = _eligible(1, 40_000.0, 80_000.0, _turning(40, _turn_at(10, 30, 3), start_ms=40_000.0))
    acts = derive_axes(Funscript([Action(0, 0), Action(79_999, 100)]), [a, b], PipelineOptions(roll=True))["R1"].actions
    at = lambda x: float(np.interp(x, [p.at for p in acts], [p.pos for p in acts]))  # noqa: E731
    assert at(38_000) == pytest.approx(80, abs=1.5) and at(42_000) == pytest.approx(50, abs=1.5)  # B starts at 50
    assert 50 < at(40_000) < 80  # the ramp on the cut
    assert at(79_000) == pytest.approx(80, abs=1.5)


def test_roll_comes_between_twist_and_pitch_and_is_one_option_pair():
    assert [axis for axis, _ in enabled(PipelineOptions(pitch=True, roll=True, twist=True, surge=True))] == [
        "L1", "R0", "R1", "R2"]
    assert enabled(PipelineOptions(roll=True, roll_gain=0.5)) == [("R1", 0.5)]
    assert list(derive_axes(_script(), [_eligible()], PipelineOptions(pitch=True, roll=True))) == ["R1", "R2"]
    assert not defaults()["roll"] and defaults()["roll_gain"] == 1.0 and BY_NAME["roll"].stage == "render"
    assert defaults()["roll_deadband"] == 0.0 and PipelineOptions().roll_deadband == 0.0 and BY_NAME["roll_deadband"].stage == "render"
    assert not hasattr(roll.RollParams(), "deadband")  # one source of truth: the setting
    assert "roll_tilt_gain" not in BY_NAME
    opts = build(resolve({"roll": True, "roll_gain": 0.5}))
    assert opts.roll and opts.roll_gain == 0.5 and values_of(opts)["roll_gain"] == 0.5
    assert {"roll", "roll_gain", "roll_deadband"} <= {o.name for o in UI_OPTIONS}
    assert build(resolve({"roll_gain": 0})).roll_gain == 0
    on = build(resolve({"roll": True, "roll_deadband": 5}))
    assert on.roll_deadband == 5.0 and values_of(on)["roll_deadband"] == 5.0  # also in the output's metadata
    assert build(resolve({"roll_deadband": 0})).roll_deadband == 0 and build(resolve({"roll_deadband": 30})).roll_deadband == 30
    for bad in ({"roll_deadband": 31}, {"roll_deadband": -1}):
        with pytest.raises(OptionError):
            build(resolve(bad))
    for bad in ({"roll_gain": 6}, {"roll_gain": -1}):
        with pytest.raises(OptionError):
            build(resolve(bad))


def test_the_axis_is_read_back_as_roll(tmp_path):
    from funscript_gen import multiaxis
    from funscript_gen.axes import axis_path, save_script

    script = _script()
    axes = derive_axes(script, [_eligible(parts=_turning(40, _turn_at(15, 30, 3)))], PipelineOptions(roll=True))
    out = tmp_path / "video.funscript"
    paths = save_script(script, axes, out)
    assert paths[1] == axis_path(out, "R1") == tmp_path / "video.roll.funscript"
    plan = multiaxis.classify(paths)
    assert plan.kind == "merge" and not plan.problems and list(plan.sets[0].axes) == ["R1"]


# ---------------------------------------------------------------- the initial axis: its sources and the reference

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
    axis = roll.source_axis(plan)
    assert axis.source == "ai" and axis.tilt == pytest.approx(26.57, abs=0.01) and axis.confidence == 1.0
    base_to_tip_reversed = roll.source_axis(_stroking(direction=(-50.0, 100.0)))
    assert base_to_tip_reversed.tilt == pytest.approx(axis.tilt)  # a line: base and tip do not matter
    short = _stroking(direction=(3.0, -10.0), parts_found=_parts(20))
    assert roll.source_axis(short).source == "boxes"  # too short: the next source
    assert roll.source_axis(_stroking(direction=(3.0, -10.0))) is None  # ... and without one, no axis


def test_the_ai_shaft_line_runs_through_the_shaft_points_top_first():
    plan = _stroking(direction=(60.0, -120.0), shaft=(0.4, 0.7, 0.5, 0.4))  # base low and left, tip high and right
    assert roll.source_axis(plan).line == (0.5, 0.4, 0.4, 0.7)
    reversed_ = _stroking(direction=(-60.0, 120.0), shaft=(0.5, 0.4, 0.4, 0.7))  # base at the top: the same line
    assert roll.source_axis(reversed_).line == (0.5, 0.4, 0.4, 0.7)
    assert roll.source_axis(_stroking(direction=(60.0, -120.0))).line is None  # an older analysis has no points


def test_the_part_boxes_give_the_stroke_axis_of_the_first_seconds():
    slant = (np.sin(np.radians(30)), -np.cos(np.radians(30)))  # a stroke leaning right at the top
    plan = _stroking(parts_found=_parts(20, axis=slant), sign_pattern=_pattern([(1, 0), (-1, 0)]))
    axis = roll.source_axis(plan)
    assert axis.source == "boxes" and axis.tilt == pytest.approx(30, abs=1.0) and axis.confidence > 0.9
    left = roll.source_axis(_stroking(parts_found=_parts(20, axis=(-slant[0], slant[1]))))
    assert left.tilt == pytest.approx(-30, abs=1.0)  # leaning left
    # only the first init_s seconds count: a stroke that turns later does not move the initial axis
    times, boxes, size = _parts(20, axis=(0.0, 1.0))
    times2, boxes2, _ = _parts(20, axis=(1.0, 0.0), start_ms=6_000.0)
    mixed = (times[:60] + times2[:140], boxes[:60] + boxes2[:140], size)
    assert abs(roll.source_axis(_stroking(parts_found=mixed)).tilt) < 5


def test_without_a_stroke_the_boxes_fall_back_to_the_direction_of_the_mean_vector():
    # the penis box sits up and to the right of the vulva, still: the line through them leans right at the top
    times = [i * 100.0 for i in range(60)]
    box = lambda cx, cy, w, h, name: ((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), name, 0.9)
    boxes = [[box(520.0, 200.0, 40, 40, "penis"), box(480.0, 300.0, 40, 40, "pussy")] for _ in times]
    axis = roll.source_axis(_stroking(parts_found=(times, boxes, SIZE)))
    assert axis.source == "boxes" and axis.tilt == pytest.approx(np.degrees(np.arctan2(40, 100)), abs=0.5)
    assert axis.confidence == pytest.approx(1.0)
    # boxes on top of each other: no direction
    on_top = [[box(480.0, 300.0, 40, 40, "penis"), box(481.0, 300.0, 40, 40, "pussy")] for _ in times]
    assert roll.source_axis(_stroking(parts_found=(times, on_top, SIZE))) is None
    # too little time with both boxes
    sparse = [b if i < 10 else [] for i, b in enumerate(boxes)]
    assert roll.source_axis(_stroking(parts_found=(times, sparse, SIZE))) is None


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
    axis = roll.source_axis(plan)
    assert axis.source == "penis" and axis.tilt == pytest.approx(25, abs=0.1) and axis.confidence > 0.99
    # the line goes through the box's centre, 0.8 of its longer side long, its top leaning right
    tx, ty, bx, by = axis.line
    assert (tx + bx) / 2 == pytest.approx(480 / 960) and (ty + by) / 2 == pytest.approx(180 / 540)
    assert np.hypot((tx - bx) * 960, (ty - by) * 540) == pytest.approx(0.8 * 180) and tx > bx and ty < by
    assert roll.source_axis(_stroking(parts_found=_penis_only(box=box), sign_pattern=_box_pattern(-40, box))).tilt \
        == pytest.approx(-40, abs=0.1)
    # only the cells inside the box count: the same pattern read in a box elsewhere is the sideways motion there
    elsewhere = (600.0, 90.0, 840.0, 270.0)
    other = roll.source_axis(_stroking(parts_found=_penis_only(box=elsewhere), sign_pattern=_box_pattern(25, box)))
    assert other.source == "penis" and other.tilt == pytest.approx(90)


def test_the_penis_box_needs_a_pattern_that_covers_it_and_one_clear_line():
    box = (400.0, 90.0, 560.0, 270.0)
    parts = _penis_only(box=box)
    covered = _box_pattern(25, box)
    assert roll.source_axis(_stroking(parts_found=parts, sign_pattern=covered)) is not None
    # the pattern is zero where the saved region did not reach: the box is not covered
    empty = covered.copy()
    empty[1:5, 3:5] = 0.0
    assert roll.source_axis(_stroking(parts_found=parts, sign_pattern=empty)) is None
    half = covered.copy()
    half[1:3, 3:5] = 0.0
    half[1, 3] = covered[1, 3]  # one of the box's four cells is covered: below min_box_cover
    assert roll.penis_pattern_axis(half, box, SIZE) is None
    assert roll.source_axis(_stroking(parts_found=parts)) is None  # no pattern at all
    # directions spread over the circle inside the box: not coherent
    spread = covered.copy()
    for k, (r, c) in enumerate([(r, c) for r in range(6) for c in range(8) if 400 <= (c + .5) * 120 <= 560
                                and 90 <= (r + .5) * 90 <= 270]):
        spread[r, c] = (np.cos(k * 2.4), np.sin(k * 2.4))
    assert roll.source_axis(_stroking(parts_found=parts, sign_pattern=spread)) is None
    # a box of fewer than min_box_cells cells
    tiny = (450.0, 100.0, 520.0, 140.0)
    assert roll.penis_pattern_axis(_box_pattern(25, tiny), tiny, SIZE) is None
    # the penis must show for init_min_s seconds of the first seconds
    brief = _penis_only(present=lambda i: i < 10)
    assert roll.source_axis(_stroking(parts_found=brief, sign_pattern=covered)) is None


def test_the_boxes_shape_alone_never_gives_the_sign():
    # a tall box and a flow pattern that says "\\": the axis follows the motion; without the motion there is none
    box = (400.0, 90.0, 560.0, 270.0)
    tall = _penis_only(box=box)
    assert roll.source_axis(_stroking(parts_found=tall)) is None
    assert roll.source_axis(_stroking(parts_found=tall, sign_pattern=_box_pattern(-30, box))).tilt < 0
    assert roll.source_axis(_stroking(parts_found=tall, sign_pattern=_box_pattern(30, box))).tilt > 0


def test_a_scene_without_a_penis_has_no_axis_whatever_the_region_moves_like():
    pattern = _box_pattern(25, (0.0, 0.0, 960.0, 540.0))  # one clear line over the whole picture
    assert roll.source_axis(_stroking(sign_pattern=pattern)) is None
    assert roll.source_axis(_stroking(sign_pattern=pattern, parts_found=_penis_only(present=lambda i: False))) is None
    assert roll.source_axis(_stroking()) is None


def test_the_sources_come_in_order_and_the_extra_boxes_stand_in_for_missing_ones():
    box = (400.0, 90.0, 560.0, 270.0)
    pattern = _box_pattern(25, box)
    both = dict(parts_found=_parts(20, axis=(np.sin(np.radians(-30)), -np.cos(np.radians(-30)))), sign_pattern=pattern)
    assert roll.source_axis(_stroking(direction=(50.0, -100.0), **both)).source == "ai"
    assert roll.source_axis(_stroking(**both)).source == "boxes"  # the vulva box's axis before the penis alone
    # no usable stroke in the penis-to-vulva vector: the penis alone
    on_top = [[((400, 90, 560, 270), "penis", 0.9), ((401, 90, 561, 270), "pussy", 0.9)] for _ in range(60)]
    plan = _stroking(parts_found=([i * 100.0 for i in range(60)], on_top, SIZE), sign_pattern=pattern)
    assert roll.source_axis(plan).source == "penis" and roll.source_axis(plan).tilt == pytest.approx(25, abs=0.1)
    # roll_parts are used only where the part check has no boxes
    head = _penis_only(box=box)
    assert roll.source_axis(_stroking(roll_parts=head, sign_pattern=pattern)).source == "penis"
    assert roll.source_axis(_stroking(roll_parts=_parts(20), sign_pattern=pattern)).source == "boxes"
    first = roll.source_axis(_stroking(parts_found=_parts(20), roll_parts=head, sign_pattern=pattern))
    assert first.source == "boxes" and first.tilt == pytest.approx(0, abs=1.0)  # parts_found, not roll_parts


def test_rest_skipped_and_strokeless_scenes_have_no_axis():
    box = (400.0, 90.0, 560.0, 270.0)
    seen = dict(parts_found=_penis_only(box=box), sign_pattern=_box_pattern(25, box))
    assert roll.source_axis(_stroking(**seen)) is not None
    assert roll.source_axis(_stroking(rest=True, **seen)) is None
    assert roll.source_axis(_stroking(skip=True, **seen)) is None
    assert roll.source_axis(_stroking(mode="pose", **seen)) is None
    assert roll.source_axis(ScenePlan(Scene(0, 0, 10_000), **seen)) is None  # no signal
    nothing = _stroking(**seen)
    nothing.signal.actions = []
    assert roll.source_axis(nothing) is None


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
    assert roll.source_axis(start).from_ms is None and roll.source_axis(start).tilt == pytest.approx(30, abs=1.0)
    # the penis shows from 12 s: the axis is that of the 12-18 s window, and the table, the player and the debug file say from when
    later = _stroking(parts_found=_blinking([(12.0, 40)], axis=slant), sign_pattern=_pattern([(1, 0), (-1, 0)]))
    axis = roll.source_axis(later)
    assert axis.source == "boxes" and axis.tilt == pytest.approx(30, abs=1.0) and axis.from_ms == 12_000.0
    # the same scene seen from further into the video: the time is the video's, not the scene's
    shifted = _stroking(2, start=20_000.0, end=60_000.0)
    shifted.parts_found = (lambda t: ([x + 20_000.0 for x in t[0]], t[1], t[2]))(_blinking([(12.0, 20)], axis=slant))
    assert roll.source_axis(shifted).from_ms == 32_000.0
    # where the window starts less than late_s after the scene's start it counts as the start
    near = _stroking(parts_found=_blinking([(0.5, 40)], axis=slant))
    assert roll.source_axis(near).from_ms is None
    # a later window sees the strokes there, not the earlier ones: the scene's other seconds do not move it
    turning = _blinking([(0, 40)], axis=(0.0, 1.0))
    t2, b2, _ = _blinking([(0, 40)], axis=(1.0, 0.0))
    mixed = (turning[0], turning[1][:150] + b2[150:], SIZE)  # vertical for 15 s, then horizontal
    assert abs(roll.source_axis(_stroking(parts_found=mixed)).tilt) < 5
    # the penis alone (no vulva) in the later window: the flow inside its box still gives the axis
    box = (400.0, 90.0, 560.0, 270.0)
    alone = _stroking(parts_found=_blinking([(15.0, 40)], with_vulva=False, half_w=80.0), sign_pattern=_box_pattern(-35, box))
    got = roll.source_axis(alone)
    assert got.source == "penis" and got.tilt == pytest.approx(-35, abs=0.5) and got.from_ms == 15_000.0
    # never in sight (or only blips): no axis
    assert roll.source_axis(_stroking(parts_found=_blinking([(1.0, 1.5), (30.0, 30.4)]), sign_pattern=_box_pattern(25, box))) is None
    # the line is on the penis of the window
    assert roll.source_axis(later).line is not None



def test_the_initial_axis_roll_uses_is_the_reference_of_the_rotation_for_every_source():
    parts = _turning(40, lambda t: 30.0 + _turn_at(15, 10, 3)(t))
    # boxes with a rotation: the reference (source "boxes"), whatever the AI's shaft says
    both = _stroking(parts_found=parts, direction=(-50.0, -100.0), shaft=(0.5, 0.7, 0.4, 0.3))
    axis, rot = roll.scene_axes(both)
    assert rot is not None and axis.source == "boxes" and axis.tilt == pytest.approx(30, abs=1.0) == pytest.approx(rot.ref, abs=0.01)
    assert axis.line is not None and axis.from_ms is None
    assert roll.source_axis(both).source == "ai"  # the sources alone: the AI's shaft first
    # the AI's shaft alone, or the penis box's motion alone: no angle over time, so no rotation and the scene stays 50
    shaft = _stroking(direction=(50.0, -100.0))
    axis, rot = roll.scene_axes(shaft)
    assert axis.source == "ai" and rot is None
    box = (400.0, 90.0, 560.0, 270.0)
    alone = _stroking(parts_found=_penis_only(box=box), sign_pattern=_box_pattern(25, box))
    axis, rot = roll.scene_axes(alone)
    assert axis.source == "penis" and rot is None
    assert roll.scene_axes(_stroking()) == (None, None) and roll.scene_axes(_stroking(rest=True, **dict(parts_found=parts))) == (None, None)
    assert roll.scene_rotation(_stroking(skip=True, parts_found=parts)) is None and roll.scene_rotation(ScenePlan(Scene(0, 0, 1000), parts_found=parts)) is None
    # roll_parts stand in where there is no part check; the part check's boxes first
    assert roll.scene_rotation(_stroking(roll_parts=parts)) is not None
    first = roll.scene_rotation(_stroking(parts_found=_turning(40, lambda t: 5.0), roll_parts=parts))
    assert first.ref == pytest.approx(5, abs=1.0)
    # a penis that shows late: the reference says from when
    late = _stroking(parts_found=_turning(40, lambda t: 20.0, present=lambda i: i >= 150))
    axis, rot = roll.scene_axes(late)
    assert axis.from_ms == pytest.approx(15_000, abs=600) and rot.ref_from_ms == axis.from_ms


def test_the_scene_table_the_debug_file_and_the_player_data_tell_the_axis_and_its_rotation():
    import json

    from funscript_gen import i18n
    from funscript_gen.pipeline import PipelineResult
    from funscript_gen.preview import scene_regions
    from funscript_gen.report import SCENE_COLUMNS, debug_data, rotation_text, scene_headers, scene_rows

    box = (400.0, 90.0, 560.0, 270.0)
    plans = [_stroking(0, 0.0, 40_000.0, parts_found=_turning(40, lambda t: 20.0 + _turn_at(15, 30, 3)(t))),
             _stroking(1, 40_000.0, 50_000.0, direction=(-5.0, -100.0)),  # the AI's shaft: informative, no rotation
             _stroking(2, 50_000.0, 60_000.0, parts_found=_penis_only(box=box), sign_pattern=_box_pattern(25, box)),
             _stroking(3, 60_000.0, 70_000.0),
             ScenePlan(Scene(4, 70_000, 80_000), rest=True)]
    result = PipelineResult(_script(), plans)
    col = SCENE_COLUMNS.index("rotation")
    texts = [r[col] for r in scene_rows(result)]
    assert texts == ["初始 +20°（部位框），轉動 +0…+30°", "初始 -3°（AI），沒有量到轉動", "初始 +25°（陰莖動作），沒有量到轉動", "-", "-"]
    assert len(scene_headers()) == len(SCENE_COLUMNS) and scene_headers()[col] == "初始軸與轉動"
    i18n.set_language("en")
    try:
        assert rotation_text(plans[1]) == "initial -3° (AI), no rotation measured"
        assert rotation_text(plans[0]) == "initial +20° (part boxes), rotation +0…+30°" and scene_headers()[col] == "Initial axis and rotation"
    finally:
        i18n.set_language("zh-TW")
    scenes = debug_data(result)["scenes"]
    assert scenes[0]["initial_axis"]["source"] == "boxes" and len(scenes[0]["initial_axis"]["line"]) == 4
    rot = scenes[0]["rotation"]
    assert rot["windows"] > 60 and rot["measured_s"] > 30 and rot["max"] == pytest.approx(30, abs=1.5) and rot["min"] < 2
    assert 0.8 < rot["share"] <= 1.0 and rot["p05"] <= rot["median"] <= rot["p95"]
    assert scenes[1]["initial_axis"]["source"] == "ai" and scenes[1]["rotation"] is None
    assert scenes[3]["initial_axis"] is None and scenes[3]["rotation"] is None and scenes[4]["initial_axis"] is None
    json.dumps(scenes)
    regions = scene_regions(plans)
    axis = regions[0]["axis"]
    assert axis["source"] == "boxes" and len(axis["line"]) == 4 and "from" not in axis
    assert len(axis["rot"]["t"]) == len(axis["rot"]["d"]) == len(axis["rot"]["l"]) == rot["windows"]
    assert all(len(line) == 4 for line in axis["rot"]["l"]) and axis["rot"]["t"] == sorted(axis["rot"]["t"])
    assert max(axis["rot"]["d"]) == pytest.approx(30, abs=1.5)
    assert "rot" not in regions[1]["axis"] and "rot" not in regions[2]["axis"] and "axis" not in regions[3]
    json.dumps(regions)


def test_the_player_draws_the_measured_axis_and_the_initial_one_and_shows_the_rotation():
    from funscript_gen.preview import player_html

    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    assert "function rotAt(ax, t)" in doc and "preview.js.rotation" in doc and "ax.from == null || t >= ax.from" in doc
    assert "rotNow.l" in doc and "preview.js.tilt_from" in doc


def test_the_cli_reports_roll_apart_from_the_axes_derived_from_the_stroke(tmp_path, capsys):
    from funscript_gen import cli
    from funscript_gen.pipeline import PipelineResult

    plans = [_stroking(0, 0.0, 40_000.0, parts_found=_turning(40, lambda t: 20.0 + _turn_at(15, 30, 3)(t))),
             _stroking(1, 40_000.0, 50_000.0, direction=(-5.0, -100.0))]
    result = PipelineResult(_script(), plans)
    cli._report(result, PipelineOptions(roll=True, pitch=True), tmp_path / "v.funscript", False)
    out = " ".join(capsys.readouterr().out.split())
    assert "derived from the stroke" in out and "roll (R1) measured from the picture, 50 where the angle is not measured" in out
    assert "initial penis axis found in 2 of 2 scenes, rotation measured in 1: 0 +0..+30 deg (from +20, boxes)" in out
    assert (tmp_path / "v.roll.funscript").exists() and (tmp_path / "v.pitch.funscript").exists()
    cli._report(result, PipelineOptions(roll=True), tmp_path / "w.funscript", False)
    out = " ".join(capsys.readouterr().out.split())
    assert "derived from the stroke" not in out and "R1 gain 1" in out


# ---------------------------------------------------------------- the boxes through the scene

def _sighting(calls: list, full, sparse=None, vulva: bool = True):
    """detect_span stand-in for a scene whose penis (and, with `vulva`, the vulva) shows in the (from s, to s) pairs `full`
    (video time) at the detection's rate, and in `sparse` at the 1 fps scan (default: the same)."""
    from funscript_gen.tracking import parts

    sparse = full if sparse is None else sparse

    def detect_span(detector, video, start_ms, end_ms, fps, conf=parts.CONF, stop=None):
        calls.append((start_ms, end_ms, fps, conf))
        spans = full if fps > 1.0 else sparse
        times = [k * 1000 / fps for k in range(int(np.ceil(start_ms * fps / 1000 - 1e-9)), int(np.ceil(end_ms * fps / 1000 - 1e-9)))]
        shown = [((400.0, 90.0, 560.0, 270.0), "penis", 0.9)] + ([((440.0, 270.0, 520.0, 330.0), "pussy", 0.8)] if vulva else [])
        return times, [shown if any(a * 1000 <= t < b * 1000 for a, b in spans) else [] for t in times], SIZE
    return detect_span


def _scan(monkeypatch, full, sparse=None, start=0.0, end=60_000.0, vulva: bool = True, **kw):
    from funscript_gen import pipeline
    from funscript_gen.tracking import parts

    calls: list = []
    monkeypatch.setattr(parts, "detect_span", _sighting(calls, full, sparse, vulva))
    plan = ScenePlan(Scene(0, start, end), source=(np.array([start, end]), np.zeros(2)), **kw)
    plan.flow_position = plan.source
    scan = pipeline.PartScan([], None, PipelineOptions(), detector=object(), defer=True)
    try:
        pipeline.collect_roll_parts([plan], scan)
    finally:
        scan.close()
    return plan, calls


def _joined(calls: list, fps: float) -> list[tuple[float, float]]:
    """The spans detected at `fps` with the pieces they were detected in joined again."""
    out: list[list[float]] = []
    for a, b, f, _ in sorted(c for c in calls if c[2] == fps):
        if out and out[-1][1] == a:
            out[-1][1] = b
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def test_the_scene_is_scanned_then_detected_around_the_sightings_at_the_roll_rate(monkeypatch):
    P = roll.DEFAULT_PARAMS
    plan, calls = _scan(monkeypatch, [(20.0, 30.0)])
    assert _joined(calls, 1.0) == [(0.0, 60_000.0)]  # the scan: the whole scene at 1 fps
    assert _joined(calls, P.fps) == [(20_000.0 - P.pad_s * 1000, 30_000.0 + P.pad_s * 1000)]  # the sightings (the last scan sample at 29 s sees it until 30 s), padded
    assert {c[3] for c in calls} == {0.15}  # at the part check's lower confidence, the scan too
    times, boxes, size = plan.roll_parts
    assert size == SIZE and 16_900 < times[0] < 17_300 and 32_700 < times[-1] < 33_000
    assert np.allclose(np.diff(times), 1000 / P.fps) and len(times) == len(boxes)
    seen = [t for t, f in zip(times, boxes) if f]
    assert min(seen) >= 20_000 and max(seen) < 30_000  # boxes only where the penis shows
    assert plan.parts_found is None  # kept apart from the part check's boxes


def test_sightings_close_together_make_one_span_and_far_apart_ones_two_with_empty_frames_between(monkeypatch):
    P = roll.DEFAULT_PARAMS
    plan, calls = _scan(monkeypatch, [(10.0, 12.0), (16.0, 18.0)])  # 4 s apart: the padded spans meet
    assert _joined(calls, P.fps) == [(7_000.0, 21_000.0)]
    plan, calls = _scan(monkeypatch, [(5.0, 8.0), (40.0, 45.0)])
    assert _joined(calls, P.fps) == [(2_000.0, 11_000.0), (37_000.0, 48_000.0)]
    times, boxes, _ = plan.roll_parts
    assert np.allclose(np.diff(times), 1000 / P.fps)  # no hole in the time: the stretch between is empty frames
    middle = [f for t, f in zip(times, boxes) if 11_000 <= t < 37_000]
    assert len(middle) > 100 and not any(middle)
    # at the scene's ends the spans are cut there
    plan, calls = _scan(monkeypatch, [(0.0, 2.0), (58.0, 60.0)])
    assert _joined(calls, P.fps) == [(0.0, 5_000.0), (55_000.0, 60_000.0)]
    assert plan.roll_parts[0][0] == 0.0


def test_a_penis_without_a_vulva_is_detected_only_for_its_first_seconds_the_initial_axis_needs(monkeypatch):
    P = roll.DEFAULT_PARAMS
    plan, calls = _scan(monkeypatch, [(20.0, 50.0)], vulva=False)  # no angle without the vulva: not through the scene
    assert _joined(calls, P.fps) == [(19_000.0, 27_000.0)]
    assert roll.first_window(plan.roll_parts) is not None and roll.penis_box(plan.roll_parts) is not None
    assert roll.scene_rotation(dataclasses.replace(_stroking(0, 0.0, 60_000.0), roll_parts=plan.roll_parts)) is None


def test_a_scene_without_a_sighting_has_no_roll_boxes_and_costs_only_the_scan(monkeypatch):
    plan, calls = _scan(monkeypatch, [])
    assert plan.roll_parts is None and [c[2] for c in calls] != [] and {c[2] for c in calls} == {1.0}


def test_the_detection_finds_a_penis_the_scan_at_the_lower_confidence_sees(monkeypatch):
    # (the stand-in answers by fps only; the point is that every call takes part_conf)
    plan, calls = _scan(monkeypatch, [(10.0, 20.0)], sparse=[(14.0, 15.0)])
    assert _joined(calls, roll.DEFAULT_PARAMS.fps) == [(11_000.0, 18_000.0)]  # around the scan's sighting only
    assert {c[3] for c in calls} == {0.15}


def test_the_roll_boxes_serve_the_rotation_for_every_scene_without_part_boxes_the_ai_shaft_too():
    from funscript_gen import pipeline

    def plan(k, **kw):
        p = ScenePlan(Scene(k, k * 10_000.0, k * 10_000.0 + 8_000.0), source=(np.zeros(2), np.zeros(2)), **kw)
        return p

    plans = [plan(0), plan(1, direction=(50.0, -100.0)), plan(2, parts_found=([0.0], [[]], SIZE)), plan(3, rest=True),
             plan(4, skip=True), plan(5, mode="pose"), ScenePlan(Scene(6, 60_000.0, 68_000.0))]
    assert [p.scene.index for p in pipeline.roll_todo(plans)] == [0, 1]  # the shaft is one line: no angle over time


def test_collect_roll_parts_does_nothing_without_a_detector(monkeypatch):
    from funscript_gen import pipeline
    from funscript_gen.tracking import parts

    def broken(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(parts, "PartDetector", broken)
    plans = [ScenePlan(Scene(0, 0.0, 8_000.0), source=(np.zeros(2), np.zeros(2)))]
    scan = pipeline.PartScan([p.scene for p in plans], None, PipelineOptions(), defer=True)
    assert scan.error == "offline"
    pipeline.collect_roll_parts(plans, scan)
    assert all(p.roll_parts is None for p in plans)


def test_the_boxes_through_the_scene_give_the_rotation_where_the_penis_shows(monkeypatch):
    """The detected boxes (empty where nothing was seen) go through the rotation like the part check's."""
    from funscript_gen.tracking import parts

    turning = _turning(60, _turn_at(25, 30, 3), fps=roll.DEFAULT_PARAMS.fps)
    by_time = dict(zip(turning[0], turning[1]))

    def detect_span(detector, video, start_ms, end_ms, fps, conf=parts.CONF, stop=None):
        if fps <= 1.0:  # the scan sees both parts in 10..60 s
            times = [float(k * 1000) for k in range(int(np.ceil(start_ms / 1000)), int(np.ceil(end_ms / 1000)))]
            both = [((400.0, 90.0, 560.0, 270.0), "penis", 0.9), ((440.0, 270.0, 520.0, 330.0), "pussy", 0.8)]
            return times, [both if t >= 10_000 else [] for t in times], SIZE
        times = [t for t in turning[0] if start_ms <= t < end_ms]
        return times, [by_time[t] if t >= 10_000 else [] for t in times], SIZE

    monkeypatch.setattr(parts, "detect_span", detect_span)
    from funscript_gen import pipeline

    plan = _stroking(0, 0.0, 60_000.0)
    plan.source = (np.array([0.0, 60_000.0]), np.zeros(2))
    scan = pipeline.PartScan([], None, PipelineOptions(), detector=object(), defer=True)
    try:
        pipeline.collect_roll_parts([plan], scan)
    finally:
        scan.close()
    rot = roll.scene_rotation(plan)
    assert rot is not None and rot.ref_from_ms == pytest.approx(10_000, abs=1_600)
    assert rot.measured_s < 50 and rot.span()[1] == pytest.approx(30, abs=1.5)  # measured only where it shows
    acts = derive_axes(Funscript([Action(0, 0), Action(59_999, 100)]), [plan], PipelineOptions(roll=True))["R1"].actions
    assert max(a.pos for a in acts) == pytest.approx(80, abs=1.5)


def test_an_analysis_with_roll_serves_a_run_with_or_without_it_and_an_older_one_only_the_latter(tmp_path):
    from funscript_gen.options import analysis_key
    from funscript_gen.pipeline import ROLL_BOXES_VERSION, VideoAnalysis

    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    st = (video.stat().st_size, video.stat().st_mtime_ns)
    key = analysis_key(resolve({}))
    plain = VideoAnalysis(video, key, [], None, st)
    with_roll = VideoAnalysis(video, key, [], None, st, roll_boxes=ROLL_BOXES_VERSION)
    first_seconds = VideoAnalysis(video, key, [], None, st, roll_boxes=True)  # the first seconds only
    first_stretch = VideoAnalysis(video, key, [], None, st, roll_boxes=2)  # the first stretch with a penis
    through_scene = VideoAnalysis(video, key, [], None, st, roll_boxes=3)  # the boxes through the scene, no penis motion
    assert ROLL_BOXES_VERSION == 4
    assert all(a.serves(video, key) for a in (plain, with_roll, first_seconds, first_stretch, through_scene))
    assert with_roll.serves(video, key, roll=True) and not plain.serves(video, key, roll=True)
    assert not first_seconds.serves(video, key, roll=True) and not first_stretch.serves(video, key, roll=True)
    assert not through_scene.serves(video, key, roll=True)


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
    plan.shaft, plan.roll_parts, analysis.roll_boxes = (0.1, 0.2, 0.3, 0.4), ([0.0], [[]], SIZE), 3
    save_analysis(analysis, tmp_path / "new.pkl")
    back = load_analysis(tmp_path / "new.pkl")
    assert back.plans[0].shaft == (0.1, 0.2, 0.3, 0.4) and back.plans[0].roll_parts[2] == SIZE and back.roll_boxes == 3


def test_analysing_with_roll_adds_the_scene_boxes_and_changes_nothing_else(tmp_path, monkeypatch):
    from test_synthetic import synthetic_clip

    from funscript_gen import pipeline
    from funscript_gen.pipeline import analyze_video, render
    from funscript_gen.tracking import parts

    scan_confs = []

    class Detector:  # sees a penis only at the lower confidence the roll boxes use, not in the part check's scan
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
    assert all(p.roll_parts is None and p.roll_motion is None for p in off.plans)
    assert all(p.roll_parts is not None for p in on.plans)
    assert any(p.roll_motion is not None for p in on.plans)  # the penis box's motion, for the scenes the scan saw a penis in
    assert [p.parts_found for p in on.plans] == [p.parts_found for p in off.plans]  # the part check's boxes: the same
    assert 0.15 in scan_confs  # the scene was scanned and detected at part_conf
    assert render(on, PipelineOptions(**base)).funscript.actions == render(off, PipelineOptions(**base)).funscript.actions
    assert on.serves(tmp_path / "syn.mp4", off.key, roll=True) and not off.serves(tmp_path / "syn.mp4", off.key, roll=True)
    # without the part check the part check's scan does not run: only the roll boxes are detected
    scan_confs.clear()
    only = analyze_video(tmp_path / "syn.mp4", PipelineOptions(roll=True, part_sign=False, **base))
    assert only.roll_boxes == pipeline.ROLL_BOXES_VERSION and all(p.parts_found is None and p.roll_parts is not None for p in only.plans)
    assert set(scan_confs) == {0.15}  # no scan at the model's confidence


def test_the_cli_has_the_roll_dead_band_flag():
    from typer.testing import CliRunner

    from funscript_gen.cli import app

    for command in ("generate", "render"):
        raw = CliRunner().invoke(app, [command, "--help"], terminal_width=200).output
        out = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", raw).split())  # CI's terminal colours the option names
        assert "--roll-deadband" in out and "--roll-gain" in out
