"""Which scenes can be scored fairly: those where the hand-made script is a function of the picture (2026-11-14).

In looped animation the same few drawings come back all the time. If the script's position at the frames that look
most like a frame is not that frame's position either, no method that reads a position off a picture can follow the
script there; the author followed something else (the music, a habit). `scene_oracle` measures it: each frame's
script position is predicted from the script at the 3 most similar frames (at least 0.3 s away), and the correlation
of that with the script is the oracle (the better of a small crop of the scene's region and the whole frame). Below
`DECIDABLE_MIN` the scene is "undecidable". It looks at the hand-made script and the video, never at the output, so
it does not change when the program does; the values are kept in out/decidable/ by video, script and scene.

Used by validate (`f1_dec`: the F1 without the undecidable scenes). Measured with 32x32 and 48x27 grey
pictures; larger ones (up to 128 px) gave the same answer (scripts/experiments/knn_resolution.py).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import numpy as np
from scipy.ndimage import uniform_filter1d

DECIDABLE_MIN = 0.5
MIN_SCENE_S = 6.0  # shorter scenes are not judged (they stay in the scores)
MIN_SPREAD = 10.0  # the script has to move: its 90th minus 10th percentile of positions
FPS = 30.0
REGION_SIDE = 32
FRAME_SIZE = (48, 27)
MIN_GAP = 9  # frames: a frame is not its own neighbour (0.3 s)
CACHE = Path("out") / "decidable"


def _detrend(x: np.ndarray) -> np.ndarray:
    return x - uniform_filter1d(x, max(3, round(3.0 * FPS)), axis=0, mode="nearest")


def knn_oracle(pics: np.ndarray, y: np.ndarray, k: int = 3) -> float:
    """The correlation of `y` with its prediction from the `k` most similar pictures (`pics`: (T, h, w))."""
    x = pics.reshape(len(pics), -1).astype(np.float32)
    x = x - x.mean(axis=1, keepdims=True)  # brightness flicker
    x /= np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-6)
    c = x @ x.T
    i = np.arange(len(x))
    c[np.abs(i[:, None] - i[None]) < MIN_GAP] = -2.0
    pred = y[np.argpartition(-c, k, axis=1)[:, :k]].mean(axis=1)
    if pred.std() < 1e-9 or y.std() < 1e-9:
        return 0.0
    return float(np.corrcoef(pred, y)[0, 1])


def eligible(scene: dict, ref_t: np.ndarray, ref_pos: np.ndarray) -> bool:
    """A scene that is judged: optical flow, not skipped or resting, long enough, and the script moves in it."""
    if scene.get("mode") != "flow" or scene.get("skip") or scene.get("rest") or not scene.get("raw"):
        return False
    if scene["end_ms"] - scene["start_ms"] < MIN_SCENE_S * 1000:
        return False
    inside = ref_pos[(ref_t >= scene["start_ms"]) & (ref_t <= scene["end_ms"])]
    return len(inside) >= 8 and float(np.percentile(inside, 90) - np.percentile(inside, 10)) >= MIN_SPREAD


def scene_oracle(video: Path, scene: dict, ref_t: np.ndarray, ref_pos: np.ndarray) -> float | None:
    """The oracle of one scene (decodes it); None when the video gives too few frames."""
    import cv2

    from funscript_gen.video.decoder import iter_frames

    cv2.setNumThreads(1)
    t0, t1 = scene["start_ms"], scene["end_ms"]
    x1, y1, x2, y2 = scene.get("roi") or (0.0, 0.0, 1.0, 1.0)
    ts, regions, frames = [], [], []
    for f in iter_frames(video, target_fps=FPS, max_side=320, start_ms=t0, end_ms=t1):
        if f.t_ms >= t1:
            break
        g = cv2.cvtColor(f.image, cv2.COLOR_BGR2GRAY)
        h, w = g.shape
        crop = g[int(y1 * h): max(int(y2 * h), int(y1 * h) + 2), int(x1 * w): max(int(x2 * w), int(x1 * w) + 2)]
        regions.append(cv2.resize(crop, (REGION_SIDE, REGION_SIDE), interpolation=cv2.INTER_AREA))
        frames.append(cv2.resize(g, FRAME_SIZE, interpolation=cv2.INTER_AREA))
        ts.append(f.t_ms)
    if len(ts) < MIN_SCENE_S * FPS * 0.8:
        return None
    y = _detrend(np.interp(np.array(ts), ref_t, ref_pos))
    return max(knn_oracle(np.stack(regions), y), knn_oracle(np.stack(frames), y))


def _key(video: Path, reference: Path, scene: dict) -> str:
    parts = []
    for p in (video, reference):
        st = Path(p).resolve().stat()
        parts.append(f"{Path(p).resolve()}\0{st.st_size}\0{st.st_mtime_ns}")
    parts.append(json.dumps([scene["start_ms"], scene["end_ms"], scene.get("roi")]))
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]


def scene_oracles(video: Path, reference: Path, scenes: list[dict], cache: Path | None = None) -> dict[int, float]:
    """The oracle of every judged scene of a run (index in `scenes` -> value), from the cache when it was measured."""
    cache = cache or CACHE
    acts = json.loads(reference.read_text(encoding="utf-8"))["actions"]
    ref_t, ref_pos = np.array([a["at"] for a in acts], float), np.array([a["pos"] for a in acts], float)
    out: dict[int, float] = {}
    for k, scene in enumerate(scenes):
        if not eligible(scene, ref_t, ref_pos):
            continue
        entry = cache / f"{_key(video, reference, scene)}.json"
        try:
            value = json.loads(entry.read_text(encoding="utf-8"))["oracle"]
        except (OSError, ValueError, KeyError):
            value = scene_oracle(video, scene, ref_t, ref_pos)
            try:
                cache.mkdir(parents=True, exist_ok=True)
                tmp = entry.with_name(f"{entry.stem}.{os.getpid()}.tmp")
                tmp.write_text(json.dumps({"oracle": value}), encoding="utf-8")
                os.replace(tmp, entry)
            except OSError:
                pass
        if value is not None:
            out[k] = value
    return out


def undecidable_spans(scenes: list[dict], oracles: dict[int, float]) -> list[tuple[float, float]]:
    """Time spans (ms) of the judged scenes whose oracle is below DECIDABLE_MIN."""
    return [(float(scenes[k]["start_ms"]), float(scenes[k]["end_ms"])) for k, v in oracles.items() if v < DECIDABLE_MIN]
