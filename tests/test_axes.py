"""The axes derived from the stroke (pitch, surge, twist): the formulas, the range and rest scenes, the files written."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from funscript_gen import multiaxis
from funscript_gen.axes import axis_path, coupled, derive_axes, enabled, output_files, save_script, simplify, twist
from funscript_gen.export.funscript import Action, Funscript
from funscript_gen.options import BY_NAME, UI_OPTIONS, OptionError, build, defaults, resolve, values_of
from funscript_gen.pipeline import PipelineOptions, ScenePlan
from funscript_gen.video.scenes import Scene


def _script() -> Funscript:
    return Funscript([Action(0, 0), Action(500, 100), Action(1000, 50), Action(1500, 20)],
                     metadata={"creator": "funscript-gen test", "title": "clip"})


def test_the_opposite_axis_is_fifty_minus_gain_times_the_stroke():
    out = coupled(_script().actions, 0.5, "opposite", 0, 100)
    assert [(a.at, a.pos) for a in out] == [(0, 50), (500, 0), (1000, 25), (1500, 40)]


def test_the_same_axis_follows_the_stroke_around_the_middle():
    out = coupled(_script().actions, 0.5, "same", 0, 100)
    assert [(a.at, a.pos) for a in out] == [(0, 25), (500, 75), (1000, 50), (1500, 35)]
    with pytest.raises(ValueError):
        coupled(_script().actions, 0.5, "sideways", 0, 100)


def test_positions_are_taken_within_the_output_range_and_clamped():
    acts = [Action(0, 20), Action(100, 80), Action(200, 35)]  # the stroke was written into 20..80
    assert [a.pos for a in coupled(acts, 1.0, "opposite", 20, 80)] == [50, 0, 25]
    assert [a.pos for a in coupled([Action(0, 0), Action(1, 100)], 1.0, "same", 20, 80)] == [0, 100]  # outside: clamped
    assert [a.pos for a in coupled(acts, 0.35, "opposite", 20, 80)] == [50, 15, 41]


def test_rest_scenes_are_neutral():
    acts = [Action(0, 100), Action(999, 100), Action(1000, 100), Action(1500, 0)]
    out = coupled(acts, 0.5, "opposite", 0, 100, [(0, 1000)])
    assert [a.pos for a in out] == [50, 50, 0, 50]  # the stroke at 100 would be 0; at 0 it would be 50


def _strokes(spec: list[tuple[int, int]], step: int = 250) -> list[Action]:
    """Turning points every `step` ms going between each (low, high) pair, one stroke per pair."""
    acts, at = [], 0
    for low, high in spec:
        acts += [Action(at, low), Action(at + step, high)]
        at += 2 * step
    return acts


def test_twist_swings_against_the_stroke_on_a_run_of_shallow_strokes():
    acts = _strokes([(0, 100)] * 2 + [(70, 90)] * 3 + [(0, 100)] * 2)  # big, shallow, big
    out = twist(acts, 25, 25, 4, 0, 100)
    assert [a.at for a in out] == [a.at for a in acts]
    # the shallow run is turns 4..9 (70, 90, ...; the drops from 100 and to 0 are too big): low turn 75, high turn 25
    assert [a.pos for a in out] == [50, 50, 50, 50, 75, 25, 75, 25, 75, 25, 50, 50, 50, 50]
    assert [a.pos for a in twist(acts, 25, 30, 4, 0, 100)][3] == 25  # 100 -> 70 moves 30: shallow at 30
    same = twist(acts, 25, 25, 4, 0, 100, follow="same")
    assert [a.pos for a in same][4:10] == [25, 75, 25, 75, 25, 75]
    with pytest.raises(ValueError):
        twist(acts, 25, 30, 4, 0, 100, follow="sideways")


def test_twist_needs_a_long_enough_run_and_short_moves():
    acts = _strokes([(0, 100)] * 2 + [(70, 90)] + [(0, 100)] * 2)  # one shallow stroke: three small moves at most
    assert {a.pos for a in twist(acts, 25, 30, 4, 0, 100)} == {50}
    slow = _strokes([(70, 90)] * 4, step=1500)  # small but each move 1.5 s: not strokes
    assert {a.pos for a in twist(slow, 25, 30, 4, 0, 100)} == {50}
    every = twist(_strokes([(0, 100)] * 3), 25, 100, 4, 0, 100)  # shallow 100: every stroke twists
    assert [a.pos for a in every] == [75, 25, 75, 25, 75, 25]
    assert twist([], 25, 30, 4, 0, 100) == []


def test_twist_follows_the_line_between_turns_and_holds_plateaus_and_rests():
    acts = [Action(0, 70), Action(100, 80), Action(250, 90), Action(500, 70), Action(750, 90), Action(1000, 70),
            Action(1100, 70), Action(1250, 90)]
    out = twist(acts, 20, 30, 4, 0, 100)
    # 80 is halfway from the low turn (70) to the high turn (90): halfway from 70 to 30; the plateau holds
    assert [a.pos for a in out] == [70, 50, 30, 70, 30, 70, 70, 30]
    held = twist([*acts, Action(1400, 90)], 20, 30, 4, 0, 100)  # a plateau at the end
    assert [a.pos for a in held][-2:] == [30, 30]
    rest = twist(acts, 20, 30, 4, 0, 100, rest_spans=[(0, 600)])  # the run is cut by the rest scene
    assert {a.pos for a in rest} == {50}
    # positions within the output range: 70..90 of 0..100 is 40..80 of 20..70, too big for 30
    assert {a.pos for a in twist(acts, 20, 30, 4, 20, 70)} == {50}


def _plans() -> list[ScenePlan]:
    return [ScenePlan(Scene(0, 0, 1000), rest=True), ScenePlan(Scene(1, 1000, 2000))]


def test_derive_axes_makes_the_enabled_axes_in_axis_order():
    script = _script()
    assert derive_axes(script, _plans(), PipelineOptions()) == {}
    opts = PipelineOptions(pitch=True, surge=True, pitch_gain=0.5, surge_gain=0.35)
    axes = derive_axes(script, _plans(), opts)
    assert list(axes) == ["L1", "R2"]  # surge before pitch
    assert [(a.at, a.pos) for a in axes["R2"].actions] == [(0, 50), (500, 50), (1000, 25), (1500, 40)]  # 0..1000 rests
    assert [a.pos for a in axes["L1"].actions] == [50, 50, 32, 43]
    assert axes["R2"].metadata == script.metadata and axes["R2"].range == script.range
    assert enabled(PipelineOptions(pitch=True)) == [("R2", 0.5)]
    assert list(derive_axes(script, _plans(), PipelineOptions(surge=True, axes_follow="same"))) == ["L1"]
    both = derive_axes(script, _plans(), PipelineOptions(pitch=True, twist=True))
    assert list(both) == ["R0", "R2"]  # twist (R0) before pitch, as a merged file lists them
    assert enabled(PipelineOptions(twist=True, twist_amount=30)) == [("R0", 30)]


def test_derive_axes_twists_with_the_settings():
    acts = _strokes([(70, 90)] * 3)
    script = Funscript(acts)
    axes = derive_axes(script, [], PipelineOptions(twist=True, twist_amount=30))
    assert [a.pos for a in axes["R0"].actions] == [80, 20, 80, 20, 80, 20]
    assert {a.pos for a in derive_axes(script, [], PipelineOptions(twist=True, twist_shallow=10))["R0"].actions} == {50}
    same = derive_axes(script, [], PipelineOptions(twist=True, axes_follow="same"))
    assert [a.pos for a in same["R0"].actions][:2] == [25, 75]


def test_without_axes_the_main_file_is_what_funscript_save_writes(tmp_path):
    script = _script()
    script.save(tmp_path / "old.funscript")
    assert save_script(script, {}, tmp_path / "new.funscript") == [tmp_path / "new.funscript"]
    assert (tmp_path / "new.funscript").read_bytes() == (tmp_path / "old.funscript").read_bytes()
    assert save_script(script, {}, tmp_path / "m.funscript", merged=True) == [tmp_path / "m.funscript"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["m.funscript", "new.funscript", "old.funscript"]


def test_separate_files_are_named_by_the_axis_suffix(tmp_path):
    script = _script()
    axes = derive_axes(script, [], PipelineOptions(pitch=True, surge=True))
    out = tmp_path / "video.funscript"
    paths = save_script(script, axes, out)
    assert [p.name for p in paths] == ["video.funscript", "video.surge.funscript", "video.pitch.funscript"]
    assert axis_path(out, "R2") == tmp_path / "video.pitch.funscript"
    assert output_files(out, PipelineOptions(pitch=True)) == [out, tmp_path / "video.pitch.funscript"]
    assert output_files(out, PipelineOptions(pitch=True, axes_merged=True)) == [out]
    assert Funscript.load(out).actions == script.normalized().actions  # the main file is untouched
    assert Funscript.load(paths[2]).actions == axes["R2"].actions
    plan = multiaxis.classify(paths)  # the axis files are read back as one script
    assert plan.kind == "merge" and not plan.problems
    assert list(plan.sets[0].axes) == ["L1", "R2"] and plan.sets[0].name == "video"


def test_a_merged_file_is_read_back_by_multiaxis(tmp_path):
    script = _script()
    axes = derive_axes(script, [], PipelineOptions(pitch=True, surge=True))
    out = tmp_path / "video.funscript"
    assert save_script(script, axes, out, merged=True) == [out]
    assert [p.name for p in tmp_path.iterdir()] == ["video.funscript"]
    data = json.loads(out.read_text(encoding="utf-8"))
    assert [a["id"] for a in data["axes"]] == ["L1", "R2"] and data["metadata"]["title"] == "clip"
    assert data["actions"] == [{"at": a.at, "pos": a.pos} for a in script.actions]
    plan = multiaxis.classify([out])
    assert plan.kind == "split" and not plan.problems
    s = plan.sets[0]
    assert s.axes["R2"] == [{"at": a.at, "pos": a.pos} for a in axes["R2"].actions]
    main, others = s.funscripts()
    assert main.actions == script.normalized().actions and others["L1"].actions == axes["L1"].actions


def test_the_options_build_and_round_trip():
    assert (BY_NAME["pitch_gain"].default, BY_NAME["surge_gain"].default) == (0.5, 0.35)
    opts = build(resolve({"pitch": True, "pitch_gain": 0.4, "axes_follow": "same", "axes_merged": True}))
    assert opts.pitch and not opts.surge and opts.pitch_gain == 0.4 and opts.axes_follow == "same" and opts.axes_merged
    back = values_of(opts)
    assert back["pitch"] and back["pitch_gain"] == 0.4 and back["axes_follow"] == "same" and back["axes_merged"]
    assert {"pitch", "pitch_gain", "surge", "surge_gain", "axes_follow"} <= {o.name for o in UI_OPTIONS}
    assert "axes_merged" not in {o.name for o in UI_OPTIONS}  # the web UI offers both ways at once
    assert not defaults()["pitch"] and not defaults()["surge"] and defaults()["axes_follow"] == "opposite"
    tw = build(resolve({"twist": True, "twist_amount": 30, "twist_shallow": 100}))
    assert tw.twist and (tw.twist_amount, tw.twist_shallow) == (30, 100)
    assert values_of(tw)["twist_amount"] == 30 and {"twist", "twist_amount", "twist_shallow"} <= {o.name for o in UI_OPTIONS}
    assert not defaults()["twist"] and (defaults()["twist_amount"], defaults()["twist_shallow"]) == (25, 30)
    for bad in ({"pitch_gain": 0}, {"surge_gain": 1.5}, {"axes_follow": "up"}, {"twist_amount": 0},
                {"twist_amount": 60}, {"twist_shallow": 101}, {"twist_amount": 2.5}):
        with pytest.raises(OptionError):
            build(resolve(bad))


def test_save_both_writes_every_download_and_skips_what_it_is_told(tmp_path):
    from funscript_gen.axes import download_files, merged_path, save_both

    script = Funscript([Action(0, 0), Action(500, 100), Action(1000, 0)], metadata={"title": "clip"})
    opts = PipelineOptions(pitch=True, surge=True)
    axes = derive_axes(script, [], opts)
    out = tmp_path / "clip.funscript"
    paths = save_both(script, axes, out)
    single, merged = download_files(out, opts)
    assert paths == [*single, *merged] == [out, tmp_path / "clip.surge.funscript", tmp_path / "clip.pitch.funscript",
                                           tmp_path / "merged" / "clip.funscript"]  # the merged file: the main name
    assert all(p.exists() for p in paths) and merged_path(out) == paths[-1]
    assert list(multiaxis.load_merged(paths[-1]).axes) == ["L1", "R2"]
    assert Funscript.load(out).actions == Funscript.load(paths[-1]).actions  # the same stroke, more axes
    assert save_both(script, {}, tmp_path / "plain.funscript") == [tmp_path / "plain.funscript"]
    assert download_files(out, PipelineOptions()) == ([out], [])
    kept = tmp_path / "other.pitch.funscript"
    got = save_both(script, axes, tmp_path / "other.funscript", skip=[kept, merged_path(tmp_path / "other.funscript")])
    assert kept not in got and not kept.exists() and not (tmp_path / "merged" / "other.funscript").exists()


def test_render_writes_the_axes_beside_the_script(tmp_path):
    from test_synthetic import synthetic_clip

    from funscript_gen.cli import app
    from funscript_gen.pipeline import generate, save_analysis

    synthetic_clip(tmp_path / "syn.mp4")
    result = generate(tmp_path / "syn.mp4", PipelineOptions(use_ai=False, flow_workers=2))
    save_analysis(result.analysis, tmp_path / "syn.analysis.pkl")
    out = tmp_path / "syn.funscript"

    r = CliRunner().invoke(app, ["render", str(tmp_path / "syn.analysis.pkl"), "-o", str(out), "--no-part-sign"])
    assert r.exit_code == 0, r.output
    assert sorted(p.name for p in tmp_path.glob("*.funscript")) == ["syn.funscript"]  # off: only the stroke
    stroke = Funscript.load(out)

    r = CliRunner().invoke(app, ["render", str(tmp_path / "syn.analysis.pkl"), "-o", str(out), "--no-part-sign",
                                 "--pitch", "--surge", "--surge-gain", "0.2"])
    assert r.exit_code == 0, r.output
    assert sorted(p.name for p in tmp_path.glob("*.funscript")) == ["syn.funscript", "syn.pitch.funscript", "syn.surge.funscript"]
    assert Funscript.load(out).actions == stroke.actions  # the stroke does not change
    pitch = Funscript.load(tmp_path / "syn.pitch.funscript")
    assert [a.at for a in pitch.actions] == [a.at for a in stroke.actions]
    assert [a.pos for a in pitch.actions] == [round(max(0, min(100, 50 - 0.5 * a.pos))) for a in stroke.actions]
    assert multiaxis.classify([out, tmp_path / "syn.pitch.funscript", tmp_path / "syn.surge.funscript"]).kind == "merge"

    r = CliRunner().invoke(app, ["render", str(tmp_path / "syn.analysis.pkl"), "-o", str(out), "--no-part-sign",
                                 "--twist", "--twist-shallow", "100", "--twist-amount", "20"])
    assert r.exit_code == 0, r.output
    assert "R0 swing 20" in " ".join(r.output.split())
    twisted = Funscript.load(tmp_path / "syn.twist.funscript")
    assert twisted.actions == twist(stroke.actions, 20, 100, 4, 0, 100)  # every stroke: shallow 100
    assert {a.pos for a in twisted.actions} - {50} and all(30 <= a.pos <= 70 for a in twisted.actions)

    r = CliRunner().invoke(app, ["render", str(tmp_path / "syn.analysis.pkl"), "-o", str(tmp_path / "m.funscript"),
                                 "--no-part-sign", "--pitch", "--axes-merged"])
    assert r.exit_code == 0, r.output
    assert multiaxis.classify([tmp_path / "m.funscript"]).kind == "split"
    assert not (tmp_path / "m.pitch.funscript").exists()


def test_the_web_ui_writes_and_offers_the_axes(tmp_path, monkeypatch):
    from test_app import _form
    from test_parallel import _clip

    from funscript_gen import webui as ui

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path / "out")
    monkeypatch.setattr(ui, "_cleanup_file", tmp_path / "cleanup.json")
    monkeypatch.setattr(ui, "LOCAL_FILES", True)
    monkeypatch.setattr(ui, "_last_file", tmp_path / "last.json")
    video = tmp_path / "videos" / "clip.mp4"
    video.parent.mkdir()
    _clip(video, seconds=3.0)
    ui.output_store().set_beside_video(True)
    form = dict(zip(ui.FORM_NAMES, _form(ui))) | {"pitch": True}
    values = [form[n] for n in ui.FORM_NAMES]
    out = ui.run(None, str(video), None, None, *values, progress=lambda *a, **k: None)
    files, job = out[0], out[-2]
    # one file per axis and the merged one are offered together, the merged one under the main file's name
    assert [Path(p).name for p in files] == ["clip.funscript", "clip.pitch.funscript"]
    assert [list(Path(p).parts[-2:]) for p in out[5]] == [["merged", "clip.funscript"]]
    assert (tmp_path / "videos" / "clip.pitch.funscript").exists() and "R2" in out[4]  # beside the video; in the player
    assert not (tmp_path / "videos" / "merged").exists()  # beside the video it would be the main file's name
    ui.flip_job_scene(job, job.result.plans[0].scene.index); ui.EditSession(job).write()  # the axis is derived from the script as it is saved
    pitch = Funscript.load(job.out_path.with_name("clip.pitch.funscript"))
    stroke = Funscript.load(job.out_path)
    assert [a.pos for a in pitch.actions] == [round(max(0, min(100, 50 - 0.5 * a.pos))) for a in stroke.actions]
    assert Funscript.load(tmp_path / "videos" / "clip.pitch.funscript").actions == pitch.actions
    merged = multiaxis.load_merged(job.out_path.parent / "merged" / "clip.funscript")  # follows the flip too
    assert merged.name == "clip" and merged.axes["R2"] == [{"at": a.at, "pos": a.pos} for a in pitch.actions]
    assert not (tmp_path / "videos" / "clip.surge.funscript").exists()

    Funscript([Action(0, 50)], metadata={"creator": "by hand"}).save(tmp_path / "videos" / "clip.pitch.funscript")
    ui.flip_job_scene(job, job.result.plans[0].scene.index); ui.EditSession(job).write()  # a hand-made axis file beside the video is left alone
    assert Funscript.load(tmp_path / "videos" / "clip.pitch.funscript").metadata["creator"] == "by hand"


def _line(actions: list[Action], at: float) -> float:
    """The position of a set of actions at `at` ms by linear interpolation (held before the first and after the last)."""
    if at <= actions[0].at:
        return actions[0].pos
    for a, b in zip(actions, actions[1:]):
        if at <= b.at:
            return a.pos + (b.pos - a.pos) * (at - a.at) / (b.at - a.at)
    return actions[-1].pos


def test_simplify_keeps_the_two_ends_of_every_run_of_the_same_position():
    pts = lambda *p: [Action(i * 100, v) for i, v in enumerate(p)]
    out = lambda *p: [(a.at, a.pos) for a in simplify(pts(*p))]
    assert out(50, 50, 50, 50, 50, 20, 20, 80) == [(0, 50), (400, 50), (500, 20), (600, 20), (700, 80)]
    assert out(50, 50, 50) == [(0, 50), (200, 50)]  # a flat start or end keeps its two ends
    assert out(10, 50, 50, 50, 50) == [(0, 10), (100, 50), (400, 50)]
    assert out(50, 50) == [(0, 50), (100, 50)] and out(50) == [(0, 50)] and out() == []  # a run of 2, 1, none stays
    assert out(10, 20, 10, 20) == [(0, 10), (100, 20), (200, 10), (300, 20)]  # nothing flat: untouched
    assert out(50, 50, 20, 50, 50) == [(0, 50), (100, 50), (200, 20), (300, 50), (400, 50)]  # the same value apart is two runs


def test_the_derived_axes_are_simplified_and_move_exactly_as_before():
    acts = _strokes([(0, 100)] * 5 + [(70, 90)] * 6 + [(0, 100)] * 5)  # a twist burst between big strokes
    script = Funscript(acts)
    opts = PipelineOptions(twist=True, pitch=True, surge=True, twist_amount=30)
    axes = derive_axes(script, [], opts)
    raw = {"R0": twist(acts, 30, opts.twist_shallow, 4, 0, 100)}
    twisted = axes["R0"].actions
    assert len(twisted) < len(acts) and len(twisted) == len(simplify(raw["R0"]))  # the 50s of the strokes before and after
    assert [(a.at, a.pos) for a in twisted][0] == (0, 50) and twisted[1].pos == 50 and twisted[1].at >= 2000  # a long hold: its two ends
    assert twisted[-1].pos == 50 and twisted[-1].at == acts[-1].at
    full = coupled(acts, opts.pitch_gain, opts.axes_follow, 0, 100)
    for name, want in (("R0", raw["R0"]), ("R2", full)):
        for a in want:  # the line passes through every action of the unsimplified axis
            assert _line(axes[name].actions, a.at) == pytest.approx(a.pos)
    assert axes["R0"].metadata == script.metadata and axes["R0"].range == script.range
    assert derive_axes(script, [], PipelineOptions()) == {}
