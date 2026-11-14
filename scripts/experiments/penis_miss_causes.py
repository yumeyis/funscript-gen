"""Offline: why does the part detector not see a penis in the scenes whose direction is wrong? (2026-11-14, S1)

For each dev2 scene with the wrong direction (scene r <= -0.3 against the hand-made script, optical flow, not skipped)
the whole scene is read at 3 fps and the part detector runs at a very low threshold (0.02). Per scene the best penis
and pussy confidence of each frame gives, for the penis: the share of frames at the model's threshold (0.238, what
the scan uses), at 0.15 (part_conf), and at 0.05; and the scene's best confidence. Scenes then fall in
  seen      the penis shows in >= 25% of the frames at 0.238 (the scan finds it)
  weak      not seen, but >= 25% of the frames reach 0.05: a lower threshold or a better model would find it
  absent    best confidence < 0.05 in almost all frames: nothing the detector takes for a penis (hidden, mosaic,
            an angle or style it was not trained on, or there is none in the picture)
It looks at numbers only. usage: uv run python scripts/experiments/penis_miss_causes.py OUT_RUN OUT.json [--workers 3]
Never give it the held-out groups.
"""

import json
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np

FPS = 3.0
CONF = 0.02
SHARE = 0.25


def _clip(task):
    run, name = task
    from funscript_gen.tracking.parts import PartDetector, detect_span
    from funscript_gen.validate import clips, load_manifest

    c = clips(load_manifest(), name)[0]
    res = json.load(open(Path(run) / "results.json"))["configs"]["default"]["clips"][name]["scenes"]
    debug = json.load(open(Path(run) / "default" / f"{name}.debug.json"))["scenes"]
    det = PartDetector(threads=1, gpu=False)
    rows = []
    for r, d in zip(res, debug, strict=True):
        if r["mode"] != "flow" or d.get("skip") or d.get("rest") or r["r"] is None or r["r"] > -0.3:
            continue
        times, boxes, size = detect_span(det, c.video, d["start_ms"], d["end_ms"], FPS, conf=CONF)
        best = lambda label: np.array([max([b[2] for b in fr if b[1] == label] or [0.0]) for fr in boxes])  # noqa: E731
        pen, pus = best("penis"), best("pussy")
        rows.append(dict(clip=name, scene=r["i"], sec=(d["end_ms"] - d["start_ms"]) / 1000, r=r["r"], frames=len(boxes),
                         found=bool(d.get("parts_found")), pen_238=float(np.mean(pen >= 0.238)) if len(pen) else 0.0,
                         pen_15=float(np.mean(pen >= 0.15)) if len(pen) else 0.0,
                         pen_05=float(np.mean(pen >= 0.05)) if len(pen) else 0.0, pen_max=float(pen.max()) if len(pen) else 0.0,
                         pus_238=float(np.mean(pus >= 0.238)) if len(pus) else 0.0, pus_05=float(np.mean(pus >= 0.05)) if len(pus) else 0.0))
    return rows


def kind(r: dict) -> str:
    return "seen" if r["pen_238"] >= SHARE else "weak" if r["pen_05"] >= SHARE else "absent"


def report(rows: list[dict]) -> None:
    print(f"{len(rows)} wrong-direction scenes")
    for k in ("seen", "weak", "absent"):
        g = [r for r in rows if kind(r) == k]
        print(f"  {k:7s} {len(g):3d} scenes, {sum(r['sec'] for r in g):6.0f} s, median length {np.median([r['sec'] for r in g] or [0]):.1f} s,"
              f" pussy seen (>= 0.238 in {SHARE:.0%} of frames) in {sum(r['pus_238'] >= SHARE for r in g)}")
    print("  weak scenes at 0.15 (the pipeline's part_conf):", sum(r["pen_15"] >= SHARE for r in rows if kind(r) == "weak"))
    for r in sorted(rows, key=lambda r: -r["pen_05"]):
        print(f"    {r['clip']:6s}#{r['scene']:<3d} {r['sec']:5.1f}s r {r['r']:+.2f} pen share @.238 {r['pen_238']:.2f} @.15 {r['pen_15']:.2f}"
              f" @.05 {r['pen_05']:.2f} max {r['pen_max']:.2f} | pussy @.238 {r['pus_238']:.2f} | {kind(r)}")


if __name__ == "__main__":
    from funscript_gen.validate import clips, load_manifest

    run, out = sys.argv[1:3]
    workers = int(sys.argv[sys.argv.index("--workers") + 1]) if "--workers" in sys.argv else 3
    names = [c.name for c in clips(load_manifest(), "dev2")]
    assert not any(c.group.startswith("holdout") for c in clips(load_manifest(), "dev2"))
    rows = []
    with Pool(workers) as pool:
        for part in pool.imap_unordered(_clip, [(run, n) for n in names]):
            rows += part
    Path(out).write_text(json.dumps(rows))
    report(rows)
