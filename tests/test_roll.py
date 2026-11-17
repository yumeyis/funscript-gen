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
    assert roll.roll_actions([], 20.0, 0, 0) == [Action(0, 50), Action(0, 50)]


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
    assert "derived from the stroke" in out and "roll (R1) measured from the part boxes: 1" in out  # 10+ s clear
    assert (tmp_path / "v.roll.funscript").exists() and (tmp_path / "v.pitch.funscript").exists()
    cli._report(result, PipelineOptions(roll=True), tmp_path / "w.funscript", False)
    out = " ".join(capsys.readouterr().out.split())
    assert "derived from the stroke" not in out and "R1 gain 20" in out
