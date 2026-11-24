import html
import json
import re
import shutil
import subprocess

from fastapi.testclient import TestClient
import pytest

from funscript_gen.export.funscript import Action, Funscript
import numpy as np

from funscript_gen.pipeline import ScenePlan
from funscript_gen.preview import iframe, player_html, scene_regions
from funscript_gen.signal.process import analyze
from funscript_gen.video.scenes import Scene


def _data(doc: str) -> dict:
    return json.loads(re.search(r"const DATA = (\{.*?\});\n", doc).group(1))


def test_player_embeds_actions_reference_and_scenes():
    doc = player_html("/media/abc", Funscript([Action(100, 10), Action(50, 90)]), Funscript([Action(0, 50)]), [0, 5000.4])
    data = _data(doc)
    assert data["actions"] == [{"at": 50, "pos": 90}, {"at": 100, "pos": 10}]  # normalized order
    assert data["reference"] == [{"at": 0, "pos": 50}]
    assert data["scenes"] == [5000]  # the start at 0 is not a cut
    assert 'src="/media/abc"' in doc


def test_player_lists_the_editing_keys_and_speed_controls():
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    help_box = re.search(r'<div id="help">(.*?)</div>', doc, re.S).group(1)
    for words in ("新增", "Insert", "刪除", "Delete", "上一步", "下一步", "Ctrl</span>+<span class=\"key\">Y", "幅度", "頂點",
                  "儲存", "反轉整個鏡頭", "V</span>"):
        assert words in help_box
    for ident in ("prevscene", "nextscene", "scaleup", "scaledown", "topval", "settop", "botval", "setbot", "slower",
                  "faster", "irate", "undo", "redo", "save", "flipscene", "mirror", "scenelist", "cardscene", "cardedit"):
        assert f'id="{ident}"' in doc


def test_player_keeps_volume_and_mute_for_the_next_player():
    # the player is rebuilt after a flip or a save; a new <video> would start at full volume again
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    assert 'localStorage.getItem("funscript-gen-volume")' in doc
    assert 'localStorage.getItem("funscript-gen-muted")' in doc
    assert 'addEventListener("volumechange"' in doc


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_scene_scaling_centers_each_stroke_on_its_own_middle():
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    fn = re.search(r"function strokeCenters.*?\n}\n", doc, re.S).group(0)
    cases = [[20, 50, 20, 50, 60, 90, 60, 90], [80, 80, 20], [0, 50, 100], [50, 50]]
    out = subprocess.run(["node", "-e", f"{fn}console.log(JSON.stringify({cases}.map(strokeCenters)))"],
                         capture_output=True, text=True, check=True).stdout
    # the low strokes stay around 35 and the high ones around 75 (not the scene's 55); a hold stays flat
    assert json.loads(out) == [[35, 35, 35, 45, 65, 75, 75, 75], [50, 50, 50], [25, 50, 75], [50, 50]]

@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_scene_tops_and_bottoms_are_set_and_the_points_between_follow():
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    fns = "".join(re.search(rf"function {f}\(.*?\n}}\n", doc, re.S).group(0) for f in ("turns", "setTurns"))
    cases = [([20, 80, 30, 90, 10], 0, 5, "true", 70), ([20, 50, 80, 80, 20, 60, 90], 0, 7, "false", 40),
             ([10, 90, 10, 90, 10, 90], 2, 4, "true", 50), ([50, 50, 50], 0, 3, "true", 80)]
    calls = ",".join(f"setTurns({p}, {list(range(lo, hi))}, {top}, {v})" for p, lo, hi, top, v in cases)
    calls += ",setTurns([10, 50, 90, 10, 50, 90, 10], [1, 2, 5], true, 70)"  # selected actions, not a range
    out = subprocess.run(["node", "-e", f"{fns}console.log(JSON.stringify([{calls}]))"],
                         capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [
        [20, 70, 30, 70, 10],
        [40, 60, 80, 80, 40, 69, 90],  # the hold at 80 is one top; 50 and 60 keep their fraction of the stroke
        [10, 90, 10, 50, 10, 90],  # only the tops in the scene
        [50, 50, 50],  # no strokes, nothing to set
        [10, 40, 70, 10, 50, 70, 10],  # 50 at 4 is not selected and stays
    ]

@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_selected_actions_move_together_without_passing_the_others():
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    fn = re.search(r"function moveLimits.*?\n}\n", doc, re.S).group(0)
    acts = [{"at": t, "pos": 0} for t in (100, 200, 300, 600, 700, 1000)]
    out = subprocess.run(["node", "-e", f"const acts = {json.dumps(acts)};{fn}"
                          "console.log(JSON.stringify([moveLimits([1, 2]), moveLimits([0, 4]), moveLimits([5])]))"],
                         capture_output=True, text=True, check=True).stdout
    # [1, 2] stays between 100 and 600; [0, 4] can reach 0 but not pass 600 or 1000; the last one has no right limit
    assert json.loads(out) == [[-99, 299], [-99, 99], [-299, None]]

def test_player_marks_the_scenes_to_check():
    scenes = [(0.0, 0, False), (2000.0, 1, False), (4000.0, 2, True)]
    data = _data(player_html("/media/abc", Funscript([Action(0, 0)]), scene_list=scenes, checks=[1, 2]))
    assert [(s["i"], s["check"], s["flipped"]) for s in data["scene_list"]] == [(0, False, False), (1, True, False),
                                                                                (2, True, True)]
    assert 'id="nextcheck"' in player_html("/media/abc", Funscript([Action(0, 0)]))  # hidden without checks (JS)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_next_check_goes_through_the_scenes_with_evidence_first():
    doc = player_html("/media/abc", Funscript([Action(0, 0)]), scene_list=[(i * 1000.0, i, False) for i in range(5)],
                      checks=[3], unsure=[1, 2, 4])
    q = re.search(r"const queue = .*?\n", doc).group(0)
    out = subprocess.run(["node", "-e", f"const checks = {json.dumps(_data(doc)['scene_list'])}.filter(x => x.check || x.unsure);{q}"
                          "console.log(JSON.stringify(queue.map(x => x.i)))"], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [3, 1, 2, 4]


def test_scene_regions_name_the_flow_region_of_each_scene():
    t = np.arange(0, 3000, 33.0)
    sig = analyze(t, np.sin(t / 300))
    general = ScenePlan(Scene(0, 0.0, 3000.0), roi=(0.1, 0.2, 0.5, 0.6), signal=sig)
    whole = ScenePlan(Scene(1, 3000.0, 6000.0), signal=sig)
    hybrid = ScenePlan(Scene(2, 6000.0, 9000.0), roi=(0.3, 0.3, 0.6, 0.6), alt_roi=(0.0, 0.0, 1.0, 0.8),
                       decisions=[(6500.0, True), (8000.0, False)], signal=sig)
    skipped = ScenePlan(Scene(3, 9000.0, 12000.0), roi=(0.1, 0.1, 0.2, 0.2), skip=True)
    pose = ScenePlan(Scene(4, 12000.0, 15000.0), mode="pose", signal=sig)
    regions = scene_regions([general, whole, hybrid, skipped, pose])
    assert regions == {
        0: {"hybrid": False, "box": [0.1, 0.2, 0.5, 0.6]},
        1: {"hybrid": False, "box": None},  # the whole frame
        2: {"hybrid": True, "box": [0.3, 0.3, 0.6, 0.6], "alt": [0.0, 0.0, 1.0, 0.8], "dec": [[6500, 1], [8000, 0]]},
    }


def test_scene_regions_carry_the_initial_axis_of_the_scene_and_where_the_penis_is():
    t = np.arange(0, 3000, 33.0)
    sig = analyze(t, np.sin(t / 300))
    sig.actions = [Action(0, 0), Action(1000, 100)]  # a stroke

    def seen(lean_deg, box=(400.0, 90.0, 560.0, 270.0)):  # a penis box and the flow pattern inside it (960 x 540 frame)
        a = np.radians(lean_deg)
        pattern = np.zeros((6, 8, 2), np.float32)
        for r in range(6):
            for c in range(8):
                if box[0] <= (c + 0.5) * 120 <= box[2] and box[1] <= (r + 0.5) * 90 <= box[3]:
                    pattern[r, c] = np.array([np.sin(a), -np.cos(a)]) * (1 if (r + c) % 2 else -1)
        times = [i * 100.0 for i in range(60)]
        return dict(parts_found=(times, [[(box, "penis", 0.9)]] * 60, (960, 540)), sign_pattern=pattern)

    tilted = ScenePlan(Scene(0, 0.0, 3000.0), roi=(0.1, 0.2, 0.5, 0.6), signal=sig, **seen(25))
    horizontal = ScenePlan(Scene(1, 3000.0, 6000.0), signal=sig, **seen(90))
    shaft = ScenePlan(Scene(2, 6000.0, 9000.0), roi=(0.3, 0.3, 0.6, 0.6), alt_roi=(0.0, 0.0, 1.0, 0.8),
                      decisions=[(6500.0, True)], signal=sig, direction=(-30.0, -100.0), shaft=(0.6, 0.8, 0.54, 0.45))
    region_only = ScenePlan(Scene(3, 9000.0, 12000.0), signal=sig, roi=(0.0, 0.0, 1.0, 1.0),
                            sign_pattern=np.ones((6, 8, 2), np.float32))  # a clear motion, but no penis seen
    regions = scene_regions([tilted, horizontal, shaft, region_only])
    axis = regions[0]["axis"]
    assert axis["tilt"] == 25.0 and axis["source"] == "penis" and "rot" not in axis
    tx, ty, bx, by = axis["line"]  # through the penis box's centre (480, 180) of the 960 x 540 frame, top leaning right
    assert (tx + bx) / 2 == pytest.approx(0.5, abs=1e-4) and (ty + by) / 2 == pytest.approx(1 / 3, abs=1e-4)
    assert tx > bx and ty < by
    assert regions[1]["axis"]["tilt"] == 90.0  # horizontal: still the initial axis (the picture's vertical is not what roll follows)
    assert regions[2]["axis"] == {"tilt": -16.7, "source": "ai", "line": [0.54, 0.45, 0.6, 0.8]}
    assert regions[2]["hybrid"]
    assert "axis" not in regions[3]  # the region's motion is not an axis


def test_the_player_draws_the_axis_line_from_the_data_not_from_the_region():
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    assert "axisEnds" not in doc and "ax.line" in doc and "if (ax && ax.line &&" in doc
    assert "if (!video.videoWidth || !shown.length) return" not in doc  # a scene with no region box still shows its line


def test_player_embeds_the_regions_by_scene_number():
    scenes = [(0.0, 0, False), (2000.0, 1, False)]
    doc = player_html("/media/abc", Funscript([Action(0, 0)]), scene_list=scenes,
                      regions={1: {"hybrid": False, "box": [0.1, 0.2, 0.5, 0.6]}})
    data = _data(doc)
    assert [s["region"] for s in data["scene_list"]] == [None, {"hybrid": False, "box": [0.1, 0.2, 0.5, 0.6]}]
    assert 'id="roi"' in doc and 'id="roion"' in doc  # the switch is hidden without regions (JS)
    # The overlay is a canvas over the video: it must not take the timeline canvases' opaque background (it hid the
    # video, black in a dark theme).
    roi_css = re.search(r"#roi \{([^}]*)\}", doc).group(1)
    assert "background: none" in roi_css


def test_player_escapes_untrusted_values():
    doc = player_html('/media/x"><script>alert(1)</script>', Funscript([Action(0, 0)]))
    assert "<script>alert(1)" not in doc
    framed = iframe(doc)
    assert framed.startswith('<iframe srcdoc="') and "<script>" not in framed  # whole document is attribute-escaped
    assert html.unescape(framed[len('<iframe srcdoc="'):framed.index('" style=')]).startswith(doc)  # and a build number


def test_media_route_serves_registered_files_with_range(tmp_path):
    from funscript_gen import webui

    f = tmp_path / "clip.mp4"
    f.write_bytes(bytes(range(256)) * 4)
    url = webui.register_media(f)
    assert webui.register_media(f) == url  # same file, same token

    client = TestClient(webui.create_app())
    full = client.get(url)
    assert full.status_code == 200 and len(full.content) == 1024
    part = client.get(url, headers={"Range": "bytes=10-19"})
    assert part.status_code == 206 and part.content == bytes(range(10, 20))
    assert client.get("/media/not-a-token").status_code == 404
    assert client.head(url).status_code == 200


def test_player_shows_the_other_axes_of_a_multi_axis_script():
    surge = Funscript([Action(0, 10), Action(1000, 90)])
    doc = player_html("/media/abc", Funscript([Action(0, 0)]), axes={"L1": surge, "R1": Funscript([Action(0, 50)])})
    data = _data(doc)
    assert [a["id"] for a in data["axes"]] == ["L1", "R1"]
    assert data["axes"][0]["label"] == "前後推移 (Surge)" and data["axes"][0]["actions"][1] == {"at": 1000, "pos": 90}
    assert data["main_label"] == "L0 上下衝程 (Stroke)"
    assert doc.count('<canvas class="axis"') == 2 and "點擊跳轉" in re.search(r'<canvas class="axis" title="([^"]*)"', doc).group(1)
    assert "@@" not in doc and "__AXES__" not in doc
    plain = player_html("/media/abc", Funscript([Action(0, 0)]))
    assert _data(plain)["axes"] == [] and '<canvas class="axis"' not in plain  # nothing changes for a single axis


def test_viewer_page_holds_every_axis_of_every_script():
    from funscript_gen import multiaxis as ma
    from funscript_gen.preview import axes_viewer_html, viewer_height

    sets = [ma.ScriptSet("a</script>", {}, [{"at": 0, "pos": 1}, {"at": 4000, "pos": 9}], {"R1": [{"at": 100, "pos": 5}]}),
            ma.ScriptSet("b", {}, [], {})]
    doc = axes_viewer_html(sets)
    data = json.loads(re.search(r"const DATA = (\{.*?\});\n", doc).group(1))
    assert [s["name"] for s in data["sets"]] == ["a</script>", "b"] and data["sets"][0]["duration"] == 4000
    assert [a["id"] for a in data["sets"][0]["axes"]] == ["L0", "R1"] and data["sets"][1]["axes"][0]["actions"] == []
    assert doc.count("</script>") == 1  # the name cannot end the script
    assert "拖曳平移" in doc and "@@" not in doc
    assert viewer_height(sets) > viewer_height(sets[:1]) > viewer_height([])


def test_the_player_gets_the_scenes_without_direction_evidence():
    from funscript_gen.export.funscript import Action, Funscript

    fs = Funscript([Action(0, 0), Action(500, 100)])
    html_ = player_html("v.mp4", fs, scene_list=[(0.0, 0, False), (1000.0, 1, False)], checks=[0], unsure=[1])
    assert '"check":true,"unsure":false' in html_ and '"check":false,"unsure":true' in html_


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_upside_down_mirrors_the_selected_actions_within_their_own_range():
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    fn = re.search(r"function mirrorScene\(.*?\n}\n", doc, re.S).group(0)
    script = f"""
    let acts = [{{at: 0, pos: 10}}, {{at: 1, pos: 90}}, {{at: 2, pos: 30}}, {{at: 3, pos: 70}}, {{at: 4, pos: 5}}];
    let selected = new Set(), edits = 0, editing = false, snaps = 0, notices = [];
    const selectedIdx = () => acts.map((a, k) => selected.has(a) ? k : -1).filter(k => k >= 0);
    const setEditing = on => {{ editing = on; }}, snapshot = () => {{ snaps++; }}, edited = () => {{ edits++; }};
    const T = key => key, notice = text => {{ notices.push(text); }};
    {fn}
    mirrorScene();  // nothing selected: not the scene, a hint
    selected = new Set([acts[1], acts[2], acts[3]]); mirrorScene();
    const first = acts.map(a => a.pos);
    selected = new Set([acts[0]]); mirrorScene();  // one action: nothing to turn
    selected = new Set([acts[2], acts[4]]); acts[2].pos = 40; acts[4].pos = 40; mirrorScene();  // all equal: nothing to turn
    console.log(JSON.stringify([first, acts.map(a => a.pos), edits, snaps, editing, notices.length]));
    """
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    # 90, 30, 70 lie within 30..90: mirrored around 60 they become 30, 90, 50; the ends outside stay
    assert out[0] == [10, 30, 90, 50, 5]
    assert out[1] == [10, 30, 40, 50, 40] and out[2] == 1 and out[3] == 1 and out[4] is True
    assert out[5] == 2  # no selection and one point: the hint to select, or to flip the scene


def test_the_reading_player_has_none_of_the_editing_controls():
    fs = Funscript([Action(0, 0), Action(1000, 100)])
    doc = player_html("/media/abc", fs, scene_list=[(0.0, 0, False), (1000.0, 1, False)], checks=[1], editable=False)
    assert _data(doc)["editable"] is False and '<body class="view">' in doc and '<aside id="side">' not in doc
    for ident in ("editon", "undo", "redo", "save", "flipscene", "mirror", "scaleup", "scaledown", "topval", "settop",
                  "botval", "setbot", "follow", "neutral", "fillmain", "copyspan", "pastespan", "linkaxes", "relink", "scenelist", "help", "iscale"):
        assert f'id="{ident}"' not in doc
    for ident in ("prevscene", "nextscene", "nextcheck", "slower", "faster", "irate", "iscene", "timeline", "overview", "roion"):
        assert f'id="{ident}"' in doc  # playing, jumping between scenes, speed, the overlay stay
    assert "儲存" not in re.sub(r"<script>.*</script>", "", doc, flags=re.S)  # no save button or help text for it
    assert "const EDITABLE = DATA.editable" in doc and "if (EDITABLE && (e.key === \"v\"" in doc


def test_the_editing_player_has_the_side_panel_redo_the_flip_key_and_the_flips_in_what_it_sends():
    fs = Funscript([Action(0, 0), Action(1000, 100)])
    doc = player_html("/media/abc", fs, scene_list=[(0.0, 0, False), (1000.0, 1, True)], editable=True,
                      scene_info={1: {"模式": "flow", "備註": "x @@evil@@ __DATA__"}}, flip_range=(20, 90), can_rescene=True)
    data = _data(doc)
    assert data["editable"] is True and (data["flip_lo"], data["flip_hi"]) == (20, 90) and data["can_rescene"] is True
    assert data["scene_info"]["1"]["模式"] == "flow" and "@@" not in doc and data["scene_info"]["1"]["備註"] == "x @ @evil@ @ _ _DATA_ _"
    assert '<body class="edit">' in doc and '<aside id="side">' in doc
    assert 'e.key === "v"' in doc and "redoStep" in doc and "Ctrl" in doc
    assert "flips, main_hand: handMain" in doc and "window.markSaved" in doc
    assert "#edit-save-button" in doc and "rescenebox" not in doc  # the page's hidden button the player presses; splitting is in the source row
    assert re.search(r'height: 100vh', doc) and "grid-template-columns: minmax(0, 1fr) 6px var(--sidew, 330px)" in doc  # fits the window
    default = _data(player_html("/media/abc", fs))
    assert default["editable"] is True and default["flip_lo"] == 0 and default["flip_hi"] == 100 and default["scene_info"] == {}


def _node_history_script(body: str) -> list:
    """Run `body` in node with the player's own undo, redo and flip functions over the main axis of a script of two
    scenes (0..1000 and from 1000 on), the range 20..90 and a scene (2000 on) without actions."""
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    fns = ("sceneAt", "stateOf", "restoreState", "stepHistory", "flipScene")
    src = "".join(re.search(rf"function {f}\(.*?\n}}\n", doc, re.S).group(0) for f in fns)
    src += "".join(re.search(rf"function {f}\(.*?\n", doc).group(0) for f in ("pushUndo", "snapshot"))  # one line each
    src += re.search(r"const undoStep = .*?\n", doc).group(0) + re.search(r"const isFlipped = .*?\n", doc).group(0)
    script = f"""
    const EDITABLE = true, MAIN = "L0", DATA = {{flip_lo: 20, flip_hi: 90, catalog: []}};
    const T = (key, p) => key, notices = [], notice = text => {{ notices.push(text); }};
    let L0 = [[100, 20], [500, 90], [1100, 30], [1500, 80]].map(([at, pos]) => ({{at, pos}}));
    const sceneList = [{{at: 0, i: 0}}, {{at: 1000, i: 1}}, {{at: 2000, i: 2}}];
    sceneList[2].i = 2;
    const axisInfo = [{{id: MAIN, actions: L0}}];
    let acts = L0, curId = MAIN, flipSet = new Set(), handMain = false, steps = 0, selected = new Set();
    const undo = [], redo = [], relinked = new Set(), video = {{currentTime: 1.2}};
    const edited = (axis = curId, hand = true) => {{ steps++; if (axis === MAIN && hand) handMain = true; }};
    const switchAxis = () => {{}}, showUnsaved = () => {{}}, showScenes = () => {{}}, syncAxisUI = () => {{}}, setEditing = () => {{}};
    const removeAxis = () => {{}}, duration = () => 3000;
    const pos = () => JSON.stringify(L0.map(a => a.pos)), st = () => [[...flipSet], steps, handMain, undo.length, redo.length];
    {src}
    {body}
    """
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_flip_mirrors_the_scene_in_the_player_and_undo_and_redo_take_it_back_with_the_flips():
    out = _node_history_script("""
    const r = [pos()];
    flipScene();  // the scene at 1.2 s: 1000 on (to the next scene at 2000)
    r.push(pos(), st());
    snapshot(); L0[0].pos = 55; edited();  // a hand edit
    r.push(pos(), st());
    undoStep(); r.push(pos(), st());  // the edit: the flip stays
    undoStep(); r.push(pos(), st());  // the flip: its mark goes with it
    redoStep(); redoStep(); r.push(pos(), st());
    flipScene(); r.push(pos(), st());  // again: back; a new edit empties redo
    video.currentTime = 2.2; flipScene();  // the scene without actions
    r.push(st(), notices);
    console.log(JSON.stringify(r));
    """)
    assert out[0] == "[20,90,30,80]"
    assert out[1] == "[20,90,80,30]" and out[2] == [[1], 1, False, 1, 0]  # 20 + 90 - pos
    assert out[3] == "[55,90,80,30]" and out[4] == [[1], 2, True, 2, 0]
    assert out[5] == "[20,90,80,30]" and out[6] == [[1], 1, False, 1, 1]
    assert out[7] == "[20,90,30,80]" and out[8] == [[], 0, False, 0, 2]
    assert out[9] == "[55,90,80,30]" and out[10] == [[1], 2, True, 2, 0]
    assert out[11] == "[55,90,30,80]" and out[12] == [[], 3, True, 3, 0]
    assert out[13] == [[], 3, True, 3, 0] and out[14][-1] == "preview.js.flip_empty"  # nothing to flip: not an edit


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_what_the_player_sends_holds_the_flips_since_the_save_and_whether_the_main_axis_was_edited_by_hand():
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    fn = re.search(r"window\.getEdits = .*?\n};\n", doc, re.S).group(0)
    script = f"""
    const window = {{}}, MAIN = "L0";
    let touched = new Set(["L0"]), relinked = new Set(), dirty = 3, handMain = false;
    let flipSet = new Set([1, 4]), savedFlip = new Set([1, 2]);  // 4 flipped and 2 put back since the save
    const axisInfo = [{{id: "L0", actions: [{{at: 5, pos: 7}}]}}];
    {fn}
    const a = window.getEdits();
    flipSet = new Set([1, 2]); touched.clear(); dirty = 4;  // everything as saved
    const b = window.getEdits();
    handMain = true; touched.add("L0"); flipSet = new Set([1, 2, 3]);
    console.log(JSON.stringify([a, b, window.getEdits()]));
    """
    a, b, c = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert a == {"axes": {"L0": [[5, 7]]}, "relink": [], "flips": [4, 2], "main_hand": False}
    assert b is None and c["flips"] == [3] and c["main_hand"] is True


def test_the_player_data_for_editing_other_axes():
    fs = Funscript([Action(0, 0), Action(1000, 100)])
    doc = player_html("/media/abc", fs, axes={"R2": fs, "L1": fs}, manual_axes={"L1"}, auto_axes=["R2", "L1"],
                      axis_follow={"R2": (0.7, "same")})
    data = _data(doc)
    assert [(a["id"], a["manual"]) for a in data["axes"]] == [("R2", False), ("L1", True)]
    assert data["axis_auto"] is True and data["auto_axes"] == ["R2", "L1"]
    assert [c["id"] for c in data["catalog"]] == ["L1", "L2", "R0", "R1", "R2", "V0", "V1", "A0", "A1", "A2"]
    assert data["axis_follow"]["R2"] == {"gain": 0.7, "follow": "same"} and data["axis_follow"]["R1"] == {"gain": 0.5, "follow": "opposite"}
    for ident in ("axissel", "axistools", "follow", "neutral", "fillmain", "copyspan", "pastespan", "linkaxes", "relink"):
        assert f'id="{ident}"' in doc
    assert 'id="axissel"' in player_html("/media/abc", fs, axes={"R2": fs}, editable=False)  # choosing what to view stays
    help_box = re.search(r'<div id="help">(.*?)</div>', doc, re.S).group(1)
    assert "切換軸" in help_box and "跟隨主軸" in help_box and "貼齊主軸" in help_box and "@@" not in doc
    plain = _data(player_html("/media/abc", fs))  # the 預覽 tab: no automatic axes
    assert plain["axis_auto"] is False and plain["auto_axes"] == [] and plain["axes"] == []


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_follow_the_stroke_is_the_formula_of_axes_coupled():
    from funscript_gen.axes import coupled

    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    fns = "".join(re.search(rf"function {f}\(.*?\n}}\n", doc, re.S).group(0) for f in ("followOf", "followed"))
    positions = [0, 1, 25, 50, 77, 100]
    for gain, follow in ((0.5, "opposite"), (0.35, "opposite"), (0.7, "same"), (1.0, "same"), (2.0, "opposite")):
        script = (f"const DATA = {{axis_follow: {{R2: {{gain: {gain}, follow: '{follow}'}}}}}};{fns}"
                  f"console.log(JSON.stringify({positions}.map(p => [followed('R2', {{pos: p}}), followed('X', {{pos: p}})])))")
        out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
        want = [a.pos for a in coupled([Action(0, p) for p in positions], gain, follow, 0, 100)]
        # JS rounds a half up, Python's round() to even: the two differ by one at an exact half only
        near = lambda got, exp: all(abs(g - e) <= 1 for g, e in zip(got, exp)) and sum(g != e for g, e in zip(got, exp)) <= 1
        assert near([o[0] for o in out], want)
        assert near([o[1] for o in out], [a.pos for a in coupled([Action(0, p) for p in positions], 0.5, "opposite", 0, 100)])  # unknown: 0.5


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_follow_and_neutral_replace_the_actions_of_the_span_in_the_current_axis():
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    fns = "".join(re.search(rf"function {f}\(.*?\n}}\n", doc, re.S).group(0)
                  for f in ("timeRange", "followOf", "followed", "followStroke", "neutralize", "toolAxes", "onAxes"))
    fns += re.search(r"const setActions = .*?\n", doc).group(0)
    fns += re.search(r"const inRange = .*?\n", doc).group(0)
    script = f"""
    const DATA = {{axis_follow: {{R2: {{gain: 0.5, follow: "opposite"}}}}}};
    const MAIN = "L0", L0 = [0, 1000, 2000, 3000, 4000, 5000].map((at, k) => ({{at, pos: k % 2 ? 100 : 0}}));
    let curId = "R2", editing = false, selected = new Set(), snaps = 0, edits = 0, time = 3.5;
    const video = {{get currentTime() {{ return time; }}}}, sceneList = [{{at: 0}}, {{at: 3000}}];
    const sceneAt = t => sceneList.filter(s => s.at <= t).pop(), sceneEnd = s => s.at === 0 ? 3000 : 6000, duration = () => 6000;
    const setEditing = on => {{ editing = on; }}, snapshot = () => {{ snaps++; }}, edited = () => {{ edits++; }};
    let acts = [{{at: 0, pos: 50}}, {{at: 3200, pos: 60}}, {{at: 4400, pos: 30}}, {{at: 5900, pos: 50}}];
    const axisInfo = [{{id: "L0", get actions() {{return L0;}}}}, {{id: "R2", get actions() {{return acts;}}}}];
    const curAxis = () => axisInfo.find(a => a.id === curId), stateOf = id => ({{id}}), pushUndo = () => {{ snaps++; }};
    const linkOn = () => false;
    {fns}
    const out = [];
    followStroke();  // the scene playing: 3000..6000, the L0 actions at 3000, 4000, 5000
    out.push(acts.map(a => [a.at, a.pos]));
    neutralize();
    out.push(acts.map(a => [a.at, a.pos]));
    editing = true; selected = new Set([L0[1], L0[3]]);  // a selected span: 1000..3000, both ends in it
    acts = [{{at: 500, pos: 10}}, {{at: 1500, pos: 20}}, {{at: 3000, pos: 30}}, {{at: 3100, pos: 40}}];
    followStroke();
    out.push(acts.map(a => [a.at, a.pos]));
    curId = "L0"; const before = JSON.stringify(acts); followStroke(); neutralize();  // not on the main axis
    out.push(before === JSON.stringify(acts), snaps, edits, editing, selected.size);
    console.log(JSON.stringify(out));
    """
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    # L0 is 100 at 3000 and 5000 -> 0 (50 - 0.5 * 100) and 0 at 4000 -> 50; the actions outside the scene stay
    assert out[0] == [[0, 50], [3000, 0], [4000, 50], [5000, 0]]
    assert out[1] == [[0, 50], [3000, 50], [5999, 50]]  # a hold: the scene's start to just before the next
    assert out[2] == [[500, 10], [1000, 0], [2000, 50], [3000, 0], [3100, 40]]  # 1000..3000 inclusive; 500 and 3100 stay
    assert out[3:] == [True, 3, 3, True, 0]


def _node_player_script(body: str, fns=("posAt", "snapTime", "dragDt", "addAction", "timeRange", "fillMain", "toolAxes", "onAxes")) -> list:
    """Run `body` in node with the player's own snapping and filling functions over a stroke at 1000, 2000, 3000 and
    4000 ms (L0) and an axis R2 that is a flat run of 50 between 0 and 5000; returns what it logs as JSON."""
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    src = "".join(re.search(rf"function {f}\(.*?\n}}\n", doc, re.S).group(0) for f in fns)
    src += re.search(r"const snapping = .*?\n", doc).group(0) + re.search(r"const inRange = .*?\n", doc).group(0)
    src += re.search(r"const setActions = .*?\n", doc).group(0)
    script = f"""
    const MAIN = "L0";
    let L0 = [1000, 2000, 3000, 4000].map((at, k) => ({{at, pos: k % 2 ? 100 : 0}}));
    let curId = "R2", editing = false, selected = new Set(), snaps = 0, edits = 0, time = 2.4;
    const video = {{get currentTime() {{ return time; }}}}, sceneList = [{{at: 0}}];
    const sceneAt = t => sceneList[0], sceneEnd = s => 5000;
    const setEditing = on => {{ editing = on; }}, snapshot = () => {{ snaps++; }}, edited = () => {{ edits++; }};
    const select = (...as) => {{ selected = new Set(as.filter(Boolean)); }};
    let acts = [{{at: 0, pos: 50}}, {{at: 5000, pos: 50}}];
    const at = () => JSON.stringify(acts.map(a => [a.at, a.pos]));
    const axisInfo = [{{id: "L0", get actions() {{return L0;}}}}, {{id: "R2", get actions() {{return acts;}}}}];
    const curAxis = () => axisInfo.find(a => a.id === curId), stateOf = id => ({{id}}), pushUndo = () => {{ snaps++; }};
    const linkOn = () => false;
    {src}
    {body}
    """
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_point_added_on_another_axis_snaps_to_the_stroke_unless_alt_is_held():
    out = _node_player_script("""
    const r = [];
    r.push([snapTime(2400), snapTime(2600), snapTime(500), snapTime(9999), snapTime(2500)]);  // the nearest; a tie goes earlier
    addAction(2400, 20, false);  // double-click at 2400: snaps to 2000, at the mouse's position
    r.push([at(), snaps, edits, [...selected].map(a => a.at)]);
    addAction(2100, 90, false);  // snaps to 2000 again: the point there is selected, nothing is added
    r.push([at(), snaps, edits, [...selected].map(a => a.pos)]);
    addAction(2400, 90, true);   // Alt: free
    r.push(at());
    addAction(Math.round(time * 1000), null, false);  // the A key at 2400: snaps to 2000 (there already)
    addAction(3400, null, false);  // A at 3400: snaps to 3000, where the axis is (2400: 90 -> 5000: 50)
    r.push(at());
    curId = "L0"; acts = [{at: 0, pos: 50}];
    addAction(2400, 10, false);  // the main axis: free, as before
    r.push(at());
    curId = "R2"; L0 = []; acts = [{at: 0, pos: 50}];
    addAction(2400, 10, false);  // no stroke: no snapping
    r.push(at());
    console.log(JSON.stringify(r));
    """)
    keep = "[[0,50],[2000,20],[5000,50]]"
    assert out[0] == [2000, 3000, 1000, 4000, 2000]
    assert out[1] == [keep, 1, 1, [2000]] and out[2] == [keep, 1, 1, [20]]
    assert out[3] == "[[0,50],[2000,20],[2400,90],[5000,50]]"
    assert out[4] == "[[0,50],[2000,20],[2400,90],[3000,81],[5000,50]]"
    assert out[5] == out[6] == "[[0,50],[2400,10]]"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_dragging_one_point_of_another_axis_snaps_its_time_within_its_neighbours():
    out = _node_player_script("""
    const r = [], d = (base, lim) => ({base, lim});
    const one = d([{at: 2500, pos: 10}], [-2000, 1999]);  // neighbours at 500 and 4500: free from 501 to 4499
    r.push([dragDt(one, 40, false), dragDt(one, 600, false), dragDt(one, 600, true), dragDt(one, -900, false)]);
    const tight = d([{at: 2500, pos: 10}], [-300, 400]);  // neighbours at 2200 and 2900: no stroke point between
    r.push([dragDt(tight, 0, false), dragDt(tight, 380, false)]);
    const two = d([{at: 2500, pos: 10}, {at: 2600, pos: 5}], [-300, 400]);
    r.push([dragDt(two, 40, false), dragDt(two, 900, false)]);  // two selected: no snapping, only the limits
    curId = "L0"; r.push(dragDt(one, 40, false));
    console.log(JSON.stringify(r));
    """)
    # 2500 + 40 -> 2540: the stroke point 3000 is nearer (460) than 2000 (540); +600 -> 3100 -> 3000; Alt: 600 as it is;
    # -900 -> 1600 -> 2000 (400 away) rather than 1000
    assert out[0] == [500, 500, 600, -500]
    assert out[1] == [0, 380]  # no stroke point between the neighbours: the move is as free as before
    assert out[2] == [40, 400] and out[3] == 40


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_g_adds_a_point_at_every_stroke_time_without_moving_the_axis():
    out = _node_player_script("""
    const r = [];
    acts = [{at: 0, pos: 50}, {at: 2000, pos: 20}, {at: 5000, pos: 80}];  // L0 at 1000, 2000 (a point already), 3000, 4000
    fillMain();
    r.push([at(), snaps, edits, editing]);
    const before = at(); fillMain(); r.push([before === at(), snaps]);  // nothing left to add: not an edit
    curId = "L0"; acts = [{at: 0, pos: 1}]; fillMain(); r.push(at());  // the main axis: nothing
    curId = "R2"; acts = [{at: 1500, pos: 40}, {at: 3500, pos: 60}]; selected = new Set(acts);
    fillMain();  // the selected span 1500..3500 only: 2000 and 3000
    r.push(at());
    console.log(JSON.stringify(r));
    """)
    assert out[0] == ["[[0,50],[1000,35],[2000,20],[3000,40],[4000,60],[5000,80]]", 1, 1, True]  # on the line 50 -> 20 -> 80
    assert out[1] == [True, 1] and out[2] == "[[0,1]]"
    assert out[3] == "[[1500,40],[2000,45],[3000,55],[3500,60]]"


def test_a_player_made_again_is_never_the_same_page_as_the_one_shown():
    # Gradio leaves a component alone when its value is unchanged: loading the same files again (or a save that changes
    # nothing the page shows) must still replace the iframe, so each one carries its own number
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    assert iframe(doc) != iframe(doc)
    assert 'height:calc(100vh - 236px);min-height:480px' in iframe(doc, "calc(100vh - 236px)", 480)


def test_edit_player_has_splitters_for_timeline_height_and_side_width():
    doc = player_html("/media/abc", Funscript([Action(0, 10)]), None, [])
    assert 'id="splitv"' in doc and 'id="splith"' in doc
    assert "var(--tlh" in doc and "var(--sidew" in doc


def test_player_has_a_compact_key_bar_for_editing():
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    assert 'class="editkeys"' in doc and "body.editing .editkeys" in doc


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
@pytest.mark.parametrize("follow,gain", [("opposite", 0.5), ("same", 0.35)])
def test_the_player_derives_the_pitch_and_surge_as_the_server_does(follow, gain):
    from funscript_gen.axes import coupled, simplify

    rng = np.random.default_rng(3)
    stroke = [Action(i * 120, int(rng.choice([10, 10, 10, 85, 85, 40]))) for i in range(60)]
    rest = [(1000, 2000)]
    lo, hi = 10, 85
    doc = player_html("/media/abc", Funscript([Action(0, 0)]))
    fns = "".join(re.search(rf"function {f}\(.*?\n}}\n", doc, re.S).group(0) for f in ("followOf", "derivedActions"))
    script = f"""
    const DATA = {{axis_follow: {{R2: {{gain: {gain}, follow: "{follow}"}}}}, flip_lo: {lo}, flip_hi: {hi}, rest: {json.dumps(rest)}}};
    const L0 = {json.dumps([[a.at, a.pos] for a in stroke])}.map(([at, pos]) => ({{at, pos}}));
    {fns}
    console.log(JSON.stringify(derivedActions("R2").map(p => [p.at, p.pos])));
    """
    got = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    want = [[a.at, a.pos] for a in simplify(coupled(stroke, gain, follow, lo, hi, rest))]
    # the server rounds half to even, the player half up: a point may differ by one
    assert [g[0] for g in got] == [w[0] for w in want]
    assert max(abs(g[1] - w[1]) for g, w in zip(got, want)) <= 1
