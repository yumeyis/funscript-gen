"""N1 (PLAN 2026-11-16): can a learned ranker find the wrong-direction scenes sooner than the preview's order?

Per flow scene with actions (the rows `validate.review_cost` orders) it builds features from the debug data of a run,
labels the scenes that follow or mirror the hand-made script (|r| >= 0.3) as right (r > 0) or wrong (r < 0), fits an
L2 logistic regression and scores every scene of a clip out of fold (leave one source series out). Reports, per
group, the AUC on the labelled scenes and `fix_top` (wrong scenes among the first quarter of each clip's scenes, in
ranking order) against the current order and a random order. Nothing is written back to the pipeline.

    uv run python scripts/experiments/direction_ranker.py out/runs/full-1112/default dev,test,dev2
"""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

import numpy as np
from scipy.signal import find_peaks

from funscript_gen.export.funscript import Funscript
from funscript_gen.report import CLEAR_MARGIN, STRONG_ASYM, WEAK_ASYM
from funscript_gen.validate import SIGN_MIN_R, clips, load_manifest, scene_scores

FEATURES = [
    "margin", "asym", "abs_asym", "audio", "has_audio", "part", "has_part", "asym_flipped", "part_flipped",
    "log_dur", "has_tempo", "tempo", "strokes", "log_strokes", "flow_std", "parts_found", "people", "penis_visible",
    "penis_complete", "glans_visible", "ai_conf", "roi_area", "mixed",
]


def confidence(sc: dict, row: dict) -> str:
    """`report.direction_confidence` rebuilt from the debug data (runs before 2026-11-12 do not store it)."""
    if sc.get("confidence") is not None and sc.get("confidence") != "":
        return sc["confidence"]
    if sc.get("skip") or sc.get("rest") or sc.get("mode") != "flow" or not sc.get("smooth") or not row["out_tps"]:
        return ""
    asym = abs(sc.get("asym") or 0.0)
    if sc.get("part_sign") is not None or sc.get("part_flipped") or sc.get("asym_flipped") or asym >= STRONG_ASYM:
        return "high"
    if asym >= WEAK_ASYM or (sc.get("sign_margin") or 0.0) >= CLEAR_MARGIN:
        return "medium"
    return "low"


def features(sc: dict, row: dict) -> list[float]:
    smooth = np.array([v for v in sc.get("smooth") or [] if v is not None], float)
    raw = np.array([v for v in sc.get("raw") or [] if v is not None], float)
    dur = max((sc["end_ms"] - sc["start_ms"]) / 1000, 0.1)
    peaks = len(find_peaks(smooth, prominence=0.2 * (np.ptp(smooth) or 1))[0]) if len(smooth) > 3 else 0
    an = sc.get("analysis") or {}
    roi = sc.get("roi") or [0, 0, 0, 0]
    asym, audio, part = sc.get("asym"), sc.get("audio_sign"), sc.get("part_sign")
    margin = abs(sc.get("sign_margin") or 0.0)
    return [
        margin, asym or 0.0, abs(asym or 0.0), audio or 0.0, float(audio is not None), part or 0.0, float(part is not None),
        float(bool(sc.get("asym_flipped"))), float(bool(sc.get("part_flipped"))),
        math.log(dur), float(sc.get("tempo_hz") is not None), sc.get("tempo_hz") or 0.0, float(peaks), math.log1p(peaks),
        float(raw.std()) if len(raw) else 0.0, float(bool(sc.get("parts_found"))),
        float(an.get("people_count") or 0), float(bool((sc.get("decisions") or [{}])[0].get("penis_visible"))),
        float(bool((sc.get("decisions") or [{}])[0].get("penis_complete"))),
        float(bool((sc.get("decisions") or [{}])[0].get("glans_visible"))),
        float((sc.get("decisions") or [{}])[0].get("confidence") or 0.0),
        float(max(roi[2] - roi[0], 0) * max(roi[3] - roi[1], 0)),
        float(row["flipped"] is True),
    ]


def fit(x: np.ndarray, y: np.ndarray, w: np.ndarray, lam: float, iters: int = 50) -> np.ndarray:
    """L2 logistic regression by Newton steps; returns the weights (last = intercept)."""
    xb = np.hstack([x, np.ones((len(x), 1))])
    beta = np.zeros(xb.shape[1])
    reg = lam * np.eye(xb.shape[1])
    reg[-1, -1] = 0.0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(xb @ beta, -30, 30)))
        grad = xb.T @ (w * (p - y)) + reg @ beta
        hess = (xb * (w * p * (1 - p))[:, None]).T @ xb + reg + 1e-6 * np.eye(len(beta))
        step = np.linalg.solve(hess, grad)
        beta -= step
        if np.abs(step).max() < 1e-6:
            break
    return beta


def predict(beta: np.ndarray, x: np.ndarray) -> np.ndarray:
    return np.hstack([x, np.ones((len(x), 1))]) @ beta


def auc(score: np.ndarray, y: np.ndarray) -> float:
    pos, neg = score[y == 1], score[y == 0]
    if not len(pos) or not len(neg):
        return float("nan")
    cmp = (pos[:, None] > neg[None, :]).mean() + 0.5 * (pos[:, None] == neg[None, :]).mean()
    return float(cmp)


def current_key(row: dict) -> tuple:
    tier = {"low": 1, "medium": 2, "high": 3}
    return (0 if row.get("marked") else tier[row["confidence"]], abs(row.get("sign_margin") or 0.0))


def main() -> None:
    run = Path(sys.argv[1])
    selection = sys.argv[2] if len(sys.argv) > 2 else "dev,test,dev2"
    lam = float(sys.argv[3]) if len(sys.argv) > 3 else 3.0
    rows: list[dict] = []
    for clip in clips(load_manifest(), selection):
        out = run / f"{clip.name}.funscript"
        debug = run / f"{clip.name}.debug.json"
        if not out.exists() or not debug.exists():
            continue
        scenes = json.loads(debug.read_text(encoding="utf-8"))["scenes"]
        scored = scene_scores(Funscript.load(clip.reference), Funscript.load(out), scenes)
        for sc, row in zip(scenes, scored):
            conf = confidence(sc, row)
            if not conf:
                continue
            sc["confidence"] = conf
            r = row["r"]
            label = -1 if r is None or not math.isfinite(r) or abs(r) < SIGN_MIN_R else int(r < 0)
            rows.append({"clip": clip.name, "series": re.match(r"[A-Za-z]+", clip.name).group(), "group": clip.group,
                         "x": features(sc, row), "y": label, "dur": sc["end_ms"] - sc["start_ms"],
                         "cur": current_key(row | {"confidence": sc["confidence"], "marked": bool(
                             (sc.get("asym_hint") or sc.get("sign_doubt")) and not sc.get("flipped")),
                             "sign_margin": sc.get("sign_margin")})})
    x = np.array([r["x"] for r in rows])
    y = np.array([r["y"] for r in rows])
    series = np.array([r["series"] for r in rows])
    dur = np.array([r["dur"] for r in rows]) / 1000
    mu, sd = x.mean(axis=0), x.std(axis=0) + 1e-9
    xs = (x - mu) / sd
    oof = np.zeros(len(rows))
    for s in sorted(set(series)):
        test = series == s
        train = ~test & (y >= 0)
        if train.sum() < 20 or y[train].min() == y[train].max():
            continue
        w = np.sqrt(dur[train])
        beta = fit(xs[train], y[train].astype(float), w / w.mean(), lam)
        oof[test] = predict(beta, xs[test])
    n_lab, n_wrong = int((y >= 0).sum()), int((y == 1).sum())
    print(f"{len(rows)} scenes, {n_lab} labelled (|r| >= {SIGN_MIN_R}), {n_wrong} wrong ({n_wrong / n_lab:.0%}), lambda {lam}")
    lab = y >= 0
    cur_score = np.array([-(r["cur"][0] * 10 + min(r["cur"][1], 9.9)) for r in rows])  # higher = looked at sooner
    print(f"AUC (wrong vs right, labelled scenes)  current order {auc(cur_score[lab], y[lab]):.3f}   ranker {auc(oof[lab], y[lab]):.3f}")
    for g in ["all"] + sorted({r["group"] for r in rows}):
        sel = np.array([g == "all" or r["group"] == g for r in rows])
        tot = {"wrong": 0, "cur": 0, "new": 0, "rand": 0.0, "checks_cur": 0, "checks_new": 0, "scenes": 0}
        for clip in sorted({r["clip"] for r, k in zip(rows, sel) if k}):
            idx = np.array([i for i, r in enumerate(rows) if r["clip"] == clip])
            q = -(-len(idx) // 4)
            wrong = y[idx] == 1
            if not wrong.any():
                continue
            order_cur = np.lexsort((np.array([rows[i]["cur"][1] for i in idx]), np.array([rows[i]["cur"][0] for i in idx])))
            order_new = np.argsort(-oof[idx], kind="stable")
            for key, order in (("cur", order_cur), ("new", order_new)):
                rank = np.empty(len(idx), int)
                rank[order] = np.arange(1, len(idx) + 1)
                tot[key] += int((wrong & (rank <= q)).sum())
                tot["checks_" + key] += int(rank[wrong].max())
            tot["wrong"] += int(wrong.sum())
            tot["rand"] += wrong.sum() * q / len(idx)
            tot["scenes"] += len(idx)
        if tot["wrong"]:
            print(f"{g:>8}: wrong {tot['wrong']:>3}  in first quarter: current {tot['cur']:>3} ({tot['cur'] / tot['wrong']:.0%})  "
                  f"ranker {tot['new']:>3} ({tot['new'] / tot['wrong']:.0%})  random {tot['rand']:.0f} ({tot['rand'] / tot['wrong']:.0%})"
                  f"   scenes to check to find the last one: current {tot['checks_cur']} ranker {tot['checks_new']} of {tot['scenes']}")
    beta = fit(xs[lab], y[lab].astype(float), np.ones(lab.sum()), lam)
    top = np.argsort(-np.abs(beta[:-1]))[:8]
    print("largest weights (all labelled scenes, standardised):", ", ".join(f"{FEATURES[i]} {beta[i]:+.2f}" for i in top))


if __name__ == "__main__":
    main()
