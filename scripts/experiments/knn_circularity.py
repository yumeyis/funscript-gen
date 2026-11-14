"""Offline: can knn_out (is the measured signal a function of the picture?) choose among candidate position signals?
No: a picture's principal component is a function of the pictures by construction, so its knn_out is high whatever the
script does (2026-11-14, PLAN accuracy review M1/M2). Prints, for 8 scenes the optical flow misses although the
pictures decide the script, the knn_out of the flow signal and of the pictures' first three components.

usage: uv run python scripts/experiments/knn_circularity.py   (edit APP: the rows of an appearance_signal.py run)
"""
import json, sys
import numpy as np
sys.path.insert(0, "scripts/experiments")
from appearance_signal import components, knn_oracle, detrend, lag_corr, FPS, SIDE
from funscript_gen.validate import clips, load_manifest
from funscript_gen.video.decoder import iter_frames
import cv2
rows = json.load(open("app2.json"))
low = [r for r in rows if abs(r["flow"]) < 0.3 and max(r["roi"]["knn"], r["all"]["knn"]) >= 0.5][:8]
for r in low:
    c = clips(load_manifest(), r["clip"])[0]
    s = json.load(open(f"out/runs/full-1112/default/{r['clip']}.debug.json"))["scenes"][r["scene"]]
    x1, y1, x2, y2 = s["roi"] or (0, 0, 1, 1)
    ts, pics = [], []
    for f in iter_frames(c.video, target_fps=FPS, max_side=320, start_ms=s["start_ms"], end_ms=s["end_ms"]):
        if f.t_ms >= s["end_ms"]: break
        g = cv2.cvtColor(f.image, cv2.COLOR_BGR2GRAY); h, w = g.shape
        pics.append(cv2.resize(g[int(y1*h):max(int(y2*h), int(y1*h)+2), int(x1*w):max(int(x2*w), int(x1*w)+2)], (SIDE, SIDE), interpolation=cv2.INTER_AREA)); ts.append(f.t_ms)
    pics = np.stack(pics); pcs = components(pics)
    flow = detrend(np.interp(ts, s["t_ms"], np.nan_to_num(np.array(s["raw"], float))))
    print(r["clip"], r["scene"], "flow knn_out %.2f" % knn_oracle(pics, flow), "pc1..3 knn_out", ["%.2f" % knn_oracle(pics, detrend(pcs[:, j])) for j in range(3)])
