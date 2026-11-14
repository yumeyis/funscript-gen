"""Offline: is "the script is not a function of the picture" (appearance_signal.py's knn oracle) an artefact of the
very small grey pictures (32x32 region, 48x27 frame)? (2026-11-14)

Takes the per-scene rows of an appearance_signal.py run and recomputes the knn oracle, for the scenes it called
undecidable (flow |r| < 0.3 and knn < 0.5 in both pictures) and for a same-size control of decidable ones, at larger
sizes: region SIDEx SIDE and the whole frame 2*SIDE x SIDE*9/16*2, up to 320 px wide (the frames the pipeline reads).

usage: uv run python scripts/experiments/knn_resolution.py APP.json OUT.json [--workers 5]
Never give it the held-out groups (the rows carry only dev, test, dev2).
"""

import json
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from appearance_signal import FPS, detrend, knn_oracle  # noqa: E402

SIDES = (32, 64, 128)


def _clip(task):
    import cv2

    cv2.setNumThreads(1)
    from funscript_gen.validate import clips, load_manifest
    from funscript_gen.video.decoder import iter_frames

    run, name, wanted = task
    c = clips(load_manifest(), name)[0]
    scenes = json.load(open(Path(run) / "default" / f"{name}.debug.json"))["scenes"]
    acts = json.load(open(c.reference))["actions"]
    mt, mp = np.array([a["at"] for a in acts], float), np.array([a["pos"] for a in acts], float)
    rows = []
    for k, label in wanted:
        s = scenes[k]
        t0, t1 = s["start_ms"], s["end_ms"]
        x1, y1, x2, y2 = s["roi"] or (0.0, 0.0, 1.0, 1.0)
        ts, pics = [], {side: ([], []) for side in SIDES}
        for f in iter_frames(c.video, target_fps=FPS, max_side=320, start_ms=t0, end_ms=t1):
            if f.t_ms >= t1:
                break
            g = cv2.cvtColor(f.image, cv2.COLOR_BGR2GRAY)
            h, w = g.shape
            crop = g[int(y1 * h): max(int(y2 * h), int(y1 * h) + 2), int(x1 * w): max(int(x2 * w), int(x1 * w) + 2)]
            for side in SIDES:
                pics[side][0].append(cv2.resize(crop, (side, side), interpolation=cv2.INTER_AREA))
                pics[side][1].append(cv2.resize(g, (side * 3 // 2, side * 27 // 48 * 3 // 2), interpolation=cv2.INTER_AREA))
            ts.append(f.t_ms)
        t = np.array(ts)
        ref = detrend(np.interp(t, mt, mp))
        row = dict(clip=name, scene=k, label=label)
        for side in SIDES:
            row[str(side)] = [knn_oracle(np.stack(p), ref) for p in pics[side]]  # [region, frame]
        rows.append(row)
    return rows


def report(rows: list[dict]) -> None:
    for label in ("undecided", "control"):
        g = [r for r in rows if r["label"] == label]
        print(f"{label}: {len(g)} scenes")
        for side in SIDES:
            best = [max(r[str(side)]) for r in g]
            print(f"  side {side:3d}: median best-of-two knn {np.median(best):.2f}, >=0.5: {np.mean([b >= 0.5 for b in best]):.0%}")


if __name__ == "__main__":
    app, out = sys.argv[1:3]
    workers = int(sys.argv[sys.argv.index("--workers") + 1]) if "--workers" in sys.argv else 5
    run = "out/runs/full-1112"
    rows0 = json.load(open(app))
    assert not any(r["group"].startswith("holdout") for r in rows0)
    best = lambda r: max(r["roi"]["knn"], r["all"]["knn"])  # noqa: E731
    und = [r for r in rows0 if abs(r["flow"]) < 0.3 and best(r) < 0.5]
    rng = np.random.default_rng(0)
    dec = [r for r in rows0 if best(r) >= 0.5]
    control = [dec[i] for i in rng.choice(len(dec), 30, replace=False)]
    jobs: dict[str, list] = {}
    for label, rs in (("undecided", und), ("control", control)):
        for r in rs:
            jobs.setdefault(r["clip"], []).append((r["scene"], label))
    rows = []
    with Pool(workers) as pool:
        for part in pool.imap_unordered(_clip, [(run, n, w) for n, w in jobs.items()]):
            rows += part
            print(len(rows), "scenes", flush=True)
    Path(out).write_text(json.dumps(rows))
    report(rows)
