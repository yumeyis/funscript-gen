"""decidable.py: scenes where the hand-made script is a function of the picture, and validate's F1d."""

import json

import numpy as np

from funscript_gen import decidable, validate
from funscript_gen.export.funscript import Action, Funscript


def _looped_pictures(position: np.ndarray) -> np.ndarray:
    """A 'drawing' for each position: the picture shows where the stroke is (so the script is a function of it)."""
    pics = np.zeros((len(position), 8, 8), np.float32)
    rows = np.clip((position / 100 * 7).round().astype(int), 0, 7)
    pics[np.arange(len(position)), rows, :] = 1.0
    return pics


def test_oracle_is_high_when_the_picture_shows_the_position_and_low_when_it_does_not():
    t = np.arange(300)
    pos = 50 + 40 * np.sin(2 * np.pi * t / 20.0)  # strokes of 20 frames, repeated
    pics = _looped_pictures(pos)
    assert decidable.knn_oracle(pics, pos - pos.mean()) > 0.8
    # the same looped pictures, but the author followed something else: positions that do not follow the picture
    other = 50 + 40 * np.sin(2 * np.pi * t / 20.0 + np.cumsum(np.random.default_rng(0).normal(0, 0.9, len(t))))
    assert abs(decidable.knn_oracle(pics, other - other.mean())) < 0.5
    assert decidable.knn_oracle(pics, np.zeros(len(t))) == 0.0  # a script that does not move


def test_only_long_moving_flow_scenes_are_judged():
    ref_t = np.arange(0, 20000, 250.0)
    ref_pos = 50 + 40 * np.sin(ref_t / 400)
    flow = {"mode": "flow", "start_ms": 0, "end_ms": 8000, "raw": [0.0, 1.0]}
    assert decidable.eligible(flow, ref_t, ref_pos)
    assert not decidable.eligible(flow | {"end_ms": 5000}, ref_t, ref_pos)  # shorter than 6 s
    assert not decidable.eligible(flow | {"skip": True}, ref_t, ref_pos)
    assert not decidable.eligible(flow | {"rest": True}, ref_t, ref_pos)
    assert not decidable.eligible(flow | {"mode": "skeleton"}, ref_t, ref_pos)
    assert not decidable.eligible(flow, ref_t, np.full_like(ref_pos, 50.0))  # the script does not move


def test_oracles_are_kept_by_video_script_and_scene(tmp_path, monkeypatch):
    video, ref = tmp_path / "v.mp4", tmp_path / "v.funscript"
    video.write_bytes(b"x")
    acts = [{"at": int(t), "pos": int(50 + 40 * np.sin(t / 400))} for t in range(0, 20000, 250)]
    ref.write_text(json.dumps({"actions": acts}))
    scenes = [{"mode": "flow", "start_ms": 0, "end_ms": 8000, "raw": [0.0], "roi": [0, 0, 1, 1]},
              {"mode": "flow", "start_ms": 8000, "end_ms": 9000, "raw": [0.0]},
              {"mode": "flow", "start_ms": 9000, "end_ms": 18000, "raw": [0.0]}]
    calls = []
    monkeypatch.setattr(decidable, "scene_oracle", lambda v, s, t, p: calls.append(s["start_ms"]) or (0.9 if s["start_ms"] == 0 else 0.2))
    cache = tmp_path / "cache"
    got = decidable.scene_oracles(video, ref, scenes, cache)
    assert got == {0: 0.9, 2: 0.2} and calls == [0, 9000]
    assert decidable.scene_oracles(video, ref, scenes, cache) == got and calls == [0, 9000]  # from the cache
    assert decidable.undecidable_spans(scenes, got) == [(9000.0, 18000.0)]
    ref.write_text(json.dumps({"actions": acts[:-1]}))  # another script: measured again
    decidable.scene_oracles(video, ref, scenes, cache)
    assert len(calls) == 4


def test_f1_dec_leaves_the_undecidable_scenes_out(tmp_path, monkeypatch):
    # a clip of two scenes: the output follows the script in the first and is wrong in the second
    def script(points):
        return Funscript([Action(t, p) for t, p in points])

    good = [(t, 90 if k % 2 else 10) for k, t in enumerate(range(0, 8000, 500))]
    ref_points = good + [(t + 8000, 90 if k % 2 else 10) for k, t in enumerate(range(0, 8000, 500))]
    pred_points = good + [(t + 8000, 50) for t in range(0, 8000, 2000)]  # nothing like the script
    ref_path, out_path = tmp_path / "r.funscript", tmp_path / "o.funscript"
    script(ref_points).save(ref_path)
    script(pred_points).save(out_path)
    scenes = [{"mode": "flow", "start_ms": 0, "end_ms": 8000, "raw": [0.0, 1.0], "roi": None},
              {"mode": "flow", "start_ms": 8000, "end_ms": 16000, "raw": [0.0, 1.0], "roi": None}]
    debug = tmp_path / "o.debug.json"
    debug.write_text(json.dumps({"scenes": scenes}))
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(decidable, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(decidable, "scene_oracle", lambda v, s, t, p: 0.9 if s["start_ms"] == 0 else 0.1)
    without = validate.score(ref_path, out_path, debug)
    with_video = validate.score(ref_path, out_path, debug, video=video)
    assert "f1_dec" not in without and with_video["f1"] == without["f1"]
    assert with_video["dec_n"] == 2 and with_video["dec_s"] == 8.0
    assert with_video["f1_dec"] > with_video["f1"] + 0.2  # the wrong second half no longer counts
