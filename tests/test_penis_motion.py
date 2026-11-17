"""The roll axis's second source: the motion inside the penis's box (tracking/penisflow.py, roll.motion_windows)."""

import dataclasses

import cv2
import numpy as np
import pytest

from funscript_gen import pipeline, roll
from funscript_gen.pipeline import PipelineOptions, ScenePlan
from funscript_gen.tracking import penisflow
from funscript_gen.video.scenes import Scene

SIZE = (960, 540)
BOX = (400.0, 90.0, 560.0, 270.0)
FPS = 10.0


def _motion(seconds: float, tilt=lambda t: 20.0, amp: float = 6.0, hz: float = 2.0, drift=(0.0, 0.0), cross: float = 0.0,
            present=lambda i: True, start_ms: float = 0.0, pixels: int = 2000, seed: int | None = None):
    """(times, rows, size) like ScenePlan.roll_motion: every frame's pixels move `amp` px along the line `tilt(s)` degrees
    from the vertical (positive: its top leans right) back and forth at `hz`, plus a steady `drift`, and `cross` of the
    amplitude across it. With `seed` the line is random in every frame (nothing moves along one line)."""
    rng = np.random.default_rng(seed)
    times, rows = [], []
    for i in range(int(seconds * FPS)):
        if not present(i):
            continue
        t = i / FPS
        a = np.radians(tilt(t) if seed is None else rng.uniform(0, 180))
        along, across = np.array([np.sin(a), -np.cos(a)]), np.array([np.cos(a), np.sin(a)])
        s = np.sin(2 * np.pi * hz * t + 0.3)
        v = amp * s * along + cross * amp * np.sin(2 * np.pi * 1.3 * hz * t + 1.0) * across + np.asarray(drift)
        n = float(pixels)
        times.append(start_ms + i * 1000 / FPS)
        rows.append([*BOX, n, n * v[0], n * v[1], n * v[0] ** 2, n * v[0] * v[1], n * v[1] ** 2])
    return np.array(times), np.array(rows, np.float32), SIZE


def _tilts(motion, **kw):
    found = roll.motion_windows(motion, dataclasses.replace(roll.DEFAULT_PARAMS, **kw) if kw else roll.DEFAULT_PARAMS)
    return None if found is None else found["tilt"]


def test_a_stroke_back_and_forth_reinforces_into_the_line_it_goes_along_and_a_steady_drift_does_not_count():
    for degrees in (0.0, 20.0, -35.0, 80.0):
        tilt = _tilts(_motion(12, lambda t: degrees))
        assert tilt is not None and len(tilt) > 15
        assert np.abs(roll.wrap_line(tilt - degrees)).max() < 1.0
    drifting = _tilts(_motion(12, lambda t: 20.0, drift=(2.5, -1.0)))  # the penis also moves along with the body
    assert np.abs(roll.wrap_line(drifting - 20.0)).max() < 1.5


def test_a_window_needs_one_clear_line_some_motion_enough_frames_and_pixels():
    assert _tilts(_motion(12, seed=1)) is None  # the line changes every frame: coherence about 0
    assert _tilts(_motion(12, cross=1.0)) is None  # as much across as along: two lines
    assert _tilts(_motion(12, cross=0.25)) is not None  # a quarter across: still one
    assert _tilts(_motion(12, amp=0.2)) is None  # nothing moves: below motion_min_rms
    assert _tilts(_motion(12, present=lambda i: i % 10 < 4)) is None  # 40% of the frames
    assert _tilts(_motion(12, present=lambda i: i % 10 < 7)) is not None
    assert _tilts(_motion(12, pixels=0)) is None  # no pixel in the box: fewer than motion_min_pixels
    assert _tilts(_motion(12), motion_coherence=1.01) is None  # the gate is a parameter
    assert roll.motion_windows(None) is None and roll.motion_windows((np.array([]), np.zeros((0, 10)), SIZE)) is None


def test_the_windows_are_those_of_the_box_axis_in_form_and_the_penis_box_is_their_median():
    found = roll.motion_windows(_motion(12))
    assert set(found) == {"t", "tilt", "ratio", "box", "size", "step"} and found["step"] == 500.0
    assert np.allclose(np.diff(found["t"]), 500.0) and found["t"][0] == 500.0 and found["t"][-1] <= 11_500.0  # on the multiples of the step, with 60% of the frames
    assert np.allclose(found["box"], BOX) and tuple(found["size"]) == SIZE and (found["ratio"] > 0.99).all()


def test_the_rotation_from_the_motion_is_turned_from_the_first_seconds_and_says_where_it_comes_from():
    def turn(t):
        return 20.0 + 30.0 * min(max((t - 15) / 3, 0.0), 1.0)

    rot = roll.motion_rotation(_motion(40, turn))
    assert rot is not None and rot.source == "penis" and rot.ref == pytest.approx(20, abs=1)
    assert rot.span()[0] == pytest.approx(0, abs=1.5) and rot.span()[1] == pytest.approx(30, abs=1.5)
    assert rot.initial(0.0).source == "penis" and rot.initial(0.0).tilt == pytest.approx(20, abs=1)
    assert roll.motion_rotation(_motion(1.0)) is None  # no window with 1.5 s of frames: no rotation


def _plan(index: int = 0, **kw) -> ScenePlan:
    from test_roll import _stroking

    return _stroking(index, 0.0, 40_000.0, **kw)


def test_a_scene_takes_the_source_that_measures_the_angle_for_more_seconds_and_the_boxes_on_a_tie():
    from test_roll import _turning

    boxes = _turning(40, lambda t: 10.0, fps=roll.DEFAULT_PARAMS.fps)
    full = _motion(40, lambda t: 40.0)  # another line: 30 degrees from the boxes' (its own zero)
    short = _motion(20, lambda t: 40.0)
    a = _plan(parts_found=boxes, roll_motion=full)
    rot = roll.scene_rotation(a)
    assert rot.source == "penis" and rot.ref == pytest.approx(40, abs=1)  # the motion's reference, never the boxes'
    assert roll.scene_axes(a)[0].source == "penis" and roll.scene_axes(a)[0].tilt == pytest.approx(40, abs=1)
    b = _plan(parts_found=boxes, roll_motion=short)
    rot = roll.scene_rotation(b)
    assert rot.source == "boxes" and rot.ref == pytest.approx(10, abs=1)  # the boxes measure more
    tie = _plan(parts_found=_turning(30, lambda t: 10.0, fps=roll.DEFAULT_PARAMS.fps), roll_motion=_motion(30, lambda t: 40.0))
    assert abs(roll.scene_rotation(tie).measured_s - roll.motion_rotation(tie.roll_motion).measured_s) < 3
    only = _plan(roll_motion=full)  # no boxes at all
    assert roll.scene_rotation(only).source == "penis"
    assert roll.scene_rotation(_plan(parts_found=boxes)).source == "boxes"  # no motion: as before
    assert roll.scene_rotation(_plan()) is None
    rest = _plan(roll_motion=full, rest=True)
    assert roll.scene_rotation(rest) is None  # rest scenes stay at 50


def test_the_level_follows_the_motions_rotation_where_the_boxes_give_nothing():
    from funscript_gen.axes import derive_axes
    from funscript_gen.export.funscript import Action, Funscript

    def turn(t):
        return 30.0 * min(max((t - 15) / 3, 0.0), 1.0)

    plan = _plan(roll_motion=_motion(40, turn))
    script = Funscript([Action(0, 0), Action(39_999, 100)])
    acts = derive_axes(script, [plan], PipelineOptions(roll=True))["R1"].actions
    assert max(a.pos for a in acts) == pytest.approx(80, abs=1.5)  # 30 degrees x 1 point (no dead band by default)
    assert acts[0].pos == 50 and min(a.pos for a in acts) >= 49


def test_the_table_the_debug_file_and_the_player_data_name_the_motion_as_the_source():
    import json

    from funscript_gen import i18n
    from funscript_gen.pipeline import PipelineResult
    from funscript_gen.preview import scene_regions
    from funscript_gen.report import SCENE_COLUMNS, debug_data, rotation_text, scene_rows
    from test_roll import _script

    plan = _plan(roll_motion=_motion(40, lambda t: 20.0 + 30.0 * min(max((t - 15) / 3, 0.0), 1.0)))
    result = PipelineResult(_script(), [plan])
    assert scene_rows(result)[0][SCENE_COLUMNS.index("rotation")] == "初始 +20°（陰莖動作），轉動 +0…+30°"
    i18n.set_language("en")
    try:
        assert rotation_text(plan) == "initial +20° (penis motion), rotation +0…+30°"
    finally:
        i18n.set_language("zh-TW")
    scene = debug_data(result)["scenes"][0]
    assert scene["rotation"]["source"] == "penis" and scene["initial_axis"]["source"] == "penis"
    assert scene["rotation"]["max"] == pytest.approx(30, abs=1.5)
    axis = scene_regions([plan])[0]["axis"]
    assert axis["source"] == "penis" and len(axis["rot"]["d"]) == scene["rotation"]["windows"]
    json.dumps(scene), json.dumps(axis)


# ---------------------------------------------------------------- the flow inside the box

def test_the_boxs_sums_are_the_flow_without_the_cameras_motion():
    h, w = 90, 160
    flow = np.zeros((h, w, 2), np.float32) + np.array([3.0, -2.0], np.float32)  # the camera pans
    box = (60.0, 20.0, 100.0, 70.0)
    flow[20:70, 60:100] += np.array([1.0, 0.5], np.float32)  # the box moves too
    n, sx, sy, sxx, sxy, syy = penisflow.box_stats(flow, box, 1.0)
    assert n == 40 * 50 and sx / n == pytest.approx(1.0) and sy / n == pytest.approx(0.5)
    assert sxy / n == pytest.approx(0.5) and sxx / n == pytest.approx(1.0) and syy / n == pytest.approx(0.25)
    grown = penisflow.box_stats(flow, box, 1.2)  # a grown box has some of the camera-only area in it: still no camera
    assert grown[0] > n and grown[1] / grown[0] == pytest.approx(1.0 * n / grown[0], rel=0.05)
    assert penisflow.box_stats(flow, (10.0, 10.0, 10.5, 40.0), 1.0) is None  # under 2 pixels wide
    full = penisflow.box_stats(flow, (0.0, 0.0, 160.0, 90.0), 1.0)  # takes the whole frame: its median is the camera
    assert full[0] == h * w and full[1] / full[0] == pytest.approx(1.0 * n / (h * w))


def test_the_boxes_come_from_the_samples_with_a_penis_the_most_confident_one():
    parts = ([0.0, 1000.0, 2000.0, 3000.0],
             [[((1.0, 2.0, 3.0, 4.0), "penis", 0.5), ((5.0, 6.0, 7.0, 8.0), "penis", 0.9)], [((0.0, 0.0, 1.0, 1.0), "pussy", 0.9)],
              [], [((2.0, 2.0, 4.0, 4.0), "penis", 0.3)]], SIZE)
    t, b, size = penisflow.penis_boxes(parts)
    assert list(t) == [0.0, 3000.0] and b[0].tolist() == [5.0, 6.0, 7.0, 8.0] and size == SIZE
    assert penisflow.penis_boxes(None)[0].size == 0 and penisflow.penis_boxes(([0.0], [[]], SIZE))[0].size == 0
    assert penisflow.stretches(np.array([0.0, 1000.0, 2000.0, 9000.0]), 2500.0, 200.0) == [(-200.0, 2200.0), (8800.0, 9200.0)]
    boxes = np.array([[0.0, 0.0, 10.0, 10.0], [4.0, 4.0, 20.0, 12.0]])
    times = np.array([0.0, 1000.0])
    assert penisflow.box_at(times, boxes, 400.0, 1000.0).tolist() == [0.0, 0.0, 20.0, 12.0]  # the penis moves between samples
    assert penisflow.box_at(times, boxes, 5000.0, 1000.0) is None  # no sample within 1.5 steps


def _clip(path, tilt: float = 30.0, pan: float = 0.0, seconds: float = 6.0, fps: int = 30, w: int = 240, h: int = 180):
    """A video of a textured patch stroking `tilt` degrees from the vertical (12 px either side, 0.8 Hz) over a textured
    background; the camera pans `pan` px per frame to the right (the whole picture, the patch too, moves left in the
    view). Returns the patch's centre in the view at every frame."""
    rng = np.random.default_rng(5)
    reach = int(abs(pan) * fps * seconds)
    world = cv2.GaussianBlur(rng.integers(40, 130, (h, w + reach + 4, 3), dtype=np.uint8), (5, 5), 0)
    patch = cv2.GaussianBlur(rng.integers(0, 255, (50, 50, 3), dtype=np.uint8), (3, 3), 0)
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    a = np.radians(tilt)
    centres = []
    for i in range(int(seconds * fps)):
        s = 12 * np.sin(2 * np.pi * 0.8 * i / fps)
        x0 = int(round(i * pan))
        canvas = world.copy()
        cx, cy = w / 2 + reach / 2 + s * np.sin(a), h / 2 - s * np.cos(a)  # in the world: it crosses the view's middle
        canvas[int(cy) - 25:int(cy) + 25, int(cx) - 25:int(cx) + 25] = patch
        writer.write(np.ascontiguousarray(canvas[:, x0:x0 + w]))
        centres.append((cx - x0, cy))
    writer.release()
    return centres


def _sparse_parts(centres, fps: int = 30, size=(240, 180)):
    """One box a second around the patch (the stroke's extent), like the scan's."""
    times = [float(k * 1000) for k in range(len(centres) // fps)]
    boxes = [[((c[0] - 50, c[1] - 50, c[0] + 50, c[1] + 50), "penis", 0.8)] for c in (centres[k * fps] for k in range(len(times)))]
    return times, boxes, size


@pytest.mark.parametrize("pan", [0.0, 0.6])
def test_the_flow_in_the_box_gives_the_strokes_line_with_and_without_the_cameras_pan(tmp_path, pan):
    centres = _clip(tmp_path / "v.mp4", tilt=30.0, pan=pan)
    parts = _sparse_parts(centres)
    found = penisflow.motion(tmp_path / "v.mp4", 0.0, 6_000.0, parts, fps=10.0)
    assert found is not None
    times, rows, size = found
    assert size == (240, 180) and rows.shape == (len(times), penisflow.COLUMNS) and 45 < len(times) < 62
    windows = roll.motion_windows(found)
    assert windows is not None and len(windows["t"]) >= 5
    assert np.abs(roll.wrap_line(windows["tilt"] - 30.0)).max() < 6.0, windows["tilt"]
    assert (windows["ratio"] > 0.7).all()


def test_the_motion_follows_the_line_when_it_turns(tmp_path):
    first = _clip(tmp_path / "a.mp4", tilt=0.0)
    second = _clip(tmp_path / "b.mp4", tilt=45.0)
    a = roll.motion_windows(penisflow.motion(tmp_path / "a.mp4", 0.0, 6_000.0, _sparse_parts(first), fps=10.0))
    b = roll.motion_windows(penisflow.motion(tmp_path / "b.mp4", 0.0, 6_000.0, _sparse_parts(second), fps=10.0))
    assert np.median(roll.wrap_line(b["tilt"] - a["tilt"].mean())) == pytest.approx(45, abs=6)


def test_a_clip_without_a_penis_box_or_with_a_stop_gives_nothing(tmp_path):
    import threading

    centres = _clip(tmp_path / "v.mp4", seconds=4.0)
    assert penisflow.motion(tmp_path / "v.mp4", 0.0, 4_000.0, ([0.0, 1000.0], [[], []], (240, 180))) is None
    assert penisflow.motion(tmp_path / "v.mp4", 0.0, 4_000.0, None) is None
    stop = threading.Event()
    stop.set()
    assert penisflow.motion(tmp_path / "v.mp4", 0.0, 4_000.0, _sparse_parts(centres), stop=stop) is None


def test_the_motion_is_kept_on_disk_and_read_back_the_same(tmp_path, monkeypatch):
    monkeypatch.setattr(penisflow, "CACHE_DIR", tmp_path / "cache")
    centres = _clip(tmp_path / "v.mp4", seconds=5.0)
    parts = _sparse_parts(centres)
    first = penisflow.cached_motion(tmp_path / "v.mp4", 0.0, 5_000.0, parts)
    assert first is not None
    assert len(list((tmp_path / "cache").glob("*.npz"))) == 1
    monkeypatch.setattr(penisflow, "motion", lambda *a, **k: pytest.fail("computed again"))
    again = penisflow.cached_motion(tmp_path / "v.mp4", 0.0, 5_000.0, parts)
    assert np.array_equal(first[0], again[0]) and np.array_equal(first[1], again[1]) and first[2] == again[2]


# ---------------------------------------------------------------- the analysis

def test_collect_roll_motion_fills_the_flow_scenes_with_a_stroke_and_nothing_else(tmp_path, monkeypatch):
    centres = _clip(tmp_path / "v.mp4", seconds=6.0)
    scan_calls = []

    def detect_span(detector, video, start_ms, end_ms, fps, conf=0.0, stop=None):
        scan_calls.append((fps, conf))
        times = [k * 1000.0 / fps for k in range(int(start_ms * fps / 1000), int(np.ceil(end_ms * fps / 1000)))]
        return times, [[((c[0] - 50, c[1] - 50, c[0] + 50, c[1] + 50), "penis", 0.8)] if (c := centres[min(int(t * 30 / 1000), len(centres) - 1)]) else []
                       for t in times], (240, 180)

    from funscript_gen.tracking import parts

    monkeypatch.setattr(parts, "detect_span", detect_span)
    src = (np.array([0.0, 6000.0]), np.zeros(2))
    plans = [ScenePlan(Scene(0, 0.0, 6000.0), source=src), ScenePlan(Scene(1, 6000.0, 9000.0), source=src, rest=True),
             ScenePlan(Scene(2, 9000.0, 12000.0), source=src, skip=True), ScenePlan(Scene(3, 12000.0, 15000.0), source=src, mode="pose"),
             ScenePlan(Scene(4, 15000.0, 18000.0))]
    ticks = []
    scan = pipeline.PartScan([], tmp_path / "v.mp4", PipelineOptions(), detector=object(), defer=True)
    try:
        pipeline.collect_roll_motion(plans, tmp_path / "v.mp4", PipelineOptions(), scan, tick=ticks.append)
        scan2 = scan.roll_scan(plans[0].scene)
    finally:
        scan.close()
    assert [p.scene.index for p in pipeline.motion_todo(plans)] == [0]
    assert plans[0].roll_motion is not None and all(p.roll_motion is None for p in plans[1:])
    assert ticks == [1.0] and {c for c in scan_calls} == {(1.0, 0.15)}  # the scan at part_conf, once (kept for the next call)
    assert len(scan_calls) <= 2 and scan2 is scan.roll_scan(plans[0].scene)
    assert roll.motion_windows(plans[0].roll_motion) is not None


def test_collect_roll_motion_does_nothing_without_a_detector(monkeypatch):
    from funscript_gen.tracking import parts

    def broken(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(parts, "PartDetector", broken)
    plans = [ScenePlan(Scene(0, 0.0, 8_000.0), source=(np.zeros(2), np.zeros(2)))]
    scan = pipeline.PartScan([p.scene for p in plans], None, PipelineOptions(), defer=True)
    pipeline.collect_roll_motion(plans, "x.mp4", PipelineOptions(), scan)
    assert plans[0].roll_motion is None


def test_the_analysis_version_and_the_old_analyses(tmp_path):
    import pickle

    from funscript_gen.options import analysis_key, resolve
    from funscript_gen.pipeline import ANALYSIS_FORMAT, ROLL_BOXES_VERSION, VideoAnalysis, load_analysis, save_analysis

    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    st = (video.stat().st_size, video.stat().st_mtime_ns)
    key = analysis_key(resolve({}))
    assert ROLL_BOXES_VERSION == 4
    old = VideoAnalysis(video, key, [], None, st, roll_boxes=3)  # the boxes through the scene, no motion
    new = VideoAnalysis(video, key, [], None, st, roll_boxes=ROLL_BOXES_VERSION)
    assert old.serves(video, key) and not old.serves(video, key, roll=True)
    assert new.serves(video, key) and new.serves(video, key, roll=True)
    plan = ScenePlan(Scene(0, 0.0, 5000.0))
    analysis = VideoAnalysis(video, {"fps": 10.0}, [plan], None, stat=(1, 2))
    plan.__dict__.pop("roll_motion", None)  # saved before the field existed
    with open(tmp_path / "old.pkl", "wb") as f:
        pickle.dump({"format": ANALYSIS_FORMAT, "analysis": analysis}, f)
    loaded = load_analysis(tmp_path / "old.pkl")
    assert "roll_motion" not in loaded.plans[0].__dict__ and loaded.plans[0].roll_motion is None
    assert roll.scene_rotation(dataclasses.replace(_plan(), roll_motion=loaded.plans[0].roll_motion)) is None
    plan.roll_motion = _motion(5)
    save_analysis(analysis, tmp_path / "new.pkl")
    back = load_analysis(tmp_path / "new.pkl").plans[0].roll_motion
    assert np.array_equal(back[0], plan.roll_motion[0]) and np.array_equal(back[1], plan.roll_motion[1]) and back[2] == SIZE
