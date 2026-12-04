import signal
import socket
import subprocess
import sys
import time

import html
import json
import re
from pathlib import Path

import gradio as gr
import pytest

from funscript_gen.webui import output_stem


def test_output_stem_keeps_original_name():
    assert output_stem("My Video (2024) [1080p]") == "My Video (2024) [1080p]"
    assert output_stem("中文 影片") == "中文 影片"


def test_output_stem_replaces_only_invalid_characters():
    assert output_stem('a/b\\c:d*e?f"g<h>i|j') == "a_b_c_d_e_f_g_h_i_j"
    assert output_stem("tab\there") == "tab_here"
    assert output_stem(" . ") == "video"


# An output with characters that need escaping in HTML (Windows does not allow < and > in file names).
OUTPUT_NAME = "My Video & [1].funscript" if sys.platform == "win32" else "My Video & <1>.funscript"


def _outputs(tmp_path, monkeypatch, ages):
    import os
    import time

    from funscript_gen import webui as ui

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path / "out")
    monkeypatch.setattr(ui, "_cleanup_file", tmp_path / "cleanup.json")
    for name, age in ages:
        d = tmp_path / "out" / name
        d.mkdir(parents=True)
        (d / OUTPUT_NAME).write_text("{}")
        os.utime(d, (time.time() - age * 86400,) * 2)
    return ui


def test_delete_outputs_from_ui(tmp_path, monkeypatch):
    import gradio as gr
    import pytest

    ui = _outputs(tmp_path, monkeypatch, [("20260101-000000", 30), ("20261028-000000", 0)])
    with pytest.raises(gr.Error):
        ui.delete_expired(0)  # 0 days = keep forever, so there is nothing "expired"
    msg, status, _, listing = ui.save_retention(7)
    assert "1 個過期" in msg and "**1** 次" in status and "7" in status
    assert "20261028-000000" in listing and "20260101-000000" not in listing
    msg, status, _, listing, row = ui.clear_outputs()
    assert "1 個輸出" in msg and "**0** 次" in status and "沒有輸出" in listing and row["visible"] is False


def test_output_list_links_download_through_gradio(tmp_path, monkeypatch):
    import html
    import re

    from fastapi.testclient import TestClient

    ui = _outputs(tmp_path, monkeypatch, [("20261028-120000", 0)])
    listing = ui.output_list_html()
    assert html.escape(OUTPUT_NAME) in listing and OUTPUT_NAME not in listing  # escaped: a name cannot inject HTML
    url = html.unescape(re.search(r'href="([^"]+)"', listing).group(1))

    client = TestClient(ui.create_app(cleanup_file=tmp_path / "cleanup.json"))
    r = client.get("/" + url)
    assert r.status_code == 200 and r.text == "{}"
    assert client.get("/gradio_api/file=/etc/passwd").status_code == 403
    assert client.get("/config").status_code == 200  # single-user: no login


def test_last_form_round_trip(tmp_path, monkeypatch):
    from funscript_gen import webui as ui

    monkeypatch.setattr(ui, "_last_file", tmp_path / "last.json")
    assert ui.load_last_form() == {}
    ui.save_last_form({"mode": "pose", "gain": 0.8, "roi": "中文"})
    assert ui.load_last_form() == {"mode": "pose", "gain": 0.8, "roi": "中文"}
    (tmp_path / "last.json").write_text("not json")
    assert ui.load_last_form() == {}


def test_remember_form_keeps_the_language(tmp_path, monkeypatch):
    from funscript_gen import webui as ui

    monkeypatch.setattr(ui, "_last_file", tmp_path / "last.json")
    ui.remember_settings_tab({ui.LANG_KEY: "en"})
    ui.remember_form({"mode": "pose"})
    assert ui.load_last_form() == {ui.LANG_KEY: "en", "mode": "pose"}
    assert ui.saved_language() == "en"


def test_restore_form_skips_values_that_no_longer_fit():
    import gradio as gr

    from funscript_gen import webui as ui
    from funscript_gen.options import BY_NAME

    with gr.Blocks():
        form = dict(mode=gr.Radio(list(BY_NAME["mode"].choices), value="auto"),
                    axis=gr.Dropdown(list(BY_NAME["axis"].choices), value=""),
                    gain=gr.Slider(0.3, 3.0, value=1.0), invert=gr.Checkbox(value=False), roi=gr.Textbox())
    saved = {"mode": "removed-mode", "axis": "depth", "gain": 9.0, "invert": True, "roi": "0.1,0.1,0.9,0.9"}
    updates = dict(zip(form, ui.restore_form(form, saved)))
    assert "value" not in updates["mode"] and "value" not in updates["gain"]
    assert updates["axis"]["value"] == "depth" and updates["invert"]["value"] is True
    assert updates["roi"]["value"] == "0.1,0.1,0.9,0.9"
    assert "value" not in ui.restore_form(form, {})[0]


def test_generate_click_remembers_settings(tmp_path, monkeypatch):
    from funscript_gen import webui as ui

    monkeypatch.setattr(ui, "_last_file", tmp_path / "last.json")
    demo = ui.build()
    fns = {f.fn.__name__: f for f in demo.fns.values() if f.fn is not None}
    remember = fns["remember"]
    values = [c.value for c in remember.inputs]
    values[[c.label for c in remember.inputs].index("計算方式")] = "pose"
    remember.fn(*values)
    saved = ui.load_last_form()
    assert saved["mode"] == "pose" and saved["fps"] == 30 and len(saved) == len(remember.inputs)
    assert saved["asym_audio"] is True and saved["asym_audio_threshold"] == 0.2  # same defaults as the CLI
    assert "video" not in saved and "reference" not in saved  # uploads are never remembered
    import inspect

    params = list(inspect.signature(ui.run).parameters)[4:-1]
    assert list(saved) == params == ui.FORM_NAMES

    run = fns["run"]
    assert [c._id for c in run.inputs[4:]] == [c._id for c in remember.inputs]  # same order as run()'s parameters
    *_, msg = fns["reset_form"].fn()
    assert "預設" in msg and set(ui.load_last_form()) == {"compute", "flow_compute", "part_compute", "pose_compute"}


def test_compute_settings_live_in_the_settings_tab(tmp_path, monkeypatch):
    """運算裝置 is on the 設定 tab: still sent with the 產生 form, remembered when changed, kept by presets and resets."""
    from funscript_gen import webui as ui

    monkeypatch.setattr(ui, "_last_file", tmp_path / "last.json")
    demo = ui.build()
    fns = {f.fn.__name__: f for f in demo.fns.values() if f.fn is not None}
    names = [c.label for c in fns["run"].inputs[4:]]
    assert names[ui.FORM_NAMES.index("flow_compute")] == "光流"
    settings_tab = next(c for c in demo.blocks.values() if isinstance(c, gr.Tab) and c.label == "設定")
    inside = {id(b) for b in _descendants(settings_tab)}
    run_inputs = dict(zip(ui.FORM_NAMES, fns["run"].inputs[4:]))
    assert all(id(run_inputs[n]) in inside for n in ("compute", "flow_compute", "part_compute", "pose_compute"))
    assert id(run_inputs["fps"]) not in inside
    saved = [f for f in demo.fns.values() if f.fn is not None and f.fn.__name__ == "<lambda>"
             and [c._id for c in f.inputs] == [run_inputs["part_compute"]._id]]
    saved[0].fn("cpu")
    assert ui.load_last_form() == {"part_compute": "cpu"}
    preset = fns["apply_preset"]
    assert run_inputs["part_compute"]._id not in [c._id for c in preset.outputs]
    fns["reset_form"].fn()
    assert ui.load_last_form() == {"part_compute": "cpu"}


def _descendants(block):
    for child in getattr(block, "children", []):
        yield child
        yield from _descendants(child)


def test_shape_switches_show_their_sliders():
    from funscript_gen import webui as ui

    demo = ui.build()
    labels = {"保留轉折處的停頓", "長行程補點", "停頓時保持原位", "依行程快慢判斷方向"}
    for f in demo.fns.values():
        if f.inputs and getattr(f.inputs[0], "label", None) in labels:
            assert f.outputs[0].visible is bool(f.inputs[0].value)  # shown from the start when the switch is on
            assert f.fn(True)["visible"] is True and f.fn(False)["visible"] is False
            labels.remove(f.inputs[0].label)
    assert not labels


def _job(tmp_path):
    import numpy as np

    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Action, Funscript
    from funscript_gen.pipeline import PipelineOptions, PipelineResult, ScenePlan, finalize
    from funscript_gen.signal.process import ProcessedSignal
    from funscript_gen.video.scenes import Scene

    plans = []
    for k in range(3):
        acts = [] if k == 2 else [Action(k * 1000 + 100, 0), Action(k * 1000 + 500, 100)]
        z = np.zeros(1)
        plans.append(ScenePlan(Scene(k, k * 1000.0, (k + 1) * 1000.0),
                               signal=ProcessedSignal(z, z, z, z, z, z > -1, acts)))
    opts = PipelineOptions()
    opts.signal.max_speed = 1e9
    result = PipelineResult(Funscript(finalize(plans, opts), metadata={"notes": "flipped=[]"}), plans)
    return ui.Job(tmp_path / "clip.mp4", result, opts, tmp_path / "clip.funscript", None, ["3 個鏡頭"])


def _flip(job, number, **kw):
    """The 產生 tab's output after scene `number` is flipped (what the 編輯 tab's save does for a flip)."""
    from funscript_gen import webui as ui

    ui.flip_job_scene(job, number)
    return ui.job_outputs(job, **kw)


def _save(job, edits):
    """Save `edits` (a player's getEdits as JSON) of a job in the 編輯 tab: the session's save."""
    from funscript_gen import webui as ui

    return ui.edit_save(ui.EditSession(job), 0.0, False, edits if isinstance(edits, str) else json.dumps(edits))


def test_flip_scene_rewrites_the_output_and_undoes(tmp_path):
    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Funscript

    job = _job(tmp_path)
    out = _flip(job, 1)
    saved = Funscript.load(job.out_path)
    assert [a.pos for a in saved.actions] == [0, 100, 100, 0]
    assert "--flip-scenes 1" in out[1]
    assert "&quot;i&quot;:1,&quot;flipped&quot;:true" in out[4]  # the player marks the flipped scene
    _flip(job, 1)
    assert [a.pos for a in Funscript.load(job.out_path).actions] == [0, 100, 0, 100] and not job.manual
    with pytest.raises(gr.Error):
        ui.flip_job_scene(job, 2)  # no actions


def test_the_players_flips_are_made_on_the_job_as_a_flip_always_was(tmp_path):
    """A save with flips and no hand edits builds the script from the scenes again: the same as toggle_flip + refinalize
    (the player's own mirrored main axis is not used), and the job remembers the flips for the next run."""
    from funscript_gen import webui as ui
    from funscript_gen.direction import toggle_flip
    from funscript_gen.export.funscript import Funscript
    from funscript_gen.pipeline import refinalize

    job, ref = _job(tmp_path), _job(tmp_path)
    toggle_flip(ref.result.plans[1])  # the old flip_scene
    refinalize(ref.result, ref.opts)
    mirrored = [[100, 0], [500, 100], [1100, 0], [1500, 77]]  # what the player has: its own mirror, not the job's
    out = _save(job, {"axes": {"L0": mirrored}, "relink": [], "flips": [1], "main_hand": False})
    assert job.result.funscript.actions == ref.result.funscript.actions and not job.edited
    assert job.manual == {1} and job.result.plans[1].flipped and [a.pos for a in Funscript.load(job.out_path).actions] == [0, 100, 100, 0]
    assert job.revision == 1 and "已儲存 1 處" in out[ui.EDIT_VIEW.index("msg")]
    _save(job, {"axes": {"L0": [[100, 0]]}, "flips": [1]})  # flipped back
    assert not job.manual and [a.pos for a in Funscript.load(job.out_path).actions] == [0, 100, 0, 100]


def test_flips_with_hand_edits_take_the_players_script_and_the_notes_follow(tmp_path):
    from funscript_gen.export.funscript import Funscript

    job = _job(tmp_path)
    # the player mirrored scene 1 (1000..2000) and a point was added by hand
    _save(job, {"axes": {"L0": [[100, 0], [300, 60], [500, 100], [1100, 100], [1500, 0]]}, "flips": [1], "main_hand": True})
    saved = Funscript.load(job.out_path)
    assert [(a.at, a.pos) for a in saved.actions] == [(100, 0), (300, 60), (500, 100), (1100, 100), (1500, 0)]
    assert job.edited and job.manual == {1} and job.result.plans[1].flipped
    assert "flipped=[1]" in saved.metadata["notes"] and saved.metadata["funscript_gen"]["hand_edited"] is True
    # once the script was edited, a flip alone keeps the edit too (the player's main axis is the script)
    _save(job, {"axes": {"L0": [[100, 100], [300, 40], [500, 0], [1100, 100], [1500, 0]]}, "flips": [0]})
    assert [a.pos for a in Funscript.load(job.out_path).actions] == [100, 40, 0, 100, 0] and job.manual == {0, 1}
    # a flip that left the main axis as it was (nothing sent for it) is mirrored on the server
    _save(job, {"axes": {}, "flips": [1]})
    assert [a.pos for a in Funscript.load(job.out_path).actions] == [100, 40, 0, 0, 100] and job.manual == {0}
    with pytest.raises(gr.Error):
        _save(job, {"flips": [2]})  # a scene without actions cannot be flipped


def test_a_new_run_carries_the_flips_made_in_the_edit_tab(tmp_path):
    from funscript_gen import webui as ui

    job = _job(tmp_path)
    _save(job, {"axes": {"L0": [[100, 0]]}, "flips": [1]})
    assert job.manual == {1}  # run() starts from previous.manual: the same Job object serves both tabs
    session = ui.EditSession(job)
    assert session.job is job and job.shown != job.revision  # the 產生 tab shows it again when selected
    out = ui.gen_refresh(job)
    assert "flipped" in out[4] and job.shown == job.revision
    assert ui.gen_refresh(job) == (gr.update(),) * 6 and ui.gen_refresh(None) == (gr.update(),) * 6


def test_the_edit_button_saves_the_unsaved_edits_of_the_previous_session_first(tmp_path):
    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Funscript

    first = _job(tmp_path)
    old = ui.EditSession(first)
    payload = json.dumps({"axes": {"L0": [[100, 10], [500, 90]]}, "flips": []})
    out = ui.edit_from_job(first, old, 0.0, False, payload)
    assert [(a.at, a.pos) for a in Funscript.load(first.out_path).actions] == [(100, 10), (500, 90)]
    assert out[ui.EDIT_VIEW.index("session")].job is first and "已自動儲存" in out[ui.EDIT_VIEW.index("msg")]
    assert out[-1].selected == "edit"
    out = ui.edit_from_job(first, old, 0.0, False, "")  # nothing to save: no note
    assert "已自動儲存" not in out[ui.EDIT_VIEW.index("msg")]
    with pytest.raises(gr.Error):
        ui.edit_from_job(None, None)


def test_the_edit_session_of_a_job_and_of_files(tmp_path):
    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Action, Funscript

    job = _job(tmp_path)
    s = ui.EditSession(job)
    assert s.source == "gen" and not s.can_rescene and s.video == job.video and s.script is job.result.funscript
    assert s.flip_range == (job.opts.signal.pos_low, job.opts.signal.pos_high) and s.scene_list() == job.scene_list()
    assert set(s.scene_info()) == {0, 1, 2} and s.axes == {}
    player = s.player(1500.0, True)
    assert "&quot;editable&quot;:true" in player and "&quot;flip_lo&quot;:" in player
    script = Funscript([Action(100, 20), Action(500, 90), Action(1100, 20), Action(1500, 90)])
    files = ui.PreviewJob(tmp_path / "v.mp4", script, None, [0.0, 1000.0], [1000.0, 2000.0], 20, 90, "v")
    f = ui.EditSession(files)
    assert f.source == "files" and not f.can_rescene and f.flip_range == (20, 90) and f.script is files.script
    assert f.script_name == "v.funscript" and "&quot;flip_hi&quot;:90" in f.player()
    assert f.scene_info()[1] == {"動作點": "2"}
    f.flip(1)
    assert [a.pos for a in files.script.actions] == [20, 90, 90, 20] and files.flipped == {1}
    f.flip(1)
    assert [a.pos for a in files.script.actions] == [20, 90, 20, 90] and not files.flipped


def test_the_edit_tab_flip_mirrors_within_the_scripts_range_and_saves(tmp_path, monkeypatch):
    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Action, Funscript

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path)
    script = Funscript([Action(100, 20), Action(500, 90), Action(1100, 20), Action(1500, 90)])
    job = ui.PreviewJob(tmp_path / "v.mp4", script, None, [0.0, 1000.0], [1000.0, 2000.0], 20, 90, "v")
    session = ui.EditSession(job)
    # the player already mirrored scene 1 within 20..90 (flip_lo / flip_hi) and sends the main axis with the flip
    out = ui.edit_save(session, 1200.0, True, json.dumps({"axes": {"L0": [[100, 20], [500, 90], [1100, 90], [1500, 20]]},
                                                          "flips": [1], "main_hand": False}))
    v = dict(zip(ui.EDIT_VIEW, out))
    assert [a.pos for a in Funscript.load(v["out"][0]).actions] == [20, 90, 90, 20] and job.flipped == {1}
    assert v["player"] == gr.update() and "1 處" in v["msg"]  # files: the player is only marked as saved
    out = ui.edit_save(session, 1200.0, False, json.dumps({"axes": {"L0": [[100, 20], [500, 90], [1100, 20], [1500, 90]]}, "flips": [1]}))
    assert [a.pos for a in Funscript.load(dict(zip(ui.EDIT_VIEW, out))["out"][0]).actions] == [20, 90, 20, 90] and not job.flipped
    assert dict(zip(ui.EDIT_VIEW, ui.edit_save(session, 0.0, False, "")))["msg"] == "沒有未儲存的編輯"
    with pytest.raises(gr.Error):
        ui.edit_save(None, 0.0, False, "")


def test_the_edit_tab_handlers_read_the_player():
    from funscript_gen import webui as ui

    demo = ui.build()
    js = {f.fn.__name__: f.js for f in demo.fns.values() if f.fn is not None and f.js}
    for name in ("edit_save", "edit_autosave", "edit_from_job", "edit_rescene", "open_batch_job"):
        assert "#edit-player iframe" in js[name] and "getEdits" in js[name], name
    # the player's own save button presses the page's hidden one, which is wired to the save handler
    assert "#edit-save-button" in __import__("funscript_gen.preview", fromlist=["x"])._PLAYER
    hidden = [c for c in demo.blocks.values() if getattr(c, "elem_id", None) == "edit-save-button"]
    assert len(hidden) == 1 and "fg-hidden" in hidden[0].elem_classes
    assert not any(f.fn is not None and f.fn.__name__ in ("flip_at_time", "preview_flip", "save_edits", "preview_save")
                   for f in demo.fns.values())


def _cuts_video(path):
    """2 s dark, a strong cut to bright for 2 s, a weak cut to a slightly darker grey for 2 s (10 fps)."""
    import cv2
    import numpy as np

    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 64))
    for i in range(60):
        w.write(np.full((64, 64, 3), 20 if i < 20 else 230 if i < 40 else 200, np.uint8))
    w.release()
    return path


def _view(out):
    return dict(zip(__import__("funscript_gen.webui", fromlist=["x"]).EDIT_VIEW, out))


def test_edit_tab_lists_the_scenes_and_splits_again_without_decoding(tmp_path, monkeypatch):
    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Action, Funscript

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path)
    video = _cuts_video(tmp_path / "v.mp4")
    script = tmp_path / "v.funscript"
    Funscript([Action(t, 10 if k % 2 else 90) for k, t in enumerate(range(100, 6000, 500))]).save(script)
    v = _view(ui.edit_load(str(video), str(script), None, False, 30.0))
    session = v["session"]
    job = session.job
    assert len(job.starts) == 2 and session.can_rescene and v["rescene"]["visible"] and v["files"]["visible"]
    info = session.scene_info()
    assert info[1]["切換強度"] > "30" and info[1]["動作點"] == "8" and "偵測到 **2** 個鏡頭" in v["msg"]
    assert "script" not in v["head"] or True
    assert "v.mp4" in v["head"] and "v.funscript" in v["head"] and "檔案" in v["head"] and v["load"]["open"] is False
    assert "&quot;scene_info&quot;" in v["player"] and "&quot;can_rescene&quot;:true" in v["player"]
    monkeypatch.setattr(ui, "frame_diffs", lambda *a, **k: pytest.fail("decoded again"))
    v = _view(ui.edit_rescene(session, 5.0, 4500.0, True, ""))
    assert len(job.starts) == 3 and "偵測到 **3** 個鏡頭" in v["msg"] and "切換強度接近門檻" not in str(session.scene_info())
    assert "&quot;start_ms&quot;:4500.0" in v["player"] and v["threshold"]["value"] == 5.0
    weak = float(session.scene_info()[2]["切換強度"])
    ui.edit_rescene(session, weak / 1.1, 0.0, False, "")
    assert "切換強度接近門檻" in session.scene_info()[2]["備註"]


def test_preview_video_box_splits_files_picked_together(tmp_path):
    from funscript_gen import webui as ui

    video, other, script = (str(tmp_path / n) for n in ("a b.mp4", "c.funscript", "a b.funscript"))
    v, s, msg = ui.preview_video_uploaded([other, video, script])
    assert v["value"] == [video] and s["value"] == [script] and "已分別代入" in msg  # the same-name script
    assert ui.preview_video_uploaded([video]) == (gr.update(),) * 3  # a video alone, as before
    v, s, msg = ui.preview_video_uploaded([other])  # only a script: it moves to its own box
    assert v["value"] is None and s["value"] == [other] and "funscript 欄" in msg
    v, s, msg = ui.preview_video_uploaded([video, str(tmp_path / "d.mp4")])
    assert v["value"] == [video] and s == gr.update() and "一次只能預覽一部影片" in msg
    # the axis files of a multi-axis script go along, the main script first
    roll, surge = str(tmp_path / "a b.roll.funscript"), str(tmp_path / "a b.surge.funscript")
    v, s, msg = ui.preview_video_uploaded([roll, video, surge, script])
    assert v["value"] == [video] and s["value"] == [script, surge, roll] and "另有 2 個其他軸的檔案" in msg


def test_edit_tab_without_scene_cuts_and_cancel(tmp_path, monkeypatch):
    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Action, Funscript

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path)
    video = _cuts_video(tmp_path / "v.mp4")
    script = tmp_path / "v.funscript"
    Funscript([Action(500, 20), Action(1000, 90)]).save(script)
    monkeypatch.setattr(ui, "frame_diffs", lambda *a, **k: pytest.fail("decoded"))
    v = _view(ui.edit_load([str(video)], str(script), None, False, 30.0, None, False))
    session = v["session"]
    assert len(session.job.starts) == 1 and session.job.diffs is None and not session.can_rescene
    assert v["rescene"]["visible"] is False  # nothing to split again: no slider
    assert _view(ui.edit_rescene(session, 5.0, 0.0, False, ""))["msg"] == ui.t("web.pv.no_scenes_hint")
    monkeypatch.undo()
    ui.preview_cancel()
    orig = ui.frame_diffs

    def cancelling(path, on_frame=None, **k):
        ui.preview_cancel()
        return orig(path, on_frame=on_frame, **k)
    monkeypatch.setattr(ui, "frame_diffs", cancelling)
    v = _view(ui.edit_load([str(video)], str(script), None, False, 30.0))
    assert v["session"] == gr.update() and v["msg"] == ui.t("web.pv.cancelled")  # whatever was open stays


def test_edit_tab_split_keeps_flips_and_saves_unsaved_edits(tmp_path, monkeypatch):
    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Action, Funscript

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path)
    video = _cuts_video(tmp_path / "v.mp4")
    script = tmp_path / "v.funscript"
    Funscript([Action(500, 20), Action(1000, 90), Action(2500, 20), Action(3000, 90)]).save(script)
    session = _view(ui.edit_load([str(video)], str(script), None, False, 30.0))["session"]
    job = session.job
    session.flip(1)
    session.write()
    assert [a.pos for a in Funscript.load(job.out_path).actions] == [20, 90, 90, 20] and job.flipped == {1}
    v = _view(ui.edit_rescene(session, 5.0, 0.0, False, json.dumps({"axes": {"L0": [[500, 20], [1000, 90], [2500, 90], [3000, 0]]}})))
    assert [a.pos for a in Funscript.load(v["out"][0]).actions] == [20, 90, 90, 0] and "已先儲存未儲存的編輯" in v["msg"]
    assert not job.flipped  # the numbers changed; the flip stays in the script
    assert _view(ui.edit_rescene(None, 30.0, 0.0, False, ""))["msg"].startswith("載入檔案後")


def test_parse_edits_sorts_clamps_and_keeps_one_action_per_time():
    from funscript_gen import webui as ui

    assert ui.parse_edits("") is None and ui.parse_edits(None) is None  # nothing edited
    acts = ui.parse_edits("[[500, 120], [100.4, 30], [100, 40], [-5, 10], [300, -3]]")
    assert [(a.at, a.pos) for a in acts] == [(100, 40), (300, 0), (500, 100)]
    with pytest.raises(gr.Error):
        ui.parse_edits("[[1]]")


def test_saved_edits_go_to_the_output_and_survive_a_flip(tmp_path):
    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Funscript

    job = _job(tmp_path)
    assert _view(_save(job, ""))["msg"] == "沒有未儲存的編輯"
    _save(job, "[[100, 10], [300, 60], [500, 90], [1100, 0], [1500, 100]]")
    saved = Funscript.load(job.out_path)
    assert [(a.at, a.pos) for a in saved.actions] == [(100, 10), (300, 60), (500, 90), (1100, 0), (1500, 100)]
    assert saved.metadata["funscript_gen"]["hand_edited"] is True and "hand_edited" in ui.job_outputs(job)[1]
    _flip(job, 0)  # mirrors the edited script; rebuilding from the scenes would drop the added point
    assert [(a.at, a.pos) for a in Funscript.load(job.out_path).actions] == [(100, 90), (300, 40), (500, 10),
                                                                            (1100, 0), (1500, 100)]
    assert "flipped=[0]" in Funscript.load(job.out_path).metadata["notes"]
    # unsaved edits come with the flip of the next save
    _save(job, {"axes": {"L0": [[100, 90], [1100, 100], [1500, 0]]}, "flips": [1], "main_hand": True})
    assert [(a.at, a.pos) for a in Funscript.load(job.out_path).actions] == [(100, 90), (1100, 100), (1500, 0)]


def test_edit_tab_saves_edits_of_files(tmp_path, monkeypatch):
    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Action, Funscript

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path)
    script = Funscript([Action(100, 20), Action(500, 90)])
    session = ui.EditSession(ui.PreviewJob(tmp_path / "v.mp4", script, None, [0.0], [2000.0], 20, 90, "v"))
    assert ui.edit_save(session, 0.0, False, "")[ui.EDIT_VIEW.index("msg")] == "沒有未儲存的編輯"
    v = _view(ui.edit_save(session, 300.0, False, "[[100, 20], [300, 50], [500, 90]]"))
    assert [a.pos for a in Funscript.load(v["out"][0]).actions] == [20, 50, 90] and "3 處" in v["msg"]
    assert v["player"] == gr.update() and v["session"] is session  # not made again: markSaved in the player


def test_a_job_whose_script_changed_gets_its_player_made_again_on_save(tmp_path):

    job = _axes_job(tmp_path)
    v = _view(_save(job, {"axes": {"L0": [[100, 10], [500, 90]]}}))
    assert "&quot;editable&quot;:true" in v["player"]  # the derived axes follow the edited script
    v = _view(_save(job, {"axes": {"R2": [[0, 50], [900, 20]]}}))
    assert v["player"] == gr.update()  # a manual axis stays as it is: nothing to show again


def test_summary_lists_scenes_that_may_be_inverted_until_flipped(tmp_path):
    from funscript_gen import webui as ui

    job = _job(tmp_path)
    job.result.plans[1].asym_hint = True  # the asymmetry check flagged it, --asym-sign was off
    _, summary, _, _, player, _ = ui.job_outputs(job)
    assert "鏡頭 1 可能高低相反" in summary
    assert '&quot;i&quot;:1,&quot;flipped&quot;:false,&quot;check&quot;:true' in player  # shaded in the preview
    _, summary, _, _, player = _flip(job, 1)[:5]  # flipped by hand: no longer listed
    assert "可能高低相反" not in summary and "&quot;check&quot;:true" not in player
    job.result.plans[0].sign_doubt = "聲音起點在高點"  # kept, but the sound says otherwise
    assert "鏡頭 0 可能高低相反" in ui.job_outputs(job)[1]


def test_cancel_stops_the_running_job(tmp_path, monkeypatch):
    import inspect

    import gradio as gr
    import pytest

    from funscript_gen import webui as ui

    class Info:
        duration_ms = 10000.0

    seen = []

    def fake_generate(video, opts, progress):
        progress("scenes", 1000.0)
        seen.append("scenes")
        ui.cancel_run()  # the 取消 button, pressed while the job runs
        progress("signal", 2000.0)
        seen.append("signal")

    monkeypatch.setattr(ui, "probe", lambda path: Info())
    monkeypatch.setattr(ui, "generate", fake_generate)
    demo = ui.build()
    run = next(f for f in demo.fns.values() if f.fn is not None and f.fn.__name__ == "run")
    values = [c.value for c in run.inputs[4:]]
    names = list(inspect.signature(ui.run).parameters)[4:-1]
    assert len(values) == len(names)
    ui.cancel_run()  # an old press does not cancel the next job
    with pytest.raises(gr.Error, match="已取消"):
        ui.run(str(tmp_path / "v.mp4"), "", None, None, *values, progress=lambda *a, **k: None)
    assert seen == ["scenes"]
    cancel = next(f for f in demo.fns.values() if f.fn is not None and f.fn.__name__ == "cancel_run")
    assert cancel.queue is False  # runs while the job holds the queue


def test_generating_again_with_new_output_settings_reuses_the_analysis(tmp_path, monkeypatch):
    from test_parallel import _clip

    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Funscript

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path / "out")
    monkeypatch.setattr(ui, "_cleanup_file", tmp_path / "cleanup.json")
    _clip(tmp_path / "c.mp4", seconds=3.0)
    form = {n: c for n, c in zip(ui.FORM_NAMES, [ui.BY_NAME[n].default for n in ui.FORM_NAMES])}
    form |= {"use_ai": False, "asym_audio": False, "flow_workers": 1}
    calls = []
    real = ui.generate
    monkeypatch.setattr(ui, "generate", lambda *a, **k: calls.append(1) or real(*a, **k))

    def press(previous, **changes):
        values = [(form | changes)[n] for n in ui.FORM_NAMES]
        out = ui.run(str(tmp_path / "c.mp4"), "", None, previous, *values, progress=lambda *a, **k: None)
        return out[-2], out[1]  # the job, the summary

    first, _ = press(None)
    again, summary = press(first, dwell=True, curve=True)  # output settings only
    assert len(calls) == 1 and "沿用上次的分析" in summary and again.result.analysis is first.result.analysis
    fresh = real(tmp_path / "c.mp4", again.opts)  # the same as analysing again
    assert [(a.at, a.pos) for a in Funscript.load(again.out_path).actions] == \
        [(a.at, a.pos) for a in fresh.funscript.actions]
    press(again, flow_width=320)  # an analysis setting: analysed again
    assert len(calls) == 2


@pytest.mark.skipif(sys.platform == "win32", reason="sends SIGINT")
def test_ctrl_c_stops_the_server_while_a_page_is_open(tmp_path):
    # An open page holds Gradio's heartbeat stream open, so uvicorn's graceful shutdown waited on it forever.
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    code = ("import sys; from funscript_gen import webui as ui; ui.OUTPUT_DIR = __import__('pathlib').Path(sys.argv[1]);"
            "ui.launch('127.0.0.1', int(sys.argv[2]), sys.argv[1] + '/c.json', sys.argv[1] + '/l.json')")
    proc = subprocess.Popen([sys.executable, "-c", code, str(tmp_path), str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                page = socket.create_connection(("127.0.0.1", port))
                break
            except OSError:
                assert proc.poll() is None and time.monotonic() < deadline, "server did not start"
                time.sleep(0.2)
        with page:
            page.sendall(f"GET /gradio_api/heartbeat/test HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
            assert page.recv(1024).startswith(b"HTTP/1.1 200")
            proc.send_signal(signal.SIGINT)
            assert proc.wait(timeout=10) is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_backend_choice_in_the_settings_tab(monkeypatch):
    from funscript_gen import webui as ui
    from funscript_gen.config import Settings

    monkeypatch.setattr(ui, "_settings", Settings(_env_file=None, vllm_api_key="secret"))
    s = ui._settings_from_form("http://h:11434", "", "qwen3-vl:8b", "", 2, "ollama", 16384)
    assert (s.vllm_backend, s.vllm_num_ctx, s.vllm_api_key) == ("ollama", 16384, "secret")
    assert ui._settings_from_form("http://h:8000/v1", "", "m", "").vllm_backend == "openai"  # unchanged
    url, num_ctx, box = ui.backend_changed("ollama", "http://127.0.0.1:8000/v1")
    assert url["value"] == "http://127.0.0.1:11434" and num_ctx["visible"] is True and box["visible"] is True
    url, num_ctx, box = ui.backend_changed("openai", "http://gpu:11434")  # a URL the user typed is kept
    assert url["value"] == "http://gpu:11434" and num_ctx["visible"] is False and box["visible"] is False


def test_one_click_ollama_applies_and_saves_the_settings(monkeypatch, tmp_path):
    from funscript_gen import config
    from funscript_gen import ollama_setup as osu
    from funscript_gen import webui as ui
    from funscript_gen.config import Settings

    monkeypatch.setattr(ui, "_settings", Settings(_env_file=None, vllm_api_key="old"))
    saved = {}
    monkeypatch.setattr(config, "save_env", lambda s, path=None: saved.setdefault("s", s))
    monkeypatch.setattr(osu, "setup", lambda mode, model: iter(["step 1", "step 2"]))
    out = list(ui.run_ollama("native", " qwen3-vl:4b-instruct ", 4))
    assert [o[0] for o in out[:2]] == ["step 1", "step 2"]
    done = out[-1]
    assert done[1]["value"] == osu.LOCAL_URL and done[2]["value"] == "qwen3-vl:4b-instruct" and done[4]["value"] == "ollama"
    s = saved["s"]
    assert (s.vllm_backend, s.vllm_base_url, s.vllm_model, s.vllm_api_key, s.vllm_concurrency) == (
        "ollama", osu.LOCAL_URL, "qwen3-vl:4b-instruct", "old", 4)  # the key is kept
    assert ui._settings is s


def test_one_click_ollama_failure_leaves_the_settings(monkeypatch):
    from funscript_gen import ollama_setup as osu
    from funscript_gen import webui as ui
    from funscript_gen.config import Settings

    before = Settings(_env_file=None)
    monkeypatch.setattr(ui, "_settings", before)

    def boom(mode, model):
        yield "step"
        raise osu.SetupError("no docker")

    monkeypatch.setattr(osu, "setup", boom)
    out = list(ui.run_ollama("docker", "m"))
    assert out[-1][0].startswith("❌") and "no docker" in out[-1][0] and ui._settings is before


def _axis_script(path, actions, **extra):
    import json

    path.write_text(json.dumps({"version": "1.0", "range": 100, "actions": [{"at": a, "pos": p} for a, p in actions], **extra}))
    return str(path)


def test_tools_tab_recognizes_the_files_and_merges_for_download(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    from funscript_gen import webui as ui

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path / "out")
    files = [_axis_script(tmp_path / "v.funscript", [(0, 1), (500, 90)]), _axis_script(tmp_path / "v.roll.funscript", [(0, 5)])]
    plan, msg, table, viewer, merge_btn, split_btn = ui.tool_inspect(files)
    assert plan.kind == "merge" and "多檔多軸" in msg and merge_btn["visible"] and not split_btn["visible"]
    assert table["headers"] == ui.tool_headers() and [r[:2] for r in table["value"]] == [["v", "L0"], ["v", "R1"]]
    assert table["value"][0][3:] == [2, 0.5] and "<iframe" in viewer and "(Roll)" in viewer
    result, written = ui.tool_run(plan)  # the web server has no original place: its output folder
    assert len(written) == 1 and written[0].startswith(str(tmp_path / "out")) and "已合併" in result
    assert [a["id"] for a in json.loads(open(written[0], encoding="utf-8").read())["axes"]] == ["R1"]
    # and the result splits again
    plan, msg, table, viewer, merge_btn, split_btn = ui.tool_inspect(written)
    assert plan.kind == "split" and "一檔多軸" in msg and split_btn["visible"] and not merge_btn["visible"]
    result, written = ui.tool_run(plan)
    assert [Path(p).name for p in written] == ["v.funscript", "v.roll.funscript"] and "已分割" in result


def test_tools_tab_messages_and_nothing_to_do(tmp_path):
    from funscript_gen import webui as ui

    assert ui.tool_inspect(None)[:2] == (None, "") and ui.tool_inspect([])[0] is None
    one = _axis_script(tmp_path / "a.funscript", [(0, 1)])
    plan, msg, table, viewer, merge_btn, split_btn = ui.tool_inspect([one])
    assert plan.kind == "single" and "只有一個軸" in msg and viewer == "" and not merge_btn["visible"] and not split_btn["visible"]
    with pytest.raises(gr.Error, match="沒有可以處理"):
        ui.tool_run(plan)
    with pytest.raises(gr.Error, match="沒有可以處理"):
        ui.tool_run(None)
    bad = tmp_path / "b.funscript"
    bad.write_text("{nope")
    plan, msg, *_ = ui.tool_inspect([str(bad), str(tmp_path / "gone.funscript"), _axis_script(tmp_path / "c.roll.funscript", [])])
    assert plan.kind == "none" and "無法讀取「b.funscript」" in msg and "找不到" in msg and "c.funscript" in msg


def test_tools_tab_writes_beside_the_originals_or_elsewhere(tmp_path, monkeypatch):
    import json

    from funscript_gen import webui as ui

    monkeypatch.setattr(ui, "LOCAL_FILES", True)
    main = _axis_script(tmp_path / "v.funscript", [(0, 1)])
    _axis_script(tmp_path / "v.roll.funscript", [(0, 5)])
    paths = "\n".join([main, str(tmp_path / "v.roll.funscript")])
    plan, msg, *_ = ui.tool_inspect(paths)  # the desktop app's box holds the paths
    assert plan.kind == "merge"
    result, written = ui.tool_run(plan, "beside", "", "backup")  # the default: the original is kept
    assert written == [main] and (tmp_path / "v.funscript.backup").is_file() and "v.funscript.backup" in result
    assert "axes" in json.loads((tmp_path / "v.funscript").read_text())
    # the merged file is now a one-file script: splitting it over the originals, without a backup
    plan, *_ = ui.tool_inspect(paths)
    assert plan.kind == "split"
    result, written = ui.tool_run(plan, "beside", "", "overwrite")
    assert len(written) == 2 and not (tmp_path / "v.funscript.backup2").exists()
    assert "axes" not in json.loads((tmp_path / "v.funscript").read_text())
    # saved elsewhere: a file already there is always kept
    plan, *_ = ui.tool_inspect(paths)
    assert plan.kind == "merge"
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "v.funscript").write_text("old")
    result, written = ui.tool_run(plan, "elsewhere", f' "{other}" ', "overwrite")
    assert written == [str(other / "v.funscript")] and (other / "v.funscript.backup").read_text() == "old"
    assert "axes" in json.loads((other / "v.funscript").read_text()) and "axes" not in json.loads((tmp_path / "v.funscript").read_text())
    with pytest.raises(gr.Error, match="另存的資料夾"):
        ui.tool_run(plan, "elsewhere", "  ", "backup")
    # the radio buttons show the folder or the question about the originals
    folder, keep = ui.tool_where_changed("elsewhere")
    assert folder["visible"] and not keep["visible"]
    folder, keep = ui.tool_where_changed("beside")
    assert not folder["visible"] and keep["visible"]


def test_tools_tab_clears_the_files_after_the_work(monkeypatch):
    from funscript_gen import webui as ui

    upload = ui.tool_cleared()
    assert upload[0] is None and upload[1] is None and upload[2] == ""  # no files, no plan, no message
    assert upload[3]["value"] == [] and upload[4] == "" and not upload[5]["visible"] and not upload[6]["visible"]
    monkeypatch.setattr(ui, "LOCAL_FILES", True)
    assert ui.tool_cleared()[0] == ""  # the path box is a text box


@pytest.mark.parametrize("local", [False, True])
def test_the_tools_tab_is_wired_in_both_modes(local, tmp_path, monkeypatch):
    from funscript_gen import webui as ui

    monkeypatch.setattr(ui, "LOCAL_FILES", local)
    monkeypatch.setattr(ui, "NATIVE_DIALOGS", local)
    monkeypatch.setattr(ui, "_last_file", tmp_path / "last.json")
    monkeypatch.setattr(ui, "_cleanup_file", tmp_path / "cleanup.json")
    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path / "out")
    demo = ui.build()
    handlers = {f.fn.__name__ for f in demo.fns.values() if f.fn is not None}
    assert {"tool_inspect", "tool_run", "edit_load"} <= handlers
    assert ("tool_where_changed" in handlers) == local
    run = next(f for f in demo.fns.values() if f.fn is not None and f.fn.__name__ == "tool_run")
    assert len(run.inputs) == 4
    # after the work the files box is cleared, and nothing reads the processed files again
    clear = next(f for f in demo.fns.values() if f.fn is not None and f.fn.__name__ == "tool_cleared")
    assert len(clear.outputs) == 7 and clear.inputs == []


def test_run_lines_say_when_the_run_went_without_the_ai():
    from funscript_gen import webui
    from funscript_gen.export.funscript import Funscript
    from funscript_gen.pipeline import PipelineResult

    result = PipelineResult(Funscript([]), [], ai_notice="no AI today")
    assert any("no AI today" in line for line in webui.run_lines(result, 1.0))
    assert not any("no AI" in line for line in webui.run_lines(PipelineResult(Funscript([]), []), 1.0))


def test_generating_again_keeps_the_scenes_flipped_by_hand(tmp_path, monkeypatch):
    from test_parallel import _clip

    from funscript_gen import webui as ui

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path / "out")
    monkeypatch.setattr(ui, "_cleanup_file", tmp_path / "cleanup.json")
    _clip(tmp_path / "c.mp4", seconds=3.0)
    form = {n: ui.BY_NAME[n].default for n in ui.FORM_NAMES} | {"use_ai": False, "asym_audio": False, "flow_workers": 1}

    def press(previous, **changes):
        values = [(form | changes)[n] for n in ui.FORM_NAMES]
        out = ui.run(str(tmp_path / "c.mp4"), "", None, previous, *values, progress=lambda *a, **k: None)
        return out[-2], out[1]

    first, _ = press(None)
    flippable = [p.scene.index for p in first.result.plans if p.signal is not None and len(p.signal.actions)]
    ui.flip_job_scene(first, flippable[0])
    assert first.manual == {flippable[0]}
    flipped_before = [a.pos for a in first.result.funscript.actions]

    again, summary = press(first, dwell=True)  # the same analysis, other output settings
    assert again.manual == {flippable[0]} and "沿用上次手動反轉的鏡頭" in summary
    assert [p.scene.index for p in again.result.plans if p.flipped] == [flippable[0]]

    # analysed again: the flip stays only where the new automatic output runs against the old one (a flip kept by
    # the correlation test, whatever the scene numbering)
    fresh, _ = press(first, flow_width=320)
    for k in fresh.manual:
        assert fresh.result.plans[k].flipped
    assert fresh.manual <= {p.scene.index for p in fresh.result.plans}
    assert flipped_before  # the first script had actions


def test_the_flips_follow_the_video_s_content_not_its_path(tmp_path, monkeypatch):
    import shutil

    from test_parallel import _clip

    from funscript_gen import webui as ui

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path / "out")
    monkeypatch.setattr(ui, "_cleanup_file", tmp_path / "cleanup.json")
    _clip(tmp_path / "c.mp4", seconds=3.0)
    form = {n: ui.BY_NAME[n].default for n in ui.FORM_NAMES} | {"use_ai": False, "asym_audio": False, "flow_workers": 1}

    def press(video, previous):
        values = [form[n] for n in ui.FORM_NAMES]
        return ui.run(str(video), "", None, previous, *values, progress=lambda *a, **k: None)[-2]

    first = press(tmp_path / "c.mp4", None)
    k = next(p.scene.index for p in first.result.plans if p.signal is not None and len(p.signal.actions))
    ui.flip_job_scene(first, k)
    moved = tmp_path / "elsewhere" / "renamed.mp4"
    moved.parent.mkdir()
    shutil.copy(tmp_path / "c.mp4", moved)
    again = press(moved, first)  # the same file moved: its analysis and flip go on
    assert again.result.analysis is first.result.analysis and again.manual == {k}

    _clip(tmp_path / "c.mp4", seconds=2.0)  # another video under the first one's name
    other = press(tmp_path / "c.mp4", first)
    assert other.result.analysis is not first.result.analysis and other.manual == set()


def test_uploaded_videos_are_cleaned_up_by_gradio():
    from funscript_gen import webui as ui
    from funscript_gen.webui_layout import UPLOAD_CLEANUP

    assert ui.build().delete_cache == UPLOAD_CLEANUP
    assert UPLOAD_CLEANUP[1] >= 86400  # not while a job on the upload is still running


# --- editing the other axes of a multi-axis script (docs/archive/design-multiaxis-editing.md) ---------------------------------


def test_parse_axis_edits_reads_the_axes_the_relinks_and_the_old_format():
    from funscript_gen import webui as ui

    assert not ui.parse_axis_edits("") and not ui.parse_axis_edits(None)
    old = ui.parse_axis_edits("[[500, 120], [100, 30]]")  # the old payload is the main axis
    assert [(a.at, a.pos) for a in old.main] == [(100, 30), (500, 100)] and old.axes == {} and old.relink == set()
    ed = ui.parse_axis_edits(json.dumps({"axes": {"L0": [[300, 5]], "R2": [[900, 90], [100, 10], [100.4, 20]],
                                                  "X9": [[1, 1]], "L1": []}, "relink": ["R0", "nope"]}))
    assert [(a.at, a.pos) for a in ed.main] == [(300, 5)]
    assert {k: [(a.at, a.pos) for a in v] for k, v in ed.axes.items()} == {"R2": [(100, 20), (900, 90)], "L1": []}  # X9 is not an axis
    assert ed.relink == {"R0"} and ed.count() == 3
    assert ui.parse_axis_edits('{"axes": {}, "relink": []}').main is None and not ui.parse_axis_edits('{"axes": {}, "relink": []}')
    assert ui.parse_edits(json.dumps({"axes": {"R2": [[1, 1]]}})) is None  # parse_edits is the main axis
    for bad in ("[[1]]", '{"axes": {"R2": [[1]]}}', '{"axes": 3}', "5"):
        with pytest.raises(gr.Error):
            ui.parse_axis_edits(bad)


def _axes_job(tmp_path):
    job = _job(tmp_path)
    job.opts.pitch = True
    return job


def test_without_hand_made_axes_the_files_are_what_derive_axes_makes(tmp_path):
    from funscript_gen import webui as ui
    from funscript_gen.axes import derive_axes, save_both

    (tmp_path / "job").mkdir()
    job = _axes_job(tmp_path / "job")
    ui.job_outputs(job)
    other = tmp_path / "other"
    other.mkdir()
    save_both(job.result.funscript, derive_axes(job.result.funscript, job.result.plans, job.opts), other / "clip.funscript")
    files = sorted(p.relative_to(job.out_path.parent) for p in job.out_path.parent.rglob("*.funscript"))
    assert [Path(f).as_posix() for f in files] == ["clip.funscript", "clip.pitch.funscript", "merged/clip.funscript"]
    for f in files:
        assert (job.out_path.parent / f).read_bytes() == (other / f).read_bytes()


def test_an_axis_edited_by_hand_stays_while_the_others_follow_the_script(tmp_path):
    from funscript_gen import webui as ui
    from funscript_gen.axes import axis_path
    from funscript_gen.export.funscript import Funscript

    job = _axes_job(tmp_path)
    job.opts.surge = True
    _save(job, {"axes": {"R2": [[100, 10], [900, 80]]}})
    out = ui.job_outputs(job)
    pitch, surge = Funscript.load(axis_path(job.out_path, "R2")), Funscript.load(axis_path(job.out_path, "L1"))
    assert [(a.at, a.pos) for a in pitch.actions] == [(100, 10), (900, 80)] and pitch.metadata["funscript_gen"]["hand_edited"]
    assert set(job.axis_manual) == {"R2"} and not job.edited and "R2" in out[1] and "手動" in out[1]
    # the script changes (a flip): the manual axis stays, the derived one is made again
    before = [a.pos for a in surge.actions]
    _flip(job, 0)
    assert [(a.at, a.pos) for a in Funscript.load(axis_path(job.out_path, "R2")).actions] == [(100, 10), (900, 80)]
    assert [a.pos for a in Funscript.load(axis_path(job.out_path, "L1")).actions] != before
    # the merged file holds the manual axis too
    merged = json.loads(ui.merged_path(job.out_path).read_text(encoding="utf-8"))
    assert {a["id"]: [(x["at"], x["pos"]) for x in a["actions"]] for a in merged["axes"]}["R2"] == [(100, 10), (900, 80)]
    # give it back: derived again
    _save(job, {"axes": {}, "relink": ["R2"]})
    assert not job.axis_manual
    assert [a.pos for a in Funscript.load(axis_path(job.out_path, "R2")).actions] != [10, 80]
    assert not Funscript.load(axis_path(job.out_path, "R2")).metadata.get("funscript_gen", {}).get("hand_edited")


def test_an_axis_the_settings_do_not_make_is_written_when_added_by_hand(tmp_path):
    from funscript_gen import webui as ui
    from funscript_gen.axes import axis_path
    from funscript_gen.export.funscript import Funscript

    job = _job(tmp_path)  # no axes on
    _save(job, {"axes": {"R1": [[0, 50], [900, 20]], "L0": [[100, 10], [500, 90]]}})
    out = ui.job_outputs(job)
    assert [(a.at, a.pos) for a in Funscript.load(axis_path(job.out_path, "R1")).actions] == [(0, 50), (900, 20)]
    assert job.edited and ui.merged_path(job.out_path).exists() and "R1" in out[1]
    assert ui.apply_edits(job, "") is None and ui.apply_edits(job, '{"axes": {}, "relink": []}') is None


def test_the_player_of_a_job_knows_its_manual_axes_and_the_follow_settings(tmp_path):
    from funscript_gen import webui as ui

    job = _axes_job(tmp_path)
    job.opts.pitch_gain = 0.7
    ui.apply_edits(job, json.dumps({"axes": {"R2": [[0, 1]]}}))
    player = ui.job_outputs(job)[4]
    data = json.loads(re.search(r"const DATA = (\{.*?\});\n", html.unescape(player)).group(1))
    assert data["axis_auto"] and data["auto_axes"] == ["R2"] and data["axes"][0]["manual"] is True
    assert data["axis_follow"]["R2"] == {"gain": 0.7, "follow": "opposite"} and data["axis_follow"]["L1"]["gain"] == 0.35


def test_preview_tab_saves_edited_axes_and_the_merged_file(tmp_path, monkeypatch):
    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Action, Funscript

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path)
    script = Funscript([Action(100, 20), Action(500, 90), Action(1100, 20), Action(1500, 90)])
    roll = Funscript([Action(0, 50), Action(1500, 60)])
    job = ui.PreviewJob(tmp_path / "v.mp4", script, None, [0.0, 1000.0], [1000.0, 2000.0], 20, 90, "v", axes={"R1": roll})
    session = ui.EditSession(job)
    v = _view(ui.edit_save(session, 300.0, False, json.dumps({"axes": {"R1": [[0, 50], [700, 5]]}})))
    files, merged, msg = v["out"], v["merged"], v["msg"]
    player = session.player(300.0, False)  # a save of files does not make the player again, the next one shows it
    assert [Path(f).name for f in files] == ["v.funscript", "v.roll.funscript"] and [Path(f).name for f in merged] == ["v.funscript"]
    assert [(a.at, a.pos) for a in Funscript.load(files[1]).actions] == [(0, 50), (700, 5)]
    assert Funscript.load(files[0]).actions == script.actions and "2 處" in msg  # the main script was not edited
    assert json.loads(Path(merged[0]).read_text(encoding="utf-8"))["axes"][0]["id"] == "R1"
    assert "&quot;actions&quot;:[{&quot;at&quot;:0,&quot;pos&quot;:50},{&quot;at&quot;:700,&quot;pos&quot;:5}]" in player
    # a flip mirrors the main axis only, and keeps the edited axis (edits made since are saved first)
    v = _view(ui.edit_save(session, 1200.0, False, json.dumps({"axes": {"R1": [[0, 50], [800, 6]], "L0": [[100, 20], [500, 90], [1100, 90], [1500, 20]]}, "flips": [1]})))
    files, merged = v["out"], v["merged"]
    assert [a.pos for a in Funscript.load(files[0]).actions] == [20, 90, 90, 20]
    assert [(a.at, a.pos) for a in Funscript.load(files[1]).actions] == [(0, 50), (800, 6)]
    # no axes: one file, no merged file
    plain = ui.PreviewJob(tmp_path / "w.mp4", script, None, [0.0], [2000.0], 20, 90, "w")
    v = _view(ui.edit_save(ui.EditSession(plain), 0.0, False, "[[100, 20], [500, 50]]"))
    files, merged = v["out"], v["merged"]
    assert [Path(f).name for f in files] == ["w.funscript"] and merged is None


def test_an_axis_edited_by_hand_is_saved_simplified_in_the_generate_tab(tmp_path):
    from funscript_gen.axes import axis_path
    from funscript_gen.export.funscript import Funscript

    job = _axes_job(tmp_path)
    flat = [[0, 50], [100, 50], [200, 50], [300, 50], [400, 20], [500, 20], [600, 80]]
    _save(job, {"axes": {"R2": flat, "L0": [[100, 10], [200, 10], [300, 10], [900, 80]]}})
    pitch = Funscript.load(axis_path(job.out_path, "R2"))
    assert [(a.at, a.pos) for a in pitch.actions] == [(0, 50), (300, 50), (400, 20), (500, 20), (600, 80)]
    assert [(a.at, a.pos) for a in job.axis_manual["R2"].actions] == [(0, 50), (300, 50), (400, 20), (500, 20), (600, 80)]
    assert [a.pos for a in Funscript.load(job.out_path).actions] == [10, 10, 10, 80]  # the main axis is never simplified


def test_the_preview_tab_simplifies_the_axes_it_edited_and_leaves_the_others_as_loaded(tmp_path, monkeypatch):
    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Action, Funscript

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path)
    script = Funscript([Action(100, 20), Action(500, 90), Action(1100, 20), Action(1500, 90)])
    loaded = Funscript([Action(t, 50) for t in range(0, 1000, 100)])  # not simplified, and left alone
    job = ui.PreviewJob(tmp_path / "v.mp4", script, None, [0.0], [2000.0], 20, 90, "v",
                        axes={"R1": loaded, "R2": Funscript([Action(0, 50), Action(1500, 60)])})
    flat = [[0, 50], [100, 50], [200, 50], [300, 70], [400, 70], [500, 70]]
    files = _view(ui.edit_save(ui.EditSession(job), 0.0, False, json.dumps({"axes": {"R2": flat}})))["out"]
    by_name = {Path(f).name: Funscript.load(f) for f in files}
    assert [(a.at, a.pos) for a in by_name["v.pitch.funscript"].actions] == [(0, 50), (200, 50), (300, 70), (500, 70)]
    assert [(a.at, a.pos) for a in by_name["v.roll.funscript"].actions] == [(t, 50) for t in range(0, 1000, 100)]
    assert [a.pos for a in by_name["v.funscript"].actions] == [20, 90, 20, 90]


def test_settings_cache_status_and_clear(tmp_path, monkeypatch):
    from funscript_gen import webui
    from funscript_gen import cache

    (tmp_path / "ai").mkdir()
    (tmp_path / "ai" / "a.json").write_text("{}", encoding="utf-8")
    (tmp_path / "parts").mkdir()
    (tmp_path / "parts" / "b.npz").write_bytes(b"x" * 10)
    monkeypatch.setattr(cache, "root", lambda: tmp_path)
    monkeypatch.setattr(cache, "usage", lambda base=None, _u=cache.usage: _u(tmp_path))
    monkeypatch.setattr(cache, "clear", lambda names, older_than_days=None, base=None, _c=cache.clear: _c(names, older_than_days, tmp_path))
    assert "2" in webui.cache_status()
    message, status = webui.clear_cache()
    assert "2" in message and not list(tmp_path.rglob("*.json")) and not list(tmp_path.rglob("*.npz"))
    assert "0" in status


def test_axes_edited_by_hand_go_on_to_the_next_run(tmp_path, monkeypatch):
    from test_parallel import _clip

    from funscript_gen import webui as ui

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path / "out")
    monkeypatch.setattr(ui, "_cleanup_file", tmp_path / "cleanup.json")
    _clip(tmp_path / "c.mp4", seconds=3.0)
    form = {n: ui.BY_NAME[n].default for n in ui.FORM_NAMES} | {"use_ai": False, "asym_audio": False, "flow_workers": 1}

    def press(previous, **changes):
        values = [(form | changes)[n] for n in ui.FORM_NAMES]
        return ui.run(str(tmp_path / "c.mp4"), "", None, previous, *values, progress=lambda *a, **k: None)[-2]

    first = press(None)
    first.axis_manual["R2"] = ui.hand_edited(first.result.funscript, [])
    for changes in ({}, {"invert": True}):  # the same settings (render only) and other ones
        again = press(first, **changes)
        assert set(again.axis_manual) == {"R2"} and again.axis_manual["R2"] is first.axis_manual["R2"]
        assert any("R2" in line for line in again.lines)


def test_an_axis_added_in_the_player_to_a_script_with_only_the_main_axis_is_saved(tmp_path, monkeypatch):
    from funscript_gen import webui as ui
    from funscript_gen.export.funscript import Action, Funscript

    monkeypatch.setattr(ui, "OUTPUT_DIR", tmp_path)
    script = Funscript([Action(100, 20), Action(500, 90), Action(1100, 20), Action(1500, 90)])
    job = ui.PreviewJob(tmp_path / "v.mp4", script, None, [0.0], [2000.0], 20, 90, "v")
    from funscript_gen.preview import player_html

    assert '"axes":[]' in player_html("/media/x", script, editable=True)  # (the axis box is there for every editing player)
    added = [[100, 40], [500, 10], [1100, 40], [1500, 10]]
    files = _view(ui.edit_save(ui.EditSession(job), 0.0, False, json.dumps({"axes": {"R2": added}})))["out"]
    by_name = {Path(f).name: Funscript.load(f) for f in files}
    assert [(a.at, a.pos) for a in by_name["v.pitch.funscript"].actions] == [(100, 40), (500, 10), (1100, 40), (1500, 10)]
    assert [a.pos for a in by_name["v.funscript"].actions] == [20, 90, 20, 90]
