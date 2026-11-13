"""Offline: can scenes of one video that show the same drawings share one direction decision? (2026-11-14)

Animation reuses its loops: after a cut-away the same drawings come back. The direction of a scene is decided from that
scene alone, and short scenes hold too few strokes for any cue. Here two scenes of different shots are linked when their
frames match (10 fps, 48x27 grey thumbnails: for each frame the best picture correlation in the other scene; the link's
similarity is the smaller of the two medians). The outputs of two linked scenes are then compared at matched frames: the
same drawing should be the same position, so a negative correlation means exactly one of the two is upside down. That
uses the pictures, not the flow pattern (whose cosine did not predict opposite pairs, 2026-10-29).

Reported: how many scenes have a link; how often the matched-frame comparison agrees with the hand-made script
(sign of r_a * r_b, both |r| >= 0.3); and a simulation: in each group of linked scenes the minority (by duration) is
flipped to agree with the majority.

usage: uv run python scripts/experiments/scene_links.py OUT_RUN CLIPS OUT.json [--workers 4]
       uv run python scripts/experiments/scene_links.py report OUT.json [--sim 0.9] [--match 0.95]
Never give it the held-out groups.
"""

import json
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np

SIMS = (0.8, 0.9, 0.95)


def _clip(task):
    import cv2

    cv2.setNumThreads(1)
    from funscript_gen.pipeline import load_analysis
    from funscript_gen.validate import clips, load_manifest
    from funscript_gen.video.decoder import iter_frames

    run, name = task
    c = clips(load_manifest(), name)[0]
    base = Path(run) / "default"
    scored = json.load(open(Path(run) / "results.json"))["configs"]["default"]["clips"][name]["scenes"]
    plans = load_analysis(base / f"{name}.analysis.pkl").plans
    acts = json.load(open(base / f"{name}.funscript"))["actions"]
    ot, op = np.array([a["at"] for a in acts], float), np.array([a["pos"] for a in acts], float)
    ts, thumbs = [], []
    for f in iter_frames(c.video, target_fps=10.0, max_side=160):
        g = cv2.resize(cv2.cvtColor(f.image, cv2.COLOR_BGR2GRAY), (48, 27), interpolation=cv2.INTER_AREA)
        x = g.astype(np.float32).ravel()
        x -= x.mean()
        thumbs.append(x / max(float(np.linalg.norm(x)), 1e-6))
        ts.append(f.t_ms)
    t, x = np.array(ts), np.stack(thumbs)
    pos = np.interp(t, ot, op) if len(ot) > 1 else np.zeros(len(t))
    scenes, shot = [], -1
    for plan, s in zip(plans, scored):
        if not plan.scene.continued:
            shot += 1
        sel = (t >= s["start_ms"]) & (t < s["end_ms"])
        if s["mode"] != "flow" or plan.skip or sel.sum() < 8:
            continue
        scenes.append(dict(i=s["i"], shot=shot, sec=(s["end_ms"] - s["start_ms"]) / 1000, r=s.get("r"),
                           idx=np.flatnonzero(sel)))
    links = []
    for a in range(len(scenes)):
        for b in range(a + 1, len(scenes)):
            A, B = scenes[a], scenes[b]
            if A["shot"] == B["shot"]:
                continue
            cm = x[A["idx"]] @ x[B["idx"]].T
            sim = float(min(np.median(cm.max(axis=1)), np.median(cm.max(axis=0))))
            if sim < SIMS[0]:
                continue
            link = dict(a=a, b=b, sim=sim)
            for thr in (0.9, 0.95, 0.98):
                ok = cm.max(axis=1) >= thr
                pa, pb = pos[A["idx"]][ok], pos[B["idx"]][cm.argmax(axis=1)][ok]
                good = ok.sum() >= 8 and pa.std() > 2 and pb.std() > 2
                link[f"c{thr}"] = float(np.corrcoef(pa, pb)[0, 1]) if good else None
            links.append(link)
    for s in scenes:
        del s["idx"]
    return dict(clip=name, group=c.group, scenes=scenes, links=links)


def report(path: str, sim: float, match: float) -> None:
    data = json.load(open(path))
    key = f"c{match}"
    for group in ("dev", "test", "dev2", None):
        clips_ = [d for d in data if group is None or d["group"] == group]
        n = short = wrong = n_l = short_l = wrong_l = 0
        agree = pairs = same = 0
        fixed = broke = moved = 0
        for d in clips_:
            sc = d["scenes"]
            links = [e for e in d["links"] if e["sim"] >= sim]
            linked = {e["a"] for e in links} | {e["b"] for e in links}
            for k, s in enumerate(sc):
                is_wrong = s["r"] is not None and s["r"] <= -0.3
                n, short, wrong = n + 1, short + (s["sec"] < 4), wrong + is_wrong
                n_l, short_l, wrong_l = n_l + (k in linked), short_l + (s["sec"] < 4 and k in linked), wrong_l + (is_wrong and k in linked)
            usable = [e for e in links if e[key] is not None and abs(e[key]) >= 0.3]
            for e in usable:
                ra, rb = sc[e["a"]]["r"], sc[e["b"]]["r"]
                if ra is None or rb is None or abs(ra) < 0.3 or abs(rb) < 0.3:
                    continue
                pairs += 1
                same += ra * rb > 0
                agree += (e[key] > 0) == (ra * rb > 0)
            # groups: spanning tree over the strongest comparisons, each scene's orientation relative to its root
            orient: dict[int, tuple[int, int]] = {}
            for e in sorted(usable, key=lambda e: -abs(e[key])):
                a, b, sgn = e["a"], e["b"], 1 if e[key] > 0 else -1
                ra, oa = orient.setdefault(a, (a, 1))
                rb, ob = orient.setdefault(b, (b, 1))
                if ra != rb:  # merge b's group into a's
                    flip = oa * sgn * ob
                    for k, (r0, o0) in list(orient.items()):
                        if r0 == rb:
                            orient[k] = (ra, o0 * flip)
            groups: dict[int, list[tuple[int, int]]] = {}
            for k, (r0, o0) in orient.items():
                groups.setdefault(r0, []).append((k, o0))
            for members in groups.values():
                vote = sum(sc[k]["sec"] * o for k, o in members)
                for k, o in members:
                    if o * vote < 0:  # the minority is flipped
                        moved += 1
                        r = sc[k]["r"]
                        if r is not None and abs(r) >= 0.3:
                            fixed, broke = fixed + (r < 0), broke + (r > 0)
        pct = lambda a, b: f"{a}/{b} ({a / b:.0%})" if b else "0/0"  # noqa: E731
        print(f"{group or 'all':5s} scenes with a link: {pct(n_l, n)}; shorter than 4 s {pct(short_l, short)}; "
              f"wrong way {pct(wrong_l, wrong)} | comparison agrees with the script {pct(agree, pairs)} "
              f"(pairs the same way: {pct(same, pairs)}) | majority flip: {moved} scenes flipped, fixed {fixed}, broke {broke}")


if __name__ == "__main__":
    if sys.argv[1] == "report":
        arg = lambda name, default: float(sys.argv[sys.argv.index(name) + 1]) if name in sys.argv else default  # noqa: E731
        report(sys.argv[2], arg("--sim", 0.9), arg("--match", 0.95))
    else:
        from funscript_gen.validate import clips, load_manifest

        run, selection, out = sys.argv[1:4]
        workers = int(sys.argv[sys.argv.index("--workers") + 1]) if "--workers" in sys.argv else 4
        chosen = clips(load_manifest(), selection)
        assert not any(c.group.startswith("holdout") for c in chosen), "held-out clips"
        rows = []
        with Pool(workers) as pool:
            for part in pool.imap_unordered(_clip, [(run, c.name) for c in chosen]):
                rows.append(part)
                print(part["clip"], len(part["scenes"]), "scenes", len(part["links"]), "links", flush=True)
        Path(out).write_text(json.dumps(rows))
        for sim in SIMS:
            print(f"-- similarity >= {sim}")
            report(out, sim, 0.95)
