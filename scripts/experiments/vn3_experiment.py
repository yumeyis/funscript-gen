"""Offline experiments for VN3 (PLAN 2026-11-18): APC prefix-cache benchmark, stroke-range ablation,
RegionPick variants (second fallback, matching Frame labels, 372px panel without double resize, CoT schema),
and SceneAnalysis slim/merged schemas.

Never touches ~/.cache/funscript-gen/ai/ for writing (uses out/vn3/cache/<variant>/).
Refuses any held-out clips (holdout, holdout2, holdout3).

Usage:
  uv run python scripts/experiments/vn3_experiment.py --bench-apc
  uv run python scripts/experiments/vn3_experiment.py --ablate-range
  uv run python scripts/experiments/vn3_experiment.py --test-region-pick
  uv run python scripts/experiments/vn3_experiment.py --test-scene-schema
  uv run python scripts/experiments/vn3_experiment.py --all
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import pathlib
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field

if os.name != "nt":
    pathlib.WindowsPath = pathlib.PureWindowsPath  # allow analyses saved on Windows

from funscript_gen.ai.base import LabeledImage, ProviderError  # noqa: E402
from funscript_gen.ai.cache import ResponseCache  # noqa: E402
from funscript_gen.ai.openai_compat import OpenAICompatProvider, encode_jpeg  # noqa: E402
from funscript_gen.ai.prompts import (  # noqa: E402
    REGION_PROMPT,
    BBox,
    RangeAnalysis,
    RegionPick,
    SceneAnalysis,
    Subject,
    bbox_to_unit,
    default_bbox_format,
)
from funscript_gen.ai.regions import MAX_KEYFRAMES, candidates  # noqa: E402
from funscript_gen.cli import parse_generate_args  # noqa: E402
from funscript_gen.config import Settings  # noqa: E402
from funscript_gen.options import build, for_analysis  # noqa: E402
from funscript_gen.pipeline import (  # noqa: E402
    _pieces,
    load_analysis,
    render,
)
from funscript_gen.report import debug_data  # noqa: E402
from funscript_gen.signal.audio import periodicity  # noqa: E402
from funscript_gen.signal.process import analyze  # noqa: E402
from funscript_gen.tracking.flow import MIN_AMPLITUDE_PX, FlowTracker, integrate, sample_rate  # noqa: E402
from funscript_gen.tracking.metrics import Roi  # noqa: E402
from funscript_gen.validate import Clip, bootstrap_delta, clips, load_manifest, score  # noqa: E402
from funscript_gen.video.decoder import iter_frames  # noqa: E402
from funscript_gen.video.scenes import Scene, detect_scenes  # noqa: E402

BASELINE_RUN = Path("out/runs/full-1112")
DEV3_RUN = Path("out/runs/dev3-ai")
OUT_DIR = Path("out/vn3")
CACHE_ROOT = OUT_DIR / "cache"
SIGNAL_CACHE_DIR = OUT_DIR / "cand_signals"

METRICS = ("f1", "f1_upright", "r100")
HEADS = {"f1": "F1", "f1_upright": "F1u", "r100": "r"}


# --- Custom experimental schemas & prompts --------------------------------------------------------------------------


class RegionPickCoT(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observation: str = Field(
        description="Brief note (under 20 words) naming which region numbers show the contact point where the two bodies touch, vs background or other parts"
    )
    best: int = Field(description="number of the region that best contains the contact point")
    second: int = Field(description="second-best region number")


REGION_PROMPT_COT = """\
The first images are frames from one continuous shot of a video, in time order. The following \
images are sheets of numbered candidate regions. Each numbered panel is one region cut out of those \
frames, as a 2x2 grid (top-left = first frame, then top-right, bottom-left, bottom-right).
A motion-tracking tool will measure the repeated back-and-forth movement between the two people \
inside ONE of these regions. Pick the region that contains the point where the two bodies touch and \
move against each other, with as little other movement (other body parts, background) as possible.
Return JSON: observation = brief note (under 20 words) naming which region numbers show the contact point \
vs background or other parts, best = the number of that region, second = the next best region number."""


class SceneAnalysisSlim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    people_count: int = Field(ge=0)
    subjects: list[Subject] = Field(max_length=2, description="The two people whose relative motion matters, A first")
    focus_roi: BBox | None = Field(description="Region containing the interaction, or null")


SCENE_PROMPT_SLIM = """\
The images above are frames from one continuous shot of a video, in time order.
You are the analysis stage of a motion-tracking tool that converts the relative movement \
between two people into a 1-D position signal. Only describe geometry.

Return JSON with:
- people_count: number of people visible.
- subjects: the two people involved, A first (the one who moves more), each with a short \
visual description and a bounding box in the FIRST frame.
- focus_roi: box around the area where the relative movement happens, in the first frame, or null.

Bounding boxes use x1,y1,x2,y2 with coordinates normalized to 0..1000 \
(0,0 = top-left, 1000,1000 = bottom-right)."""


class SceneAnalysisMerged(BaseModel):
    model_config = ConfigDict(extra="forbid")
    people_count: int = Field(ge=0)
    subjects: list[Subject] = Field(max_length=2, description="The two people whose relative motion matters, A first")
    focus_roi: BBox | None = Field(description="Region containing the interaction, or null")
    penis_visible: bool = Field(description="the penis can be identified in at least one frame")
    penis_complete: bool = Field(description="the whole penis, from base to tip, is visible in at least one frame")
    glans_visible: bool = Field(description="the head of the penis (glans) is visible in at least one frame")


SCENE_PROMPT_MERGED = """\
The images above are frames from one continuous shot of a video, in time order.
You are the analysis stage of a motion-tracking tool that converts the relative movement \
between two people into a 1-D position signal. Only describe geometry and what is visible.

Return JSON with:
- people_count: number of people visible.
- subjects: the two people involved, A first (the one who moves more), each with a short \
visual description and a bounding box in the FIRST frame.
- focus_roi: box around the area where the relative movement happens, in the first frame, or null.
- penis_visible: whether the penis can be identified in at least one frame.
- penis_complete: whether the whole penis, from its base to its tip, is visible (not inside a body \
part, not hidden, not cut off by the frame edge) in at least one frame.
- glans_visible: whether the head of the penis (glans) is visible in at least one frame.

Bounding boxes use x1,y1,x2,y2 with coordinates normalized to 0..1000 \
(0,0 = top-left, 1000,1000 = bottom-right)."""


# --- Helpers ---------------------------------------------------------------------------------------------------------


def make_provider(variant: str | None, settings: Settings | None = None, enabled: bool = True) -> OpenAICompatProvider:
    s = settings or Settings()
    if enabled:
        assert variant is not None
        cache = ResponseCache(directory=CACHE_ROOT / variant, enabled=True)
    else:
        cache = ResponseCache(directory=OUT_DIR / "_nocache", enabled=False)
    return OpenAICompatProvider(
        s.vllm_base_url,
        s.vllm_api_key,
        s.vllm_model,
        image_max_side=s.vllm_image_max_side,
        timeout_s=s.vllm_timeout_s,
        cache=cache,
    )


def load_safe_clips(selection: str) -> tuple[dict, list[Clip]]:
    manifest = load_manifest()
    selected = clips(manifest, selection)
    assert not any(c.group.startswith("holdout") for c in selected), "Held-out clips are strictly forbidden"
    return manifest, selected


def load_base_analysis(clip: Clip, run_dir: Path = BASELINE_RUN):
    return load_analysis(run_dir / "default" / f"{clip.name}.analysis.pkl")


def score_result(clip: Clip, result) -> dict:
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / f"{clip.name}.funscript"
        dbg = out.with_suffix(".debug.json")
        result.funscript.save(out)
        dbg.write_text(json.dumps(debug_data(result)), encoding="utf-8")
        return score(clip.reference, out, dbg, False)


def render_and_score(clip: Clip, analysis, opts) -> dict:
    res = render(analysis, opts)
    sc = score_result(clip, res)
    return {
        "f1": sc["f1"],
        "f1_upright": sc.get("f1_upright"),
        "r100": sc["r100"],
        "sha": sc["sha"],
        "sign_ok": sc.get("sign_ok", 0),
        "sign_n": sc.get("sign_n", 0),
        "group": clip.group,
    }


def _mean(vals: list[float | None]) -> float:
    clean = [v for v in vals if v is not None and math.isfinite(v)]
    return float(np.mean(clean)) if clean else float("nan")


def compare_tables(name: str, scores: dict[str, dict], base: dict[str, dict], clip_list: list[Clip]) -> dict[str, Any]:
    groups = {}
    for g in ("dev", "test", "dev2", "dev3"):
        names = [c.name for c in clip_list if c.group == g and c.name in scores and c.name in base]
        if names:
            groups[g] = names
    all_names = [c.name for c in clip_list if c.name in scores and c.name in base]
    if all_names and list(groups.values()) != [all_names]:
        groups["all"] = all_names

    print(f"\n=== {name} ===")
    summary: dict[str, Any] = {}
    for g, names in groups.items():
        same = sum(scores[n]["sha"] == base[n]["sha"] for n in names)
        row: dict[str, Any] = {"n": len(names), "identical": same}
        parts = [f"{g:4s} ({len(names):2d}, same {same:2d}/{len(names):2d})"]
        for m in METRICS:
            a_vals = [scores[n].get(m) for n in names]
            b_vals = [base[n].get(m) for n in names]
            ma, mb = _mean(a_vals), _mean(b_vals)
            deltas = {
                n: float(scores[n][m] - base[n][m])
                for n in names
                if scores[n].get(m) is not None and base[n].get(m) is not None
                and math.isfinite(scores[n][m]) and math.isfinite(base[n][m])
            }
            bd = bootstrap_delta(deltas)
            if bd:
                dm, lo, hi, _ = bd
                up = sum(v > 0.01 for v in deltas.values())
                down = sum(v < -0.01 for v in deltas.values())
                row[m] = {"base": round(mb, 4), "mean": round(ma, 4), "delta": round(dm, 4),
                          "ci": [round(lo, 4), round(hi, 4)], "up": up, "down": down}
                parts.append(f"{HEADS[m]} {mb:.3f}->{ma:.3f} ({dm:+.3f} [{lo:+.3f},{hi:+.3f}] +{up}/-{down})")
            else:
                row[m] = {"base": round(mb, 4), "mean": round(ma, 4)}
                parts.append(f"{HEADS[m]} {mb:.3f}->{ma:.3f}")
        print("  " + " | ".join(parts))
        summary[g] = row
    return summary


def make_panel(frames: list[np.ndarray], roi: Roi, number: int, panel_side: int) -> np.ndarray:
    side = panel_side // 2
    tiles = []
    for f in frames[:MAX_KEYFRAMES]:
        h, w = f.shape[:2]
        x1, y1 = int(roi[0] * w), int(roi[1] * h)
        crop = f[y1:max(int(roi[3] * h), y1 + 1), x1:max(int(roi[2] * w), x1 + 1)]
        tiles.append(cv2.resize(crop, (side, side), interpolation=cv2.INTER_AREA))
    tiles += [np.zeros((side, side, 3), np.uint8)] * (MAX_KEYFRAMES - len(tiles))
    img = np.vstack([np.hstack(tiles[:2]), np.hstack(tiles[2:])])
    img = cv2.copyMakeBorder(img, 6, 6, 6, 6, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    cv2.rectangle(img, (6, 6), (70, 52), (0, 0, 0), -1)
    cv2.putText(img, str(number), (12, 44), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (255, 255, 255), 3)
    return img


def make_sheets(frames: list[np.ndarray], regions: list[Roi], panel_side: int) -> list[np.ndarray]:
    panels = [make_panel(frames, r, n, panel_side) for n, r in enumerate(regions, start=1)]
    out = []
    for k in range(0, len(panels), 4):
        group = panels[k:k + 4]
        group += [np.zeros_like(panels[0])] * (4 - len(group))
        out.append(np.vstack([np.hstack(group[:2]), np.hstack(group[2:])]))
    return out


def roi_key(roi: Roi) -> str:
    raw = ",".join(f"{v:.6f}" for v in roi)
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def _flow_scene(video: Path, plans, scene_idx: int, rois: list[Roi], fps: float = 30.0) -> dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, float]]:
    """Compute FlowTracker once for one scene and return {roi_key: (t_ms, x, pattern, margin)} for all requested ROIs."""
    plan = plans[scene_idx]
    lo = plans[scene_idx - 1].scene.end_ms if scene_idx else 0.0
    hi = plan.scene.end_ms if scene_idx + 1 < len(plans) else None
    flows: list[FlowTracker] = []
    for a_ms, b_ms in _pieces(lo, hi, plan.scene.end_ms):
        ft = FlowTracker(None, flow_width=480, gpu=False)
        for frame in iter_frames(video, target_fps=fps, max_side=640, start_ms=a_ms):
            if b_ms is not None and frame.t_ms >= b_ms:
                break
            ft.update(frame.t_ms, frame.image)
        flows.append(ft)
    flow = flows[0]
    for piece in flows[1:]:
        flow.extend(piece)
    t = np.array(flow.t_ms)
    sr = sample_rate(t, fps)
    out = {}
    for r in rois:
        k = roi_key(r)
        if k in out:
            continue
        if len(t) < 3:
            out[k] = (t, np.zeros(len(t)), np.zeros((1, 1, 2), np.float32), 0.0)
        else:
            v, pattern, margin = flow.component(roi=r)
            x = integrate(v, fps=sr)
            out[k] = (t, x, pattern, float(margin))
    return out


def get_cached_scene_signals(clip: Clip, an, scene_idx: int, rois: list[Roi]) -> dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, float]]:
    """Load or compute (t_ms, x, pattern, margin) for `rois` in `scene_idx` of `clip`."""
    SIGNAL_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = SIGNAL_CACHE_DIR / f"{clip.name}_{scene_idx}.npz"
    cached: dict[str, Any] = {}
    if path.exists():
        with np.load(path, allow_pickle=False) as data:
            keys = json.loads(str(data["keys"]))
            for k in keys:
                cached[k] = (data[f"{k}_t"].copy(), data[f"{k}_x"].copy(), data[f"{k}_p"].copy(), float(data[f"{k}_m"][0]))
    missing = [r for r in rois if roi_key(r) not in cached]
    if missing:
        computed = _flow_scene(clip.video, an.plans, scene_idx, list(missing), fps=float(an.key.get("fps", 30.0)))
        cached |= computed
        save_dict: dict[str, Any] = {"keys": np.array(json.dumps(sorted(cached.keys())))}
        for k, (t, x, pat, mar) in cached.items():
            save_dict[f"{k}_t"] = t
            save_dict[f"{k}_x"] = x
            save_dict[f"{k}_p"] = pat
            save_dict[f"{k}_m"] = np.array([mar], dtype=np.float64)
        tmp = path.with_suffix(".tmp.npz")
        np.savez(tmp, **save_dict)
        tmp.replace(path)
    return cached


def _subject_boxes(analysis, fmt: str, w: int, h: int) -> list[Roi]:
    return [bbox_to_unit(s.bbox, fmt, w, h) for s in analysis.subjects]


def _general_roi(analysis, fmt: str, w: int, h: int) -> Roi | None:
    if analysis.focus_roi is not None:
        return bbox_to_unit(analysis.focus_roi, fmt, w, h)
    if analysis.subjects:
        boxes = _subject_boxes(analysis, fmt, w, h)
        return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
    return None


def _rhythm_score(t: np.ndarray, x: np.ndarray, sig_opts) -> float:
    p = replace(sig_opts, min_amplitude=MIN_AMPLITUDE_PX)
    s = analyze(t, x, p)
    return periodicity(s.smooth, p.fps, 0.15, 2.0)[1]


# --- Subexperiment A: APC + JPEG reuse benchmark ---------------------------------------------------------------------


def _call_with_bytes(provider: OpenAICompatProvider, labels: list[str], jpegs: list[bytes], prompt: str, schema):
    imgs = [LabeledImage(np.empty((1, 1, 3), np.uint8), lab) for lab in labels]
    raw = provider._complete(imgs, jpegs, prompt, schema.__name__, schema.model_json_schema())
    m_start = raw.find("{")
    m_end = raw.rfind("}")
    text = raw[m_start:m_end + 1] if m_start != -1 and m_end != -1 else raw
    return schema.model_validate(json.loads(text))


def run_bench_apc() -> dict[str, Any]:
    print("\n" + "=" * 72)
    print("Subexperiment A: vLLM Automatic Prefix Caching (APC) & JPEG reuse on A04")
    print("=" * 72)
    _, selected = load_safe_clips("A04")
    clip = selected[0]
    an = load_base_analysis(clip)
    settings = Settings()
    fmt = settings.vllm_bbox_format or default_bbox_format(settings.vllm_model)
    scenes = detect_scenes(clip.video, threshold=an.key.get("scene_threshold", 30.0))
    provider = make_provider(None, settings, enabled=False)

    # Warmup 1 tiny call to avoid model cold start distortion
    try:
        provider.list_models()
    except ProviderError:
        pass

    configs = [
        ("current", 1, 101),
        ("fixed", 1, 102),
        ("current", 8, 103),
        ("fixed", 8, 104),
        ("fixed", 8, 105),
        ("current", 8, 106),
    ]
    trials = []
    for mode, workers, salt in configs:
        # Prepare perturbed BGR frames per scene so each trial starts completely cold in vLLM's KV cache
        scene_frames: list[tuple[Scene, list[np.ndarray]]] = []
        for sc in scenes:
            frames = []
            for kf in sc.keyframes:
                img = kf.image.copy()
                img[0, 0, 0] ^= (salt & 0xFF)
                img[0, 0, 1] ^= ((salt * 3) & 0xFF)
                frames.append(img)
            scene_frames.append((sc, frames))

        # Phase 1: SceneAnalysis
        t0 = time.monotonic()
        cpu_jpeg1 = 0.0

        def do_scene(item):
            sc, frames = item
            tj0 = time.monotonic()
            jpegs = [encode_jpeg(f, settings.vllm_image_max_side) for f in frames]
            tj1 = time.monotonic()
            labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]
            ans = _call_with_bytes(provider, labels, jpegs,
                                   # import SCENE_PROMPT inline from prompts
                                   __import__("funscript_gen.ai.prompts", fromlist=["SCENE_PROMPT"]).SCENE_PROMPT,
                                   SceneAnalysis)
            return ans, jpegs, tj1 - tj0

        if workers == 1:
            p1_res = [do_scene(x) for x in scene_frames]
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                p1_res = list(pool.map(do_scene, scene_frames))
        scene_wall = time.monotonic() - t0
        cpu_jpeg1 = sum(r[2] for r in p1_res)

        # Phase 2: RegionPick on active scenes (people_count > 0)
        todo = []
        for (sc, frames), (ans, kf_jpegs, _) in zip(scene_frames, p1_res):
            if ans.people_count == 0:
                continue
            h, w = frames[0].shape[:2]
            roi = _general_roi(ans, fmt, w, h)
            subj = _subject_boxes(ans, fmt, w, h)
            cands = candidates(roi, subj)
            todo.append((sc, frames, kf_jpegs, [r for _, r in cands]))

        t1 = time.monotonic()

        def do_pick(item):
            sc, frames, kf_jpegs, regs = item
            tp0 = time.monotonic()
            shs = make_sheets(frames, regs, panel_side=384)
            sh_jpegs = [encode_jpeg(img, settings.vllm_image_max_side) for img in shs]
            if mode == "current":
                jpegs = [encode_jpeg(f, settings.vllm_image_max_side) for f in frames] + sh_jpegs
                labels = [f"Frame {i + 1}:" for i in range(len(frames))]
            else:
                jpegs = kf_jpegs + sh_jpegs
                labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]
            labels += [f"Regions {4 * k + 1}-{min(4 * k + 4, len(regs))}:" for k in range(len(shs))]
            tp1 = time.monotonic()
            ans = _call_with_bytes(provider, labels, jpegs, REGION_PROMPT, RegionPick)
            return ans, tp1 - tp0

        if workers == 1:
            p2_res = [do_pick(x) for x in todo]
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                p2_res = list(pool.map(do_pick, todo))
        pick_wall = time.monotonic() - t1
        pick_prep = sum(r[1] for r in p2_res)
        row = {
            "mode": mode, "workers": workers, "salt": salt,
            "scenes_p1": len(scene_frames), "scenes_p2": len(todo),
            "scene_wall_s": round(scene_wall, 3),
            "scene_cpu_jpeg_s": round(cpu_jpeg1, 3),
            "pick_wall_s": round(pick_wall, 3),
            "pick_cpu_prep_s": round(pick_prep, 3),
            "total_wall_s": round(scene_wall + pick_wall, 3),
        }
        trials.append(row)
        print(f"  [{mode:7s} w={workers}] P1={scene_wall:5.2f}s (jpeg {cpu_jpeg1:4.2f}s) | "
              f"P2={pick_wall:5.2f}s (prep {pick_prep:4.2f}s) | total={scene_wall + pick_wall:5.2f}s "
              f"({len(todo)}/{len(scene_frames)} scenes)")
    return {"clip": clip.name, "trials": trials}


def run_bench_cot_apc() -> dict[str, Any]:
    print("\n" + "=" * 72)
    print("Bench CoT vs Standard RegionPick under cold APC (SceneAnalysis -> RegionPick) on A04 (w=8)")
    print("=" * 72)
    _, selected = load_safe_clips("A04")
    clip = selected[0]
    an = load_base_analysis(clip)
    settings = Settings()
    fmt = settings.vllm_bbox_format or default_bbox_format(settings.vllm_model)
    scenes = detect_scenes(clip.video, threshold=an.key.get("scene_threshold", 30.0))
    provider = make_provider(None, settings, enabled=False)
    scene_prompt = __import__("funscript_gen.ai.prompts", fromlist=["SCENE_PROMPT"]).SCENE_PROMPT
    try:
        provider.list_models()
    except ProviderError:
        pass

    trials = []
    for mode, salt in (("std", 201), ("cot", 202), ("cot", 203), ("std", 204)):
        scene_frames: list[tuple[Scene, list[np.ndarray]]] = []
        for sc in scenes:
            frames = []
            for kf in sc.keyframes:
                img = kf.image.copy()
                img[0, 0, 0] ^= (salt & 0xFF)
                img[0, 0, 1] ^= ((salt * 3) & 0xFF)
                frames.append(img)
            scene_frames.append((sc, frames))

        t0 = time.monotonic()

        def do_scene(item):
            sc, frames = item
            jpegs = [encode_jpeg(f, settings.vllm_image_max_side) for f in frames]
            labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]
            ans = _call_with_bytes(provider, labels, jpegs, scene_prompt, SceneAnalysis)
            return ans, jpegs

        with ThreadPoolExecutor(max_workers=8) as pool:
            p1_res = list(pool.map(do_scene, scene_frames))
        scene_wall = time.monotonic() - t0

        todo = []
        for (sc, frames), (ans, kf_jpegs) in zip(scene_frames, p1_res):
            if ans.people_count == 0:
                continue
            h, w = frames[0].shape[:2]
            roi = _general_roi(ans, fmt, w, h)
            subj = _subject_boxes(ans, fmt, w, h)
            cands = candidates(roi, subj)
            todo.append((sc, frames, kf_jpegs, [r for _, r in cands]))

        t1 = time.monotonic()

        def do_pick(item):
            sc, frames, kf_jpegs, regs = item
            shs = make_sheets(frames, regs, panel_side=384)
            sh_jpegs = [encode_jpeg(img, settings.vllm_image_max_side) for img in shs]
            jpegs = kf_jpegs + sh_jpegs
            labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]
            labels += [f"Regions {4 * k + 1}-{min(4 * k + 4, len(regs))}:" for k in range(len(shs))]
            if mode == "cot":
                return _call_with_bytes(provider, labels, jpegs, REGION_PROMPT_COT, RegionPickCoT)
            return _call_with_bytes(provider, labels, jpegs, REGION_PROMPT, RegionPick)

        with ThreadPoolExecutor(max_workers=8) as pool:
            p2_res = list(pool.map(do_pick, todo))
        pick_wall = time.monotonic() - t1
        obs_words = [len(r.observation.split()) for r in p2_res] if mode == "cot" else []
        obs_chars = [len(r.observation) for r in p2_res] if mode == "cot" else []
        row = {
            "mode": mode, "salt": salt, "scenes_p2": len(todo),
            "scene_wall_s": round(scene_wall, 3),
            "pick_wall_s": round(pick_wall, 3),
            "total_wall_s": round(scene_wall + pick_wall, 3),
            "obs_words_mean": round(float(np.mean(obs_words)), 1) if obs_words else None,
            "obs_chars_mean": round(float(np.mean(obs_chars)), 1) if obs_chars else None,
        }
        trials.append(row)
        extra = f" | obs={row['obs_words_mean']}w/{row['obs_chars_mean']}c" if obs_words else ""
        print(f"  [{mode:3s} w=8] P1={scene_wall:5.2f}s | P2={pick_wall:5.2f}s | total={scene_wall + pick_wall:5.2f}s{extra}")
    return {"clip": clip.name, "trials": trials}


def run_test_dev3_cot() -> dict[str, Any]:
    print("\n" + "=" * 72)
    print("Follow-up: RegionPickCoT vs pick_apc_label & baseline on dev3-ai (46 clips)")
    print("=" * 72)
    meta = json.loads((DEV3_RUN / "run.json").read_text(encoding="utf-8"))
    _, clip_list = load_safe_clips(",".join(meta["clips"]))
    settings = Settings()
    fmt = settings.vllm_bbox_format or default_bbox_format(settings.vllm_model)
    assert fmt == "rel1000"
    prov_apc = make_provider("pick_apc_label", settings, enabled=True)
    prov_cot = make_provider("pick_cot", settings, enabled=True)
    given, preset = parse_generate_args([])

    picks_by_clip: dict[str, dict[int, dict[str, int]]] = {}
    flow_jobs: list[tuple[Clip, Any, int, list[Roi]]] = []
    stats = defaultdict(int)
    latencies: dict[str, list[float]] = defaultdict(list)

    t0 = time.monotonic()
    for ci, c in enumerate(clip_list, 1):
        an = load_base_analysis(c, DEV3_RUN)
        scs = detect_scenes(c.video, threshold=an.key.get("scene_threshold", 30.0))
        assert len(scs) == len(an.plans), f"{c.name}: scene count mismatch"

        eligible = []
        for p, sc in zip(an.plans, scs):
            if p.mode == "flow" and not p.skip and isinstance(p.analysis, SceneAnalysis):
                frames = [f.image for f in sc.keyframes]
                h, w = frames[0].shape[:2]
                subj = _subject_boxes(p.analysis, fmt, w, h)
                cands = candidates(p.roi, subj)
                kf_jpegs = [encode_jpeg(f, settings.vllm_image_max_side) for f in frames]
                eligible.append((p, sc, frames, cands, kf_jpegs))

        def process_scene(item):
            p, sc, frames, cands, kf_jpegs = item
            regs = [r for _, r in cands]
            r_apc, dt_apc = _run_region_pick_call(prov_apc, settings, sc, frames, regs,
                                                  panel_side=384, cot=False, kf_jpegs=kf_jpegs)
            r_cot, dt_cot = _run_region_pick_call(prov_cot, settings, sc, frames, regs,
                                                  panel_side=384, cot=True, kf_jpegs=kf_jpegs)
            return p.scene.index, cands, r_apc, dt_apc, r_cot, dt_cot

        with ThreadPoolExecutor(max_workers=settings.vllm_concurrency) as pool:
            scene_results = list(pool.map(process_scene, eligible))

        picks_by_clip[c.name] = {}
        n_flow = 0
        for sidx, cands, r_apc, dt_apc, r_cot, dt_cot in scene_results:
            stats["eligible"] += 1
            if dt_apc > 0:
                latencies["pick_apc_label"].append(dt_apc)
            if dt_cot > 0:
                latencies["pick_cot"].append(dt_cot)
            picks_by_clip[c.name][sidx] = {"apc": r_apc.best, "cot": r_cot.best}

            p = an.plans[sidx]
            regs = [r for _, r in cands]
            if r_cot.best != r_apc.best:
                stats["cot_vs_apc_diff"] += 1
            need_rois: list[Roi] = []
            for idx in (r_apc.best, r_cot.best):
                if 2 <= idx <= len(cands):
                    r = regs[idx - 1]
                    if r != p.roi and r != p.pick_roi and r not in need_rois:
                        need_rois.append(r)
            if need_rois:
                flow_jobs.append((c, an, sidx, need_rois))
                n_flow += 1

        del eligible, scs
        print(f"  [{ci:2d}/{len(clip_list)}] {c.name:5s}: {len(scene_results):2d} scenes (need flow: {n_flow})", flush=True)

    if flow_jobs:
        print(f"Computing optical flow in parallel (6 workers) for {len(flow_jobs)} changed scenes...", flush=True)
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda job: get_cached_scene_signals(*job), flow_jobs))

    scores: dict[str, dict[str, dict]] = {"baseline": {}, "pick_apc_label": {}, "pick_cot": {}}
    for c in clip_list:
        an = load_base_analysis(c, DEV3_RUN)
        opts = build(for_analysis(an.key, given, preset))
        scores["baseline"][c.name] = render_and_score(c, an, opts)

        for vname, key in (("pick_apc_label", "apc"), ("pick_cot", "cot")):
            new_plans = []
            for p in an.plans:
                sidx = p.scene.index
                if sidx not in picks_by_clip[c.name]:
                    new_plans.append(p)
                    continue
                subj = _subject_boxes(p.analysis, "rel1000", 1000, 1000)
                cands = candidates(p.roi, subj)
                best = picks_by_clip[c.name][sidx][key]
                if 2 <= best <= len(cands):
                    name_k, roi_k = cands[best - 1]
                    if roi_k == p.roi:
                        new_plans.append(replace(p, pick_name=name_k, pick_roi=roi_k, pick_source=p.source,
                                                 pick_pattern=p.sign_pattern, pick_margin=p.sign_margin))
                    elif roi_k == p.pick_roi and p.pick_source is not None:
                        new_plans.append(replace(p, pick_name=name_k, pick_roi=roi_k))
                    else:
                        sig_dict = get_cached_scene_signals(c, an, sidx, [roi_k])
                        t_k, x_k, pat_k, mar_k = sig_dict[roi_key(roi_k)]
                        new_plans.append(replace(p, pick_name=name_k, pick_roi=roi_k, pick_source=(t_k, x_k),
                                                 pick_pattern=pat_k, pick_margin=mar_k))
                else:
                    new_plans.append(replace(p, pick_name=None, pick_roi=None, pick_source=None,
                                             pick_pattern=None, pick_margin=None))
            scores[vname][c.name] = render_and_score(c, replace(an, plans=new_plans), opts)

    elapsed = time.monotonic() - t0
    print(f"\ndev3 RegionPickCoT evaluation finished in {elapsed:.1f}s | stats: {dict(stats)}")
    for k, lats in latencies.items():
        if lats:
            print(f"  Avg uncached latency {k}: {np.mean(lats):.2f}s (n={len(lats)})")

    tables = {
        "pick_apc_label": compare_tables("dev3 pick_apc_label vs baseline", scores["pick_apc_label"], scores["baseline"], clip_list),
        "pick_cot_vs_base": compare_tables("dev3 pick_cot vs baseline", scores["pick_cot"], scores["baseline"], clip_list),
        "pick_cot_vs_apc": compare_tables("dev3 pick_cot vs pick_apc_label", scores["pick_cot"], scores["pick_apc_label"], clip_list),
    }
    return {
        "stats": dict(stats),
        "elapsed_s": round(elapsed, 1),
        "latencies_mean_s": {k: round(float(np.mean(v)), 3) for k, v in latencies.items() if v},
        "tables": tables,
        "per_clip": scores,
    }


# --- Subexperiment B: Stroke range ablation --------------------------------------------------------------------------


def run_ablate_range() -> dict[str, Any]:
    print("\n" + "=" * 72)
    print("Subexperiment B: --stroke-range ablation on 46 clips (dev,test,dev2)")
    print("=" * 72)
    _, clip_list = load_safe_clips("dev,test,dev2")
    given, preset = parse_generate_args([])

    scores: dict[str, dict[str, dict]] = {"baseline": {}, "no_stroke_range": {}, "fixed_cap_80": {}}
    apparent_minors = 0
    for c in clip_list:
        an = load_base_analysis(c)
        opts = build(for_analysis(an.key, given, preset))
        scores["baseline"][c.name] = render_and_score(c, an, opts)

        for p in an.plans:
            if p.range_analysis is not None and getattr(p.range_analysis, "apparent_minor", False):
                apparent_minors += 1

        # 1. no_stroke_range
        plans_no = [replace(p, range_analysis=None, range_error=None) for p in an.plans]
        an_no = replace(an, plans=plans_no)
        opts_no = replace(opts, stroke_range=False)
        scores["no_stroke_range"][c.name] = render_and_score(c, an_no, opts_no)

        # 2. fixed_cap_80
        fixed_ra = RangeAnalysis(apparent_minor=False, penis_visible=True, penis_complete=False,
                                 glans_visible=False, confidence=1.0)
        plans_cap = [
            replace(p, range_analysis=(None if (p.skip or p.rest) else fixed_ra), range_error=None)
            for p in an.plans
        ]
        an_cap = replace(an, plans=plans_cap)
        scores["fixed_cap_80"][c.name] = render_and_score(c, an_cap, opts)

    print(f"  apparent_minor=True scenes in baseline: {apparent_minors}")
    res = {
        "apparent_minors": apparent_minors,
        "no_stroke_range": compare_tables("no_stroke_range vs baseline", scores["no_stroke_range"], scores["baseline"], clip_list),
        "fixed_cap_80": compare_tables("fixed_cap_80 vs baseline", scores["fixed_cap_80"], scores["baseline"], clip_list),
    }
    return res


# --- Subexperiment C: RegionPick variants ----------------------------------------------------------------------------


def _lookup_orig_pick(orig_cache: ResponseCache, settings: Settings, frames: list[np.ndarray],
                      regs: list[Roi]) -> RegionPick | None:
    shs = make_sheets(frames, regs, panel_side=384)
    jpegs = [encode_jpeg(f, settings.vllm_image_max_side) for f in frames] + [
        encode_jpeg(img, settings.vllm_image_max_side) for img in shs
    ]
    key = ResponseCache.key(settings.vllm_model, REGION_PROMPT, RegionPick.model_json_schema(), jpegs)
    cached = orig_cache.get(key)
    return RegionPick.model_validate(cached) if cached is not None else None


def _run_region_pick_call(provider: OpenAICompatProvider, settings: Settings, sc: Scene,
                          frames: list[np.ndarray], regs: list[Roi], *, panel_side: int,
                          cot: bool, kf_jpegs: list[bytes]):
    shs = make_sheets(frames, regs, panel_side=panel_side)
    sh_jpegs = [encode_jpeg(img, settings.vllm_image_max_side) for img in shs]
    jpegs = kf_jpegs + sh_jpegs
    labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]
    labels += [f"Regions {4 * k + 1}-{min(4 * k + 4, len(regs))}:" for k in range(len(shs))]
    prompt = REGION_PROMPT_COT if cot else REGION_PROMPT
    schema = RegionPickCoT if cot else RegionPick
    json_schema = schema.model_json_schema()
    key = ResponseCache.key(provider.model, prompt, json_schema, jpegs)
    cached = provider.cache.get(key)
    if cached is not None:
        return schema.model_validate(cached), 0.0
    # Use _call_with_bytes + provider's retry/cache logic via a quick wrapper
    last_err = None
    for attempt in range(provider.retries + 1):
        try:
            t0 = time.monotonic()
            res = _call_with_bytes(provider, labels, jpegs, prompt, schema)
            dt = time.monotonic() - t0
            provider.cache.put(key, res.model_dump(mode="json"))
            return res, dt
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(min(2 ** attempt, 8))
    raise RuntimeError(f"RegionPick call failed: {last_err}")


def run_test_region_pick(clip_list: list[Clip], scene_cache: dict[str, list[Scene]] | None = None) -> dict[str, Any]:
    print("\n" + "=" * 72)
    print("Subexperiment C: RegionPick variants on 46 clips (dev,test,dev2)")
    print("=" * 72)
    settings = Settings()
    fmt = settings.vllm_bbox_format or default_bbox_format(settings.vllm_model)
    orig_cache = ResponseCache(enabled=True)  # READ-ONLY lookup!
    prov_apc = make_provider("pick_apc_label", settings, enabled=True)
    prov_372 = make_provider("pick_panel_372", settings, enabled=True)
    prov_cot = make_provider("pick_cot", settings, enabled=True)
    given, preset = parse_generate_args([])

    variant_names = [
        "pick_second_fallback",
        "pick_apc_label",
        "pick_apc_label_2nd",
        "pick_panel_372",
        "pick_panel_372_2nd",
        "pick_cot",
        "pick_cot_2nd",
    ]
    # Per clip, per scene idx -> {variant: (best, second)}
    picks_by_clip: dict[str, dict[int, dict[str, tuple[int, int]]]] = {}
    stats = defaultdict(int)
    latencies: dict[str, list[float]] = defaultdict(list)

    t_start = time.monotonic()
    for ci, c in enumerate(clip_list, 1):
        an = load_base_analysis(c)
        scs = scene_cache[c.name] if scene_cache and c.name in scene_cache else detect_scenes(
            c.video, threshold=an.key.get("scene_threshold", 30.0)
        )
        assert len(scs) == len(an.plans), f"{c.name}: scene count mismatch"

        eligible = []
        for p, sc in zip(an.plans, scs):
            if p.mode == "flow" and not p.skip and isinstance(p.analysis, SceneAnalysis):
                frames = [f.image for f in sc.keyframes]
                h, w = frames[0].shape[:2]
                subj = _subject_boxes(p.analysis, fmt, w, h)
                cands = candidates(p.roi, subj)
                kf_jpegs = [encode_jpeg(f, settings.vllm_image_max_side) for f in frames]
                eligible.append((p, sc, frames, cands, kf_jpegs))

        def process_scene(item):
            p, sc, frames, cands, kf_jpegs = item
            regs = [r for _, r in cands]
            orig = _lookup_orig_pick(orig_cache, settings, frames, regs)
            assert orig is not None, f"Missing baseline cache for {c.name} scene {p.scene.index}"
            r_apc, dt_apc = _run_region_pick_call(prov_apc, settings, sc, frames, regs,
                                                  panel_side=384, cot=False, kf_jpegs=kf_jpegs)
            r_372, dt_372 = _run_region_pick_call(prov_372, settings, sc, frames, regs,
                                                  panel_side=372, cot=False, kf_jpegs=kf_jpegs)
            r_cot, dt_cot = _run_region_pick_call(prov_cot, settings, sc, frames, regs,
                                                  panel_side=384, cot=True, kf_jpegs=kf_jpegs)
            return p.scene.index, cands, orig, (r_apc, dt_apc), (r_372, dt_372), (r_cot, dt_cot)

        with ThreadPoolExecutor(max_workers=settings.vllm_concurrency) as pool:
            scene_results = list(pool.map(process_scene, eligible))

        picks_by_clip[c.name] = {}
        opts = build(for_analysis(an.key, given, preset))
        # Determine which scenes need extra FlowTracker signals
        scenes_needing_flow: dict[int, list[Roi]] = {}
        for sidx, cands, orig, (r_apc, dt_apc), (r_372, dt_372), (r_cot, dt_cot) in scene_results:
            stats["eligible"] += 1
            if dt_apc > 0:
                latencies["pick_apc_label"].append(dt_apc)
            if dt_372 > 0:
                latencies["pick_panel_372"].append(dt_372)
            if dt_cot > 0:
                latencies["pick_cot"].append(dt_cot)

            picks_by_clip[c.name][sidx] = {
                "orig": (orig.best, orig.second),
                "apc": (r_apc.best, r_apc.second),
                "p372": (r_372.best, r_372.second),
                "cot": (r_cot.best, r_cot.second),
            }
            if r_apc.best != orig.best:
                stats["apc_diff_best"] += 1
            if r_372.best != orig.best:
                stats["p372_diff_best"] += 1
            if r_cot.best != orig.best:
                stats["cot_diff_best"] += 1

            p = an.plans[sidx]
            regs = [r for _, r in cands]
            # Check all candidate indices referenced (best or second) across all variants
            needed_idx = {orig.best, orig.second, r_apc.best, r_apc.second,
                          r_372.best, r_372.second, r_cot.best, r_cot.second}
            need_compute = False
            for idx in needed_idx:
                if 2 <= idx <= len(cands):
                    r = regs[idx - 1]
                    if r != p.roi and r != p.pick_roi:
                        need_compute = True
                        break
            if need_compute:
                scenes_needing_flow[sidx] = regs

        # Compute/load candidate signals for any scene with non-baseline picks
        cand_sigs: dict[int, dict[str, tuple]] = {}
        if scenes_needing_flow:
            for sidx, regs in scenes_needing_flow.items():
                cand_sigs[sidx] = get_cached_scene_signals(c, an, sidx, regs)

        # Free decoded frames before next clip
        del eligible, scs
        print(f"  [{ci:2d}/{len(clip_list)}] {c.name:5s}: {len(scene_results):2d} scenes "
              f"(flow recomputed for {len(scenes_needing_flow)} scenes)", flush=True)

    # Now evaluate baseline and all 7 RegionPick variants using render()
    scores: dict[str, dict[str, dict]] = {k: {} for k in ["baseline", *variant_names]}
    switch_counts = defaultdict(int)
    assert (settings.vllm_bbox_format or default_bbox_format(settings.vllm_model)) == "rel1000"

    for c in clip_list:
        an = load_base_analysis(c)
        opts = build(for_analysis(an.key, given, preset))
        scores["baseline"][c.name] = render_and_score(c, an, opts)

        for vname in variant_names:
            new_plans = []
            for p in an.plans:
                sidx = p.scene.index
                if sidx not in picks_by_clip[c.name]:
                    new_plans.append(p)
                    continue
                subj = _subject_boxes(p.analysis, "rel1000", 1000, 1000)
                cands = candidates(p.roi, subj)
                pick_map = picks_by_clip[c.name][sidx]
                if vname == "pick_second_fallback":
                    best, second = pick_map["orig"]
                    use_second = True
                elif vname.startswith("pick_apc_label"):
                    best, second = pick_map["apc"]
                    use_second = vname.endswith("_2nd")
                elif vname.startswith("pick_panel_372"):
                    best, second = pick_map["p372"]
                    use_second = vname.endswith("_2nd")
                else:
                    best, second = pick_map["cot"]
                    use_second = vname.endswith("_2nd")

                chosen_idx = None
                t_orig, x_orig = p.source
                old_rhythm = _rhythm_score(t_orig, x_orig, opts.signal)

                def get_cand_signal(idx: int):
                    name_k, roi_k = cands[idx - 1]
                    if roi_k == p.roi:
                        return name_k, roi_k, p.source, p.sign_pattern, p.sign_margin
                    if roi_k == p.pick_roi and p.pick_source is not None:
                        return name_k, roi_k, p.pick_source, p.pick_pattern, p.pick_margin
                    sig_dict = get_cached_scene_signals(c, an, sidx, [roi_k])
                    t_k, x_k, pat_k, mar_k = sig_dict[roi_key(roi_k)]
                    return name_k, roi_k, (t_k, x_k), pat_k, mar_k

                best_accepted = False
                if 2 <= best <= len(cands):
                    b_name, b_roi, b_src, b_pat, b_mar = get_cand_signal(best)
                    new_b = _rhythm_score(*b_src, opts.signal)
                    if new_b > 0 and new_b >= old_rhythm:
                        best_accepted = True
                        chosen_idx = best
                if not best_accepted and use_second and 2 <= second <= len(cands):
                    s_name, s_roi, s_src, s_pat, s_mar = get_cand_signal(second)
                    new_r = _rhythm_score(*s_src, opts.signal)
                    if new_r > 0 and new_r >= old_rhythm:
                        chosen_idx = second
                        switch_counts[f"{vname}_used_second"] += 1

                if chosen_idx is None:
                    # Keep best (or None if best==1/OOB) just as baseline does
                    if 2 <= best <= len(cands):
                        b_name, b_roi, b_src, b_pat, b_mar = get_cand_signal(best)
                        new_plans.append(replace(p, pick_name=b_name, pick_roi=b_roi, pick_source=b_src,
                                                 pick_pattern=b_pat, pick_margin=b_mar))
                    else:
                        new_plans.append(replace(p, pick_name=None, pick_roi=None, pick_source=None,
                                                 pick_pattern=None, pick_margin=None))
                else:
                    c_name, c_roi, c_src, c_pat, c_mar = get_cand_signal(chosen_idx)
                    new_plans.append(replace(p, pick_name=c_name, pick_roi=c_roi, pick_source=c_src,
                                             pick_pattern=c_pat, pick_margin=c_mar))

            an_v = replace(an, plans=new_plans)
            scores[vname][c.name] = render_and_score(c, an_v, opts)

    elapsed = time.monotonic() - t_start
    print(f"\nRegionPick evaluation finished in {elapsed:.1f}s")
    print(f"Stats: {dict(stats)} | second fallbacks triggered: {dict(switch_counts)}")
    for k, lats in latencies.items():
        if lats:
            print(f"  Avg uncached latency {k}: {np.mean(lats):.2f}s (n={len(lats)})")

    tables = {}
    for vname in variant_names:
        tables[vname] = compare_tables(f"{vname} vs baseline", scores[vname], scores["baseline"], clip_list)

    return {
        "stats": dict(stats),
        "switch_counts": dict(switch_counts),
        "latencies_mean_s": {k: round(float(np.mean(v)), 3) for k, v in latencies.items() if v},
        "tables": tables,
    }


# --- Subexperiment D: SceneAnalysis Slim & Merged schemas ------------------------------------------------------------


def _iou_bbox(a: BBox | None, b: BBox | None) -> float | None:
    if a is None and b is None:
        return 1.0
    if a is None or b is None:
        return 0.0
    ax1, ay1, ax2, ay2 = min(a.x1, a.x2), min(a.y1, a.y2), max(a.x1, a.x2), max(a.y1, a.y2)
    bx1, by1, bx2, by2 = min(b.x1, b.x2), min(b.y1, b.y2), max(b.x1, b.x2), max(b.y1, b.y2)
    ix = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    iy = max(0.0, min(ay2, by2) - max(ay1, by1))
    inter = ix * iy
    union = (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - inter
    return inter / union if union > 0 else 0.0


def _call_scene_variant(provider: OpenAICompatProvider, sc: Scene, kf_jpegs: list[bytes],
                        prompt: str, schema) -> tuple[Any | None, float, str | None]:
    labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]
    json_schema = schema.model_json_schema()
    key = ResponseCache.key(provider.model, prompt, json_schema, kf_jpegs)
    cached = provider.cache.get(key)
    if cached is not None:
        return schema.model_validate(cached), 0.0, None
    last_err = None
    for attempt in range(provider.retries + 1):
        try:
            t0 = time.monotonic()
            res = _call_with_bytes(provider, labels, kf_jpegs, prompt, schema)
            dt = time.monotonic() - t0
            provider.cache.put(key, res.model_dump(mode="json"))
            return res, dt, None
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
            time.sleep(min(2 ** attempt, 8))
    return None, 0.0, last_err


def run_test_scene_schema(selection: str = "dev,test") -> dict[str, Any]:
    print("\n" + "=" * 72)
    print(f"Subexperiment D: SceneAnalysisSlim & SceneAnalysisMerged on {selection}")
    print("=" * 72)
    _, clip_list = load_safe_clips(selection)
    settings = Settings()
    fmt = settings.vllm_bbox_format or default_bbox_format(settings.vllm_model)
    assert fmt == "rel1000"

    prov_slim = make_provider("scene_slim", settings, enabled=True)
    prov_slim_pick = make_provider("scene_slim_pick", settings, enabled=True)
    prov_merged = make_provider("scene_merged", settings, enabled=True)
    prov_merged_pick = make_provider("scene_merged_pick", settings, enabled=True)
    given, preset = parse_generate_args([])

    agreement = {
        "slim": defaultdict(list),
        "merged": defaultdict(list),
    }
    latencies: dict[str, list[float]] = defaultdict(list)
    errors = {"slim": 0, "merged": 0}
    scores: dict[str, dict[str, dict]] = {"baseline": {}, "scene_slim": {}, "scene_merged": {}}
    roi_changed = {"slim": 0, "merged": 0}
    rest_changed = {"slim": 0, "merged": 0}
    total_scenes = 0

    for ci, c in enumerate(clip_list, 1):
        an = load_base_analysis(c)
        opts = build(for_analysis(an.key, given, preset))
        scores["baseline"][c.name] = render_and_score(c, an, opts)

        scs = detect_scenes(c.video, threshold=an.key.get("scene_threshold", 30.0))
        assert len(scs) == len(an.plans)
        total_scenes += len(an.plans)

        items = []
        for p, sc in zip(an.plans, scs):
            frames = [f.image for f in sc.keyframes]
            kf_jpegs = [encode_jpeg(f, settings.vllm_image_max_side) for f in frames]
            items.append((p, sc, frames, kf_jpegs))

        def eval_scene(item):
            p, sc, frames, kf_jpegs = item
            slim, dt_s, err_s = _call_scene_variant(prov_slim, sc, kf_jpegs, SCENE_PROMPT_SLIM, SceneAnalysisSlim)
            merged, dt_m, err_m = _call_scene_variant(prov_merged, sc, kf_jpegs, SCENE_PROMPT_MERGED, SceneAnalysisMerged)
            return p.scene.index, slim, dt_s, err_s, merged, dt_m, err_m

        with ThreadPoolExecutor(max_workers=settings.vllm_concurrency) as pool:
            res_list = list(pool.map(eval_scene, items))

        # Recompute end-to-end plans for slim & merged
        for vkey, prov_pk in (("slim", prov_slim_pick), ("merged", prov_merged_pick)):
            new_plans = []
            pick_jobs = []
            for (p, sc, frames, kf_jpegs), (_, slim, dt_s, err_s, merged, dt_m, err_m) in zip(items, res_list):
                ans = slim if vkey == "slim" else merged
                dt = dt_s if vkey == "slim" else dt_m
                err = err_s if vkey == "slim" else err_m
                if dt > 0:
                    latencies[vkey].append(dt)
                if ans is None:
                    errors[vkey] += 1
                    new_plans.append(p)
                    continue

                # Record field agreement vs baseline
                if isinstance(p.analysis, SceneAnalysis):
                    agreement[vkey]["people_zero_match"].append((ans.people_count == 0) == (p.analysis.people_count == 0))
                    agreement[vkey]["people_exact_match"].append(ans.people_count == p.analysis.people_count)
                    iou = _iou_bbox(ans.focus_roi, p.analysis.focus_roi)
                    agreement[vkey]["focus_roi_iou"].append(iou)
                    agreement[vkey]["focus_roi_iou50"].append(iou >= 0.5)
                    if vkey == "merged" and p.range_analysis is not None:
                        agreement[vkey]["penis_visible"].append(ans.penis_visible == p.range_analysis.penis_visible)
                        agreement[vkey]["penis_complete"].append(ans.penis_complete == p.range_analysis.penis_complete)
                        agreement[vkey]["glans_visible"].append(ans.glans_visible == p.range_analysis.glans_visible)

                is_rest = (ans.people_count == 0)
                was_rest = p.rest
                if is_rest != was_rest:
                    rest_changed[vkey] += 1

                h, w = frames[0].shape[:2]
                new_roi = _general_roi(ans, fmt, w, h)
                new_subj = _subject_boxes(ans, fmt, w, h)

                if is_rest:
                    np_plan = replace(p, skip=True, rest=True, source=None, flow_position=None,
                                      pick_name=None, pick_roi=None, pick_source=None)
                    new_plans.append(np_plan)
                    continue

                range_an = p.range_analysis
                if vkey == "merged":
                    range_an = RangeAnalysis(
                        apparent_minor=False,
                        penis_visible=ans.penis_visible,
                        penis_complete=ans.penis_complete,
                        glans_visible=ans.glans_visible,
                        confidence=1.0,
                    )

                old_subj = _subject_boxes(p.analysis, fmt, w, h) if isinstance(p.analysis, SceneAnalysis) else []
                same_geom = (not was_rest) and (new_roi == p.roi) and (new_subj == old_subj)
                if new_roi != p.roi:
                    roi_changed[vkey] += 1

                if same_geom and p.source is not None:
                    np_plan = replace(p, range_analysis=range_an)
                    new_plans.append(np_plan)
                else:
                    # Need FlowTracker for new_roi + new candidates + new RegionPick
                    cands = candidates(new_roi, new_subj)
                    idx_in_plans = len(new_plans)
                    np_plan = replace(p, skip=False, rest=False, roi=new_roi, range_analysis=range_an)
                    new_plans.append(np_plan)
                    pick_jobs.append((idx_in_plans, sc, frames, kf_jpegs, new_roi, cands))

            # Run RegionPick and FlowTracker for scenes whose geometry changed
            if pick_jobs:
                def run_pk(job):
                    idx_p, sc, frames, kf_jpegs, n_roi, cands = job
                    regs = [r for _, r in cands]
                    pk, _ = _run_region_pick_call(prov_pk, settings, sc, frames, regs,
                                                  panel_side=384, cot=False, kf_jpegs=kf_jpegs)
                    return idx_p, n_roi, cands, pk

                with ThreadPoolExecutor(max_workers=settings.vllm_concurrency) as pool:
                    pk_results = list(pool.map(run_pk, pick_jobs))

                for idx_p, n_roi, cands, pk in pk_results:
                    np_plan = new_plans[idx_p]
                    regs = [r for _, r in cands]
                    base_roi = n_roi if n_roi is not None else (0.0, 0.0, 1.0, 1.0)
                    need_rois = [base_roi]
                    pick_name, pick_roi = None, None
                    if 2 <= pk.best <= len(cands):
                        pick_name, pick_roi = cands[pk.best - 1]
                        need_rois.append(pick_roi)
                    sig_dict = get_cached_scene_signals(c, an, idx_p, need_rois)
                    t_b, x_b, pat_b, mar_b = sig_dict[roi_key(base_roi)]
                    p_name, p_src, p_pat, p_mar = None, None, None, None
                    if pick_roi is not None:
                        t_pk, x_pk, p_pat, p_mar = sig_dict[roi_key(pick_roi)]
                        p_src = (t_pk, x_pk)
                    new_plans[idx_p] = replace(
                        np_plan,
                        source=(t_b, x_b),
                        sign_pattern=pat_b,
                        sign_margin=mar_b,
                        flow_position=(t_b, x_b),
                        pick_name=pick_name,
                        pick_roi=pick_roi,
                        pick_source=p_src,
                        pick_pattern=p_pat,
                        pick_margin=p_mar,
                    )

            an_v = replace(an, plans=new_plans)
            scores[f"scene_{vkey}"][c.name] = render_and_score(c, an_v, opts)

        del items, scs
        print(f"  [{ci:2d}/{len(clip_list)}] {c.name:5s} done", flush=True)

    print(f"\nField agreement across {total_scenes} scenes (errors slim={errors['slim']}, merged={errors['merged']}):")
    ag_summary: dict[str, Any] = {}
    for vkey in ("slim", "merged"):
        ag = agreement[vkey]
        row: dict[str, Any] = {
            "errors": errors[vkey],
            "roi_changed": roi_changed[vkey],
            "rest_changed": rest_changed[vkey],
            "avg_uncached_latency_s": round(float(np.mean(latencies[vkey])), 3) if latencies[vkey] else None,
        }
        for k, vals in ag.items():
            if k == "focus_roi_iou":
                row["focus_roi_iou_mean"] = round(float(np.mean(vals)), 4)
                row["focus_roi_iou_median"] = round(float(np.median(vals)), 4)
            else:
                row[k] = round(float(np.mean(vals)), 4)
                row[f"{k}_n"] = f"{sum(vals)}/{len(vals)}"
        ag_summary[vkey] = row
        print(f"  {vkey:6s}: {row}")

    tables = {
        "scene_slim": compare_tables("scene_slim vs baseline", scores["scene_slim"], scores["baseline"], clip_list),
        "scene_merged": compare_tables("scene_merged vs baseline", scores["scene_merged"], scores["baseline"], clip_list),
    }
    return {"agreement": ag_summary, "tables": tables}


# --- CLI -------------------------------------------------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bench-apc", action="store_true")
    ap.add_argument("--bench-cot-apc", action="store_true")
    ap.add_argument("--ablate-range", action="store_true")
    ap.add_argument("--test-region-pick", action="store_true")
    ap.add_argument("--test-dev3-cot", action="store_true")
    ap.add_argument("--test-scene-schema", action="store_true")
    ap.add_argument("--scene-clips", default="dev,test")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()

    if not any((args.bench_apc, args.bench_cot_apc, args.ablate_range, args.test_region_pick,
                args.test_dev3_cot, args.test_scene_schema, args.all)):
        ap.print_help()
        return 1

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    res_path = OUT_DIR / "results.json"
    results = json.loads(res_path.read_text(encoding="utf-8")) if res_path.exists() else {}

    if args.all or args.bench_apc:
        results["bench_apc"] = run_bench_apc()
    if args.bench_cot_apc:
        results["bench_cot_apc"] = run_bench_cot_apc()
    if args.all or args.ablate_range:
        results["ablate_range"] = run_ablate_range()
    if args.all or args.test_region_pick:
        _, clip_list = load_safe_clips("dev,test,dev2")
        results["region_pick"] = run_test_region_pick(clip_list)
    if args.test_dev3_cot:
        results["dev3_cot"] = run_test_dev3_cot()
    if args.all or args.test_scene_schema:
        results["scene_schema"] = run_test_scene_schema(args.scene_clips)

    res_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved full JSON results to {res_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
