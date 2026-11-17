"""The motion inside the penis's box: the sums the roll axis (roll.py) measures the penis's axis from.

Where a scan sees the penis (boxes at one per second), the frames of those stretches are decoded at `fps` and dense
Farneback flow is computed between neighbouring ones (a frame at most FLOW_WIDTH wide, the pipeline's parameters). In
each frame pair the flow inside the penis's box (grown by `grow`) without the camera's motion (the median flow outside
the box) is summed to (n, sum x, sum y, sum xx, sum xy, sum yy): the pieces of an orientation tensor that add up over
a window of frames (roll.motion_windows), so the window length and the gates stay render settings. PLAN 2026-11-17
(scripts/experiments/penis_flow_axis.py): the axis from these sums agrees with the penis-to-vulva box axis to a
median 5.7 degrees (the two measure different lines; their changes within a scene differ by 2.2 degrees) and exists for
about 4 times as much of the strokes' time, at 0.6 CPU seconds per second of video in the stretches (10 fps).
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

import cv2
import numpy as np

from funscript_gen.paths import cache_dir
from funscript_gen.tracking.flow import FARNEBACK, farneback
from funscript_gen.video.decoder import iter_frames

FLOW_WIDTH = 480  # frames are scaled to at most this wide (as the pipeline's flow)
MIN_FRAME = 16  # px: the scaled frame is at least this high
CACHE_DIR: Path | None = cache_dir("roll-motion")
# one row per frame: the box (x1, y1, x2, y2 in the pixels of the boxes' frame) and the six sums
COLUMNS = 10


def box_stats(flow: np.ndarray, box: tuple[float, float, float, float], grow: float) -> np.ndarray | None:
    """The six sums (n, sum x, sum y, sum xx, sum xy, sum yy) of the flow's vectors inside `box` (x1, y1, x2, y2 in the
    flow's pixels) grown by `grow`, each without the camera's motion: the median flow outside the grown box, or the
    whole frame's median when the box takes more than 0.9 of the frame. None when the box holds under 2 x 2 pixels."""
    h, w = flow.shape[:2]
    x1, y1, x2, y2 = box
    cx, cy, bw, bh = (x1 + x2) / 2, (y1 + y2) / 2, (x2 - x1) * grow, (y2 - y1) * grow
    xa, xb = int(max(0, np.floor(cx - bw / 2))), int(min(w, np.ceil(cx + bw / 2)))
    ya, yb = int(max(0, np.floor(cy - bh / 2))), int(min(h, np.ceil(cy + bh / 2)))
    if xb - xa < 2 or yb - ya < 2:
        return None
    mask = np.ones((h, w), bool)
    mask[ya:yb, xa:xb] = False
    outside = flow[mask] if mask.mean() >= 0.1 else flow.reshape(-1, 2)
    v = flow[ya:yb, xa:xb].reshape(-1, 2) - np.median(outside, axis=0)
    x, y = v[:, 0], v[:, 1]
    return np.array([len(v), x.sum(), y.sum(), (x * x).sum(), (x * y).sum(), (y * y).sum()], float)


def penis_boxes(parts: tuple | None) -> tuple[np.ndarray, np.ndarray, tuple[int, int]]:
    """(times ms of the samples with a penis, their most confident penis box (x1, y1, x2, y2 in frame pixels), the
    boxes' frame size) of a part detection (times, boxes per frame, frame size)."""
    if not parts:
        return np.empty(0), np.empty((0, 4)), (0, 0)
    times, boxes, size = parts
    rows = [(t, max((b for b in f if b[1] == "penis"), key=lambda b: b[2])[0]) for t, f in zip(times, boxes)
            if any(b[1] == "penis" for b in f)]
    if not rows:
        return np.empty(0), np.empty((0, 4)), size
    return np.array([r[0] for r in rows], float), np.array([r[1] for r in rows], float), size


def stretches(t: np.ndarray, gap_ms: float, pad_ms: float) -> list[tuple[float, float]]:
    """The spans (ms) of the samples at `t` (sorted), joined across gaps up to `gap_ms` and padded by `pad_ms`."""
    out: list[list[float]] = []
    for x in t:
        if out and x - out[-1][1] <= gap_ms:
            out[-1][1] = float(x)
        else:
            out.append([float(x), float(x)])
    return [(a - pad_ms, b + pad_ms) for a, b in out]


def box_at(times: np.ndarray, boxes: np.ndarray, t_ms: float, step_ms: float) -> np.ndarray | None:
    """The penis box for a frame at `t_ms`: the union of the samples (`times`, `boxes` as penis_boxes) just before and
    just after it that are within 1.5 `step_ms` of it (the penis moves between two samples a second apart); None
    when there is none."""
    k = int(np.searchsorted(times, t_ms + 1.0, "right")) - 1
    near = [boxes[i] for i in (k, k + 1) if 0 <= i < len(times) and abs(times[i] - t_ms) <= 1.5 * step_ms]
    if not near:
        return None
    return np.array([min(b[0] for b in near), min(b[1] for b in near), max(b[2] for b in near), max(b[3] for b in near)])


def motion(video: str | Path, start_ms: float, end_ms: float, parts: tuple | None, fps: float = 10.0, grow: float = 1.2,
           gap_s: float = 2.5, pad_s: float = 0.2, max_side: int = 640, gpu: bool = False,
           stop: threading.Event | None = None) -> tuple[np.ndarray, np.ndarray, tuple[int, int]] | None:
    """(times ms, rows, frame size) of the motion in the penis box of start_ms..end_ms: one row per frame (at `fps`)
    that has a box and a previous frame, (x1, y1, x2, y2, n, sx, sy, sxx, sxy, syy) as COLUMNS says. `parts` is the
    scene's part detection (a sparse one is enough: box_at takes the union of the neighbouring samples); only the
    stretches where it sees the penis (samples up to `gap_s` apart are one) are decoded. None without a penis, without
    a frame, or once `stop` is set."""
    t, b, size = penis_boxes(parts)
    if not len(t) or not size[0]:
        return None
    step = float(np.median(np.diff(parts[0]))) if len(parts[0]) > 1 else 1000.0
    times: list[float] = []
    rows: list[np.ndarray] = []
    for a, z in stretches(t, gap_s * 1000.0, pad_s * 1000.0):
        prev = None
        for f in iter_frames(video, target_fps=fps, max_side=max_side, start_ms=max(a, start_ms), end_ms=min(z, end_ms)):
            if stop is not None and stop.is_set():
                return None
            h0, w0 = f.image.shape[:2]
            fw = min(FLOW_WIDTH, w0)
            fh = max(MIN_FRAME, round(h0 * fw / w0))
            gray = cv2.cvtColor(cv2.resize(f.image, (fw, fh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
            box = box_at(t, b, f.t_ms, step)
            if prev is not None and box is not None:
                sums = box_stats(farneback(prev, gray, gpu), tuple(box * (fw / size[0])), grow)
                if sums is not None:
                    times.append(f.t_ms)
                    rows.append(np.concatenate([box, sums]))
            prev = gray
    if not times:
        return None
    return np.array(times, float), np.array(rows, np.float32).reshape(-1, COLUMNS), (int(size[0]), int(size[1]))


def _cache_path(video: str | Path, start_ms: float, end_ms: float, parts: tuple | None, settings: dict) -> Path | None:
    if CACHE_DIR is None:
        return None
    try:
        st = Path(video).stat()
    except OSError:
        return None
    t, b, size = penis_boxes(parts)
    key = json.dumps([str(Path(video).resolve()), st.st_size, st.st_mtime_ns, start_ms, end_ms, settings, FLOW_WIDTH,
                      list(FARNEBACK), t.tolist(), b.tolist(), list(size)])
    return CACHE_DIR / f"{hashlib.sha256(key.encode()).hexdigest()}.npz"


def cached_motion(video: str | Path, start_ms: float, end_ms: float, parts: tuple | None, fps: float = 10.0,
                  grow: float = 1.2, gap_s: float = 2.5, pad_s: float = 0.2, gpu: bool = False,
                  stop: threading.Event | None = None) -> tuple[np.ndarray, np.ndarray, tuple[int, int]] | None:
    """`motion` through the disk cache (CACHE_DIR), keyed by the video file, the span, the boxes, the settings and
    whether the flow ran on the GPU (its fields differ a little). A run stopped early is not stored; neither is a
    scene without any motion (cheap to find out: no penis box)."""
    settings = {"fps": fps, "grow": grow, "gap_s": gap_s, "pad_s": pad_s, "gpu": gpu}
    path = _cache_path(video, start_ms, end_ms, parts, settings)
    if path is not None and path.exists():
        try:
            with np.load(path) as data:
                return data["t"], data["rows"], (int(data["size"][0]), int(data["size"][1]))
        except (OSError, ValueError, KeyError):
            pass  # unreadable: compute again
    found = motion(video, start_ms, end_ms, parts, fps, grow, gap_s, pad_s, gpu=gpu, stop=stop)
    if found is not None and path is not None and not (stop is not None and stop.is_set()):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp.npz")
        np.savez_compressed(tmp, t=found[0], rows=found[1], size=np.array(found[2]))
        os.replace(tmp, path)
    return found
