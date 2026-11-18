"""Offline experiments for VN6 (Visual token budget / keyframe resolution matrix 768 vs 560 vs 448)
and VN4 (Phase-aware 2-peak + 2-trough and cut-trimmed inner keyframe sampling).

Never writes to ~/.cache/funscript-gen/ai/ or out/vn3/cand_signals/ (uses out/vn4_vn6/).
Refuses any held-out clips (holdout, holdout2, holdout3).

Usage:
  uv run python scripts/experiments/vn4_vn6_experiment.py --bench-vn6
  uv run python scripts/experiments/vn4_vn6_experiment.py --test-vn6
  uv run python scripts/experiments/vn4_vn6_experiment.py --test-vn4
  uv run python scripts/experiments/vn4_vn6_experiment.py --all
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
from scipy.signal import find_peaks

pathlib.WindowsPath = pathlib.PureWindowsPath  # allow analyses saved on Windows

SCRIPTS_EXP_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_EXP_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_EXP_DIR))

from vn3_experiment import (  # noqa: E402
    BASELINE_RUN,
    SIGNAL_CACHE_DIR as VN3_SIGNAL_CACHE_DIR,
    _call_with_bytes,
    _flow_scene,
    _general_roi,
    _iou_bbox,
    _subject_boxes,
    compare_tables,
    load_base_analysis,
    load_safe_clips,
    make_sheets,
    render_and_score,
    roi_key,
)

from funscript_gen.ai.cache import ResponseCache  # noqa: E402
from funscript_gen.ai.openai_compat import OpenAICompatProvider, encode_jpeg  # noqa: E402
from funscript_gen.ai.prompts import (  # noqa: E402
    RANGE_PROMPT,
    REGION_PROMPT,
    SCENE_PROMPT,
    BBox,
    RangeAnalysis,
    RegionPick,
    SceneAnalysis,
    default_bbox_format,
)
from funscript_gen.ai.regions import candidates  # noqa: E402
from funscript_gen.cli import parse_generate_args  # noqa: E402
from funscript_gen.config import Settings  # noqa: E402
from funscript_gen.options import build, for_analysis  # noqa: E402
from funscript_gen.pipeline import _sees_nobody, render  # noqa: E402
from funscript_gen.tracking.metrics import Roi  # noqa: E402
from funscript_gen.validate import Clip, clips as select_clips, load_manifest  # noqa: E402
from funscript_gen.video.decoder import Frame, iter_frames  # noqa: E402
from funscript_gen.video.scenes import Scene, _pick as std_pick, _starts_scene, _thumb, detect_scenes  # noqa: E402

OUT_DIR = Path("out/vn4_vn6")
CACHE_ROOT = OUT_DIR / "cache"
SIGNAL_CACHE_DIR = OUT_DIR / "cand_signals"

SCENE_FIELDS = ("people_count", "has_interaction", "motion", "motion_axis", "ref_a", "ref_b")
RANGE_FIELDS = ("apparent_minor", "penis_visible", "penis_complete", "glans_visible")

M20_TARGETS: dict[str, list[int]] = {
    "F01": [0],
    "E01": [3],
    "A01": [4],
    "B03": [14],
    "E02": [12],
    "D02": [6],
    "H02": [3],
    "A06": [0],
    "D03": [1],
    "I01": [4],
    "U01": [2, 3],
    "W01": [3],
    "AC01": [0],
    "Q01": [9, 11],
    "AK01": [0, 1],
    "AQ01": [2, 5],
}


# --- Helpers ---------------------------------------------------------------------------------------------------------


def make_isolated_provider(variant: str | None, settings: Settings | None = None, enabled: bool = True) -> OpenAICompatProvider:
    s = settings or Settings()
    cache = ResponseCache(
        directory=(CACHE_ROOT / variant) if (enabled and variant is not None) else (OUT_DIR / "_nocache"),
        enabled=enabled and variant is not None,
    )
    return OpenAICompatProvider(
        s.vllm_base_url,
        s.vllm_api_key,
        s.vllm_model,
        image_max_side=s.vllm_image_max_side,
        timeout_s=s.vllm_timeout_s,
        cache=cache,
    )


def get_vn46_scene_signals(
    clip: Clip, an, scene_idx: int, rois: list[Roi],
) -> dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, float]]:
    """Read-only lookup in out/vn3/cand_signals/ and out/vn1_vn2/cand_signals/, caching misses in out/vn4_vn6/."""
    cached: dict[str, Any] = {}
    for directory in (VN3_SIGNAL_CACHE_DIR, Path("out/vn1_vn2/cand_signals"), SIGNAL_CACHE_DIR):
        path = directory / f"{clip.name}_{scene_idx}.npz"
        if path.exists():
            with np.load(path, allow_pickle=False) as data:
                for k in json.loads(str(data["keys"])):
                    if k not in cached:
                        cached[k] = (
                            data[f"{k}_t"].copy(),
                            data[f"{k}_x"].copy(),
                            data[f"{k}_p"].copy(),
                            float(data[f"{k}_m"][0]),
                        )
    missing = [r for r in rois if roi_key(r) not in cached]
    if missing:
        SIGNAL_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = SIGNAL_CACHE_DIR / f"{clip.name}_{scene_idx}.npz"
        local_only: dict[str, Any] = {}
        if path.exists():
            with np.load(path, allow_pickle=False) as data:
                for k in json.loads(str(data["keys"])):
                    local_only[k] = (
                        data[f"{k}_t"].copy(),
                        data[f"{k}_x"].copy(),
                        data[f"{k}_p"].copy(),
                        float(data[f"{k}_m"][0]),
                    )
        computed = _flow_scene(clip.video, an.plans, scene_idx, list(missing), fps=float(an.key.get("fps", 30.0)))
        local_only |= computed
        cached |= computed
        save_dict: dict[str, Any] = {"keys": np.array(json.dumps(sorted(local_only.keys())))}
        for k, (t, x, pat, mar) in local_only.items():
            save_dict[f"{k}_t"] = t
            save_dict[f"{k}_x"] = x
            save_dict[f"{k}_p"] = pat
            save_dict[f"{k}_m"] = np.array([mar], dtype=np.float64)
        tmp = path.with_suffix(".tmp.npz")
        np.savez(tmp, **save_dict)
        tmp.replace(path)
    return cached


def _cached_call(
    provider: OpenAICompatProvider,
    labels: list[str],
    jpegs: list[bytes],
    prompt: str,
    schema,
):
    json_schema = schema.model_json_schema()
    key = ResponseCache.key(provider.model, prompt, json_schema, jpegs)
    cached = provider.cache.get(key)
    if cached is not None:
        return schema.model_validate(cached), 0.0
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
            time.sleep(min(2**attempt, 8))
    raise RuntimeError(f"{schema.__name__} call failed: {last_err}")


def _bbox_iou(a: BBox | None, b: BBox | None) -> float:
    if a is None and b is None:
        return 1.0
    if a is None or b is None:
        return 0.0
    return _iou_bbox(a, b)


def _lookup_apc_pick(
    vn3_apc_cache: ResponseCache,
    prov_apc: OpenAICompatProvider,
    frames: list[np.ndarray],
    sc_kfs: list[Frame],
    regs: list[Roi],
    settings: Settings,
) -> RegionPick:
    sh_std = make_sheets(frames, regs, panel_side=384)
    kf_jpegs = [encode_jpeg(f, settings.vllm_image_max_side) for f in frames]
    sh_jpegs = [encode_jpeg(img, settings.vllm_image_max_side) for img in sh_std]
    jpegs = kf_jpegs + sh_jpegs
    labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc_kfs)]
    labels += [f"Regions {4 * k + 1}-{min(4 * k + 4, len(regs))}:" for k in range(len(sh_std))]
    key = ResponseCache.key(prov_apc.model, REGION_PROMPT, RegionPick.model_json_schema(), jpegs)
    cached = vn3_apc_cache.get(key)
    if cached is not None:
        return RegionPick.model_validate(cached)
    res, _ = _cached_call(prov_apc, labels, jpegs, REGION_PROMPT, RegionPick)
    return res


def _apply_region_pick_plan(c: Clip, an, p, cands: list[tuple[str, Roi]], best: int, sig_dict=None):
    if 2 <= best <= len(cands):
        name_k, roi_k = cands[best - 1]
        if roi_k == p.roi:
            return replace(p, pick_name=name_k, pick_roi=roi_k, pick_source=p.source,
                           pick_pattern=p.sign_pattern, pick_margin=p.sign_margin)
        if roi_k == p.pick_roi and p.pick_source is not None:
            return replace(p, pick_name=name_k, pick_roi=roi_k)
        smap = sig_dict if sig_dict is not None else get_vn46_scene_signals(c, an, p.scene.index, [roi_k])
        t_k, x_k, pat_k, mar_k = smap[roi_key(roi_k)]
        return replace(p, pick_name=name_k, pick_roi=roi_k, pick_source=(t_k, x_k),
                       pick_pattern=pat_k, pick_margin=mar_k)
    return replace(p, pick_name=None, pick_roi=None, pick_source=None, pick_pattern=None, pick_margin=None)


# --- VN6: Visual Token Budget & Resolution Matrix -------------------------------------------------------------------


def _encoded_size(image: np.ndarray, max_side: int) -> tuple[int, int]:
    h, w = image.shape[:2]
    k = max_side / max(h, w)
    if k < 1:
        return round(w * k), round(h * k)
    return w, h


def run_bench_vn6() -> dict[str, Any]:
    print("\n" + "=" * 72)
    print("Subexperiment VN6 Bench: Resolution & Visual Token Matrix on A04 (w=8)")
    print("=" * 72)
    _, selected = load_safe_clips("A04")
    clip = selected[0]
    an = load_base_analysis(clip)
    settings = Settings()
    fmt = settings.vllm_bbox_format or default_bbox_format(settings.vllm_model)
    scenes = detect_scenes(clip.video, threshold=an.key.get("scene_threshold", 30.0))
    provider = make_isolated_provider(None, settings, enabled=False)
    try:
        provider.list_models()
    except Exception:  # noqa: BLE001
        pass

    sample_img = scenes[0].keyframes[0].image
    for ms in (768, 560, 448):
        ew, eh = _encoded_size(sample_img, ms)
        toks = max(1, round(ew / 28)) * max(1, round(eh / 28))
        print(f"  max_side={ms}: frame ~ {ew}x{eh}, est Qwen3-VL patches/img ~ {toks} ({4 * toks} for 4 frames)")

    # Interleaved cold trials with unique first-pixel salts
    configs = [
        ("res_768", 768, 768, 301),
        ("res_560_kf", 560, 768, 302),
        ("res_448_kf", 448, 768, 303),
        ("res_560_all", 560, 560, 304),
        ("res_560_all", 560, 560, 305),
        ("res_448_kf", 448, 768, 306),
        ("res_560_kf", 560, 768, 307),
        ("res_768", 768, 768, 308),
    ]
    trials = []
    for name, kf_side, sh_side, salt in configs:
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
            jpegs = [encode_jpeg(f, kf_side) for f in frames]
            labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]
            ans = _call_with_bytes(provider, labels, jpegs, SCENE_PROMPT, SceneAnalysis)
            return ans, jpegs

        with ThreadPoolExecutor(max_workers=settings.vllm_concurrency) as pool:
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
            sh_jpegs = [encode_jpeg(img, sh_side) for img in shs]
            jpegs = kf_jpegs + sh_jpegs
            labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]
            labels += [f"Regions {4 * k + 1}-{min(4 * k + 4, len(regs))}:" for k in range(len(shs))]
            return _call_with_bytes(provider, labels, jpegs, REGION_PROMPT, RegionPick)

        with ThreadPoolExecutor(max_workers=settings.vllm_concurrency) as pool:
            list(pool.map(do_pick, todo))
        pick_wall = time.monotonic() - t1
        total_wall = scene_wall + pick_wall
        trials.append({
            "mode": name,
            "kf_side": kf_side,
            "sh_side": sh_side,
            "salt": salt,
            "scenes_p1": len(scene_frames),
            "scenes_p2": len(todo),
            "scene_wall_s": round(scene_wall, 3),
            "pick_wall_s": round(pick_wall, 3),
            "total_wall_s": round(total_wall, 3),
        })
        print(f"  [{name:11s} {kf_side}/{sh_side}] P1={scene_wall:5.2f}s | P2={pick_wall:5.2f}s | total={total_wall:5.2f}s ({len(todo)}/{len(scene_frames)})")

    means = {}
    for name in ("res_768", "res_560_kf", "res_448_kf", "res_560_all"):
        sub = [t for t in trials if t["mode"] == name]
        means[name] = {
            "scene_wall_mean_s": round(float(np.mean([t["scene_wall_s"] for t in sub])), 3),
            "pick_wall_mean_s": round(float(np.mean([t["pick_wall_s"] for t in sub])), 3),
            "total_wall_mean_s": round(float(np.mean([t["total_wall_s"] for t in sub])), 3),
        }
        print(f"  mean [{name:11s}]: P1={means[name]['scene_wall_mean_s']:.2f}s | P2={means[name]['pick_wall_mean_s']:.2f}s | total={means[name]['total_wall_mean_s']:.2f}s")
    return {"clip": clip.name, "trials": trials, "means": means}


def run_test_vn6(clip_list_all: list[Clip], run_dir: Path = BASELINE_RUN) -> dict[str, Any]:
    bench = run_bench_vn6()

    print("\n" + "=" * 72)
    print(f"VN6 Part 1a: RegionPick resolution ablation on {len(clip_list_all)} clips (dev,test,dev2)")
    print("=" * 72)
    settings = Settings()
    fmt = settings.vllm_bbox_format or default_bbox_format(settings.vllm_model)
    assert fmt == "rel1000"
    given, preset = parse_generate_args([])

    vn3_apc_cache = ResponseCache(directory=Path("out/vn3/cache/pick_apc_label"), enabled=True)
    prov_apc = make_isolated_provider("pick_apc_label", settings, enabled=True)
    prov_kf560 = make_isolated_provider("vn6_pick_kf560", settings, enabled=True)
    prov_kf448 = make_isolated_provider("vn6_pick_kf448", settings, enabled=True)
    prov_all560 = make_isolated_provider("vn6_pick_all560", settings, enabled=True)

    picks_1a: dict[str, dict[int, dict[str, int]]] = {}
    lat_1a: dict[str, list[float]] = defaultdict(list)
    diff_1a: dict[str, int] = defaultdict(int)

    for ci, c in enumerate(clip_list_all, 1):
        an = load_base_analysis(c, run_dir)
        scs = detect_scenes(c.video, threshold=an.key.get("scene_threshold", 30.0))
        assert len(scs) == len(an.plans)

        eligible = []
        for p, sc in zip(an.plans, scs):
            if p.mode == "flow" and not p.skip and isinstance(p.analysis, SceneAnalysis):
                frames = [f.image for f in sc.keyframes]
                h, w = frames[0].shape[:2]
                subj = _subject_boxes(p.analysis, fmt, w, h)
                cands = candidates(p.roi, subj)
                eligible.append((p, sc, frames, cands))

        def do_one(item):
            p, sc, frames, cands = item
            regs = [r for _, r in cands]
            labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]
            shs = make_sheets(frames, regs, panel_side=384)
            labels += [f"Regions {4 * k + 1}-{min(4 * k + 4, len(regs))}:" for k in range(len(shs))]

            sh768 = [encode_jpeg(img, 768) for img in shs]
            sh560 = [encode_jpeg(img, 560) for img in shs]
            kf768 = [encode_jpeg(f, 768) for f in frames]
            kf560 = [encode_jpeg(f, 560) for f in frames]
            kf448 = [encode_jpeg(f, 448) for f in frames]

            j768 = kf768 + sh768
            apc_key = ResponseCache.key(prov_apc.model, REGION_PROMPT, RegionPick.model_json_schema(), j768)
            apc_hit = vn3_apc_cache.get(apc_key)
            r_apc = RegionPick.model_validate(apc_hit) if apc_hit is not None else _cached_call(
                prov_apc, labels, j768, REGION_PROMPT, RegionPick
            )[0]

            r_560k, dt_560k = _cached_call(prov_kf560, labels, kf560 + sh768, REGION_PROMPT, RegionPick)
            r_448k, dt_448k = _cached_call(prov_kf448, labels, kf448 + sh768, REGION_PROMPT, RegionPick)
            r_all560, dt_all560 = _cached_call(prov_all560, labels, kf560 + sh560, REGION_PROMPT, RegionPick)
            return p.scene.index, r_apc.best, (r_560k.best, dt_560k), (r_448k.best, dt_448k), (r_all560.best, dt_all560)

        with ThreadPoolExecutor(max_workers=settings.vllm_concurrency) as pool:
            res = list(pool.map(do_one, eligible))

        picks_1a[c.name] = {}
        for sidx, b_apc, (b_560k, d_560k), (b_448k, d_448k), (b_all560, d_all560) in res:
            diff_1a["eligible"] += 1
            picks_1a[c.name][sidx] = {"apc": b_apc, "kf560": b_560k, "kf448": b_448k, "all560": b_all560}
            if b_560k != b_apc:
                diff_1a["kf560_vs_apc"] += 1
            if b_448k != b_apc:
                diff_1a["kf448_vs_apc"] += 1
            if b_all560 != b_apc:
                diff_1a["all560_vs_apc"] += 1
            for k, d in (("kf560", d_560k), ("kf448", d_448k), ("all560", d_all560)):
                if d > 0:
                    lat_1a[k].append(d)
        del eligible, scs
        print(f"  [{ci:2d}/{len(clip_list_all)}] {c.name:5s}: {len(res):2d} scenes", flush=True)

    scores_1a: dict[str, dict[str, dict]] = {"baseline": {}, "pick_apc_label": {}, "pick_kf560": {}, "pick_kf448": {}, "pick_all560": {}}
    vmap_1a = {"pick_apc_label": "apc", "pick_kf560": "kf560", "pick_kf448": "kf448", "pick_all560": "all560"}
    for c in clip_list_all:
        an = load_base_analysis(c, run_dir)
        opts = build(for_analysis(an.key, given, preset))
        scores_1a["baseline"][c.name] = render_and_score(c, an, opts)
        for vname, pkey in vmap_1a.items():
            new_plans = []
            for p in an.plans:
                if p.scene.index not in picks_1a[c.name]:
                    new_plans.append(p)
                    continue
                subj = _subject_boxes(p.analysis, "rel1000", 1000, 1000)
                cands = candidates(p.roi, subj)
                new_plans.append(_apply_region_pick_plan(c, an, p, cands, picks_1a[c.name][p.scene.index][pkey]))
            scores_1a[vname][c.name] = render_and_score(c, replace(an, plans=new_plans), opts)

    tables_1a_vs_base = {v: compare_tables(f"{v} vs baseline (46 clips)", scores_1a[v], scores_1a["baseline"], clip_list_all) for v in vmap_1a}
    tables_1a_vs_apc = {v: compare_tables(f"{v} vs pick_apc_label (46 clips)", scores_1a[v], scores_1a["pick_apc_label"], clip_list_all) for v in vmap_1a if v != "pick_apc_label"}

    # Part 1b: dev + test (24 clips, 196 scenes) full SceneAnalysis + RangeAnalysis + RegionPick at 560 and 448
    print("\n" + "=" * 72)
    print("VN6 Part 1b: Full SceneAnalysis + RangeAnalysis + RegionPick on dev,test (24 clips)")
    print("=" * 72)
    dev_test = [c for c in clip_list_all if c.group in ("dev", "test")]
    prov_sc560 = make_isolated_provider("vn6_scene_560", settings, enabled=True)
    prov_rg560 = make_isolated_provider("vn6_range_560", settings, enabled=True)
    prov_sc448 = make_isolated_provider("vn6_scene_448", settings, enabled=True)
    prov_rg448 = make_isolated_provider("vn6_range_448", settings, enabled=True)

    agree: dict[int, dict[str, list[bool]]] = {560: defaultdict(list), 448: defaultdict(list)}
    roi_iou_vals: dict[int, list[float]] = {560: [], 448: []}
    stats_1b: dict[str, int] = defaultdict(int)
    scores_1b: dict[str, dict[str, dict]] = {
        "baseline": {c.name: scores_1a["baseline"][c.name] for c in dev_test},
        "pick_apc_label": {c.name: scores_1a["pick_apc_label"][c.name] for c in dev_test},
        "full_kf560": {},
        "full_kf448": {},
    }

    for ci, c in enumerate(dev_test, 1):
        an = load_base_analysis(c, run_dir)
        opts = build(for_analysis(an.key, given, preset))
        scs = detect_scenes(c.video, threshold=an.key.get("scene_threshold", 30.0))
        assert len(scs) == len(an.plans)

        items = [(p, sc, [f.image for f in sc.keyframes]) for p, sc in zip(an.plans, scs)]

        def eval_scene_res(item):
            p, sc, frames = item
            labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]
            j560 = [encode_jpeg(f, 560) for f in frames]
            j448 = [encode_jpeg(f, 448) for f in frames]
            sa560, _ = _cached_call(prov_sc560, labels, j560, SCENE_PROMPT, SceneAnalysis)
            ra560, _ = _cached_call(prov_rg560, labels, j560, RANGE_PROMPT, RangeAnalysis)
            sa448, _ = _cached_call(prov_sc448, labels, j448, SCENE_PROMPT, SceneAnalysis)
            ra448, _ = _cached_call(prov_rg448, labels, j448, RANGE_PROMPT, RangeAnalysis)
            return sc.index, sa560, ra560, j560, sa448, ra448, j448

        with ThreadPoolExecutor(max_workers=settings.vllm_concurrency) as pool:
            scene_outs = list(pool.map(eval_scene_res, items))

        for side, prov_pk in ((560, prov_kf560), (448, prov_kf448)):
            new_plans = []
            pick_jobs = []
            for (p, sc, frames), (_, sa560, ra560, j560, sa448, ra448, j448) in zip(items, scene_outs):
                sa = sa560 if side == 560 else sa448
                ra = ra560 if side == 560 else ra448
                kf_jpegs = j560 if side == 560 else j448

                if isinstance(p.analysis, SceneAnalysis):
                    stats_1b[f"asked_{side}"] += 1
                    for f in SCENE_FIELDS:
                        agree[side][f].append(getattr(sa, f) == getattr(p.analysis, f))
                    iou_val = _bbox_iou(sa.focus_roi, p.analysis.focus_roi)
                    roi_iou_vals[side].append(iou_val)
                    agree[side]["focus_roi"].append(iou_val >= 0.5)
                    if p.range_analysis is not None:
                        for f in RANGE_FIELDS:
                            agree[side][f].append(getattr(ra, f) == getattr(p.range_analysis, f))

                if _sees_nobody(sa) and opts.rest_empty and not opts.roi:
                    if not p.rest:
                        stats_1b[f"rest_changed_{side}"] += 1
                    new_plans.append(
                        replace(p, skip=True, rest=True, analysis=sa, range_analysis=None, source=None,
                                flow_position=None, pick_name=None, pick_roi=None, pick_source=None)
                    )
                    continue

                if p.rest:
                    stats_1b[f"rest_changed_{side}"] += 1

                h, w = frames[0].shape[:2]
                new_roi = _general_roi(sa, fmt, w, h)
                new_subj = _subject_boxes(sa, fmt, w, h)
                old_subj = _subject_boxes(p.analysis, fmt, w, h) if isinstance(p.analysis, SceneAnalysis) else []
                same_geom = (not p.rest) and (new_roi == p.roi) and (new_subj == old_subj)
                if new_roi != p.roi:
                    stats_1b[f"roi_changed_{side}"] += 1

                cands = candidates(new_roi, new_subj)
                idx_p = len(new_plans)
                new_plans.append(
                    replace(p, skip=False, rest=False, analysis=sa, roi=new_roi, range_analysis=ra)
                )
                pick_jobs.append((idx_p, sc, frames, kf_jpegs, new_roi, cands, same_geom))

            def run_pk(job):
                idx_p, sc, frames, kf_jpegs, n_roi, cands, same_geom = job
                regs = [r for _, r in cands]
                shs = make_sheets(frames, regs, panel_side=384)
                jpegs = kf_jpegs + [encode_jpeg(img, 768) for img in shs]
                labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]
                labels += [f"Regions {4 * k + 1}-{min(4 * k + 4, len(regs))}:" for k in range(len(shs))]
                pk, _ = _cached_call(prov_pk, labels, jpegs, REGION_PROMPT, RegionPick)
                return idx_p, n_roi, cands, pk, same_geom

            with ThreadPoolExecutor(max_workers=settings.vllm_concurrency) as pool:
                pk_results = list(pool.map(run_pk, pick_jobs))

            flow_needed = []
            for idx_p, n_roi, cands, pk, same_geom in pk_results:
                np_plan = new_plans[idx_p]
                base_roi = n_roi if n_roi is not None else (0.0, 0.0, 1.0, 1.0)
                rois_to_fetch = [base_roi]
                if 2 <= pk.best <= len(cands):
                    rois_to_fetch.append(cands[pk.best - 1][1])
                flow_needed.append((idx_p, base_roi, rois_to_fetch))

            # Parallelize FlowTracker computation when ROIs missed vn3 cache
            def fetch_sig(item):
                idx_p, _, rois_to_fetch = item
                return idx_p, get_vn46_scene_signals(c, an, idx_p, rois_to_fetch)

            with ThreadPoolExecutor(max_workers=6) as pool:
                sig_maps = dict(pool.map(fetch_sig, flow_needed))

            for idx_p, n_roi, cands, pk, same_geom in pk_results:
                np_plan = new_plans[idx_p]
                base_roi = n_roi if n_roi is not None else (0.0, 0.0, 1.0, 1.0)
                smap = sig_maps[idx_p]
                if same_geom and np_plan.source is not None:
                    updated = np_plan
                else:
                    t_b, x_b, pat_b, mar_b = smap[roi_key(base_roi)]
                    updated = replace(np_plan, source=(t_b, x_b), sign_pattern=pat_b, sign_margin=mar_b, flow_position=(t_b, x_b))
                new_plans[idx_p] = _apply_region_pick_plan(c, an, updated, cands, pk.best, sig_dict=smap)

            scores_1b[f"full_kf{side}"][c.name] = render_and_score(c, replace(an, plans=new_plans), opts)

        del items, scs
        print(f"  [{ci:2d}/{len(dev_test)}] {c.name:5s} done", flush=True)

    agree_summary: dict[str, dict[str, Any]] = {}
    for side in (560, 448):
        print(f"\n  ai_regress field agreement vs 768 (kf_side={side}, dev+test 24 clips):")
        row: dict[str, Any] = {
            "focus_roi_iou_mean": round(float(np.mean(roi_iou_vals[side])), 4),
            "focus_roi_iou_median": round(float(np.median(roi_iou_vals[side])), 4),
            "roi_changed": stats_1b[f"roi_changed_{side}"],
            "rest_changed": stats_1b[f"rest_changed_{side}"],
        }
        all_bools = []
        for f in (*SCENE_FIELDS, "focus_roi", *RANGE_FIELDS):
            vals = agree[side][f]
            all_bools.extend(vals)
            pct = (100.0 * sum(vals) / len(vals)) if vals else 0.0
            row[f] = {"ok": sum(vals), "n": len(vals), "pct": round(pct, 1)}
            print(f"    {f:16s} {sum(vals):4d}/{len(vals):<4d} {pct:5.1f}%")
        all_pct = (100.0 * sum(all_bools) / len(all_bools)) if all_bools else 0.0
        row["all_fields_pct"] = round(all_pct, 1)
        print(f"    {'all fields':16s} {all_pct:5.1f}% (focus_roi mean IoU {row['focus_roi_iou_mean']:.3f})")
        agree_summary[str(side)] = row

    tables_1b = {
        "full_kf560_vs_base": compare_tables("full_kf560 vs baseline (dev,test 24)", scores_1b["full_kf560"], scores_1b["baseline"], dev_test),
        "full_kf448_vs_base": compare_tables("full_kf448 vs baseline (dev,test 24)", scores_1b["full_kf448"], scores_1b["baseline"], dev_test),
        "full_kf560_vs_apc": compare_tables("full_kf560 vs pick_apc_label (dev,test 24)", scores_1b["full_kf560"], scores_1b["pick_apc_label"], dev_test),
        "full_kf448_vs_apc": compare_tables("full_kf448 vs pick_apc_label (dev,test 24)", scores_1b["full_kf448"], scores_1b["pick_apc_label"], dev_test),
    }
    return {
        "bench": bench,
        "part1a_diff": dict(diff_1a),
        "part1a_latencies": {k: round(float(np.mean(v)), 3) for k, v in lat_1a.items() if v},
        "part1a_vs_baseline": tables_1a_vs_base,
        "part1a_vs_apc": tables_1a_vs_apc,
        "part1b_agreement": agree_summary,
        "part1b_tables": tables_1b,
    }


# --- VN4: Phase-Aware Peak/Trough & Inner-Trim Keyframe Sampling -----------------------------------------------------


def pick_trim_inner(cands: list[Frame], count: int = 4) -> list[Frame]:
    """Select `count` evenly spaced frames inside [10%, 90%] to avoid cut transitions."""
    if len(cands) <= count:
        return list(cands)
    if len(cands) >= 8:
        idx = np.linspace(0.10 * (len(cands) - 1), 0.90 * (len(cands) - 1), count).round().astype(int)
    else:
        idx = np.linspace(0, len(cands) - 1, count).round().astype(int)
    return [cands[i] for i in idx]


def pick_phase_ptpt(
    cands: list[Frame],
    flow_sig: tuple[np.ndarray, np.ndarray] | None,
    count: int = 4,
) -> tuple[list[Frame], str]:
    """Select 2 prominent peaks + 2 prominent troughs (consecutive cycles) inside the scene, excluding outer 200ms."""
    if count != 4 or len(cands) < 8 or flow_sig is None or len(flow_sig[0]) < 8:
        return pick_trim_inner(cands, count), "fallback_trim"

    t_cand = np.array([f.t_ms for f in cands], float)
    t_flow, x_flow = np.asarray(flow_sig[0], float), np.asarray(flow_sig[1], float)
    order = np.argsort(t_flow)
    vals = np.interp(t_cand, t_flow[order], x_flow[order])

    # Local 2-s detrend + light 3-frame smooth to suppress 1-frame jitter while keeping stroke peaks crisp
    win = max(5, min(len(vals) // 2 | 1, 21))
    pad = np.pad(vals, win // 2, mode="edge")
    trend = np.convolve(pad, np.ones(win) / win, mode="valid")
    det = vals - trend
    smooth = np.convolve(np.pad(det, 1, mode="edge"), np.array([0.25, 0.5, 0.25]), mode="valid")

    start_ms, end_ms = float(t_cand[0]), float(t_cand[-1])
    valid_idx = np.where((t_cand >= start_ms + 200.0) & (t_cand <= end_ms - 200.0))[0]
    if len(valid_idx) < 6:
        lo, hi = 0, len(cands) - 1
    else:
        lo, hi = int(valid_idx[0]), int(valid_idx[-1])

    sub = smooth[lo : hi + 1]
    peaks, _ = find_peaks(sub, distance=2)
    troughs, _ = find_peaks(-sub, distance=2)
    if len(peaks) < 2 or len(troughs) < 2:
        return pick_trim_inner(cands, count), "fallback_few_extrema"

    # Build strictly alternating sequence (merge consecutive same-kind extrema keeping more extreme one)
    raw = [(int(lo + idx), 1, float(smooth[lo + idx])) for idx in peaks] + [
        (int(lo + idx), -1, float(smooth[lo + idx])) for idx in troughs
    ]
    raw.sort(key=lambda item: item[0])
    alt: list[tuple[int, int, float]] = []
    for idx, kind, val in raw:
        if not alt or alt[-1][1] != kind:
            alt.append((idx, kind, val))
        elif (kind == 1 and val > alt[-1][2]) or (kind == -1 and val < alt[-1][2]):
            alt[-1] = (idx, kind, val)

    if len(alt) < 4:
        return pick_trim_inner(cands, count), "fallback_alt_short"

    # Evaluate every consecutive 4-tuple (guaranteed 2 peaks + 2 troughs) and pick the highest swing near mid-scene
    mid_idx = (len(cands) - 1) / 2.0
    best_score = -1e18
    best_indices = None
    for k in range(len(alt) - 3):
        quad = alt[k : k + 4]
        p_vals = [v for _, kd, v in quad if kd == 1]
        t_vals = [v for _, kd, v in quad if kd == -1]
        swing = float(np.mean(p_vals) - np.mean(t_vals))
        center_frac = abs((np.mean([i for i, _, _ in quad]) - mid_idx) / max(len(cands), 1))
        sc_val = swing * (1.0 - 0.15 * center_frac)
        if sc_val > best_score:
            best_score = sc_val
            best_indices = [i for i, _, _ in quad]

    assert best_indices is not None
    return [cands[i] for i in sorted(best_indices)], "ptpt"


def extract_picked_keyframes(
    video: Path,
    threshold: float,
    plans: list,
    flow_signals_by_idx: dict[int, tuple[np.ndarray, np.ndarray] | None],
) -> list[tuple[int, list[Frame], list[Frame], list[Frame], str]]:
    """Single-pass decode: return per scene (idx, std_kfs, trim_kfs, ptpt_kfs, ptpt_mode) keeping peak RAM small."""
    results: list[tuple[int, list[Frame], list[Frame], list[Frame], str]] = []
    cands: list[Frame] = []
    start: float | None = None
    prev: np.ndarray | None = None
    scene_idx = 0

    def close() -> None:
        nonlocal cands, scene_idx
        if start is not None:
            sig = flow_signals_by_idx.get(scene_idx)
            k_std = std_pick(cands, 4)
            k_trim = pick_trim_inner(cands, 4)
            k_ptpt, mode = pick_phase_ptpt(cands, sig, 4)
            results.append((scene_idx, k_std, k_trim, k_ptpt, mode))
            scene_idx += 1
        cands = []

    for frame in iter_frames(video, target_fps=10.0, max_side=768):
        thumb = _thumb(frame.image)
        if start is None:
            start = frame.t_ms
        else:
            cut = _starts_scene(frame.t_ms, start, float(np.abs(thumb - prev).mean()), threshold, 1.0, 20.0)
            if cut is not None:
                close()
                start = frame.t_ms
        prev = thumb
        cands.append(frame)
    close()
    assert len(results) == len(plans), f"{video.name}: scene mismatch {len(results)} vs {len(plans)}"
    return results


def _scene_r_vs_gt(clip: Clip, result, start_ms: float, end_ms: float) -> float:
    ref = json.loads(clip.reference.read_text(encoding="utf-8"))["actions"]
    rt = np.array([a["at"] for a in ref], float)
    rv = np.array([a["pos"] for a in ref], float)
    ot = np.array([a.at for a in result.funscript.actions], float)
    ov = np.array([a.pos for a in result.funscript.actions], float)
    grid = np.arange(start_ms, end_ms, 50.0)
    if len(grid) < 10 or len(rt) < 2 or len(ot) < 2:
        return 0.0
    rr = np.interp(grid, rt, rv)
    oo = np.interp(grid, ot, ov)
    if rr.std() < 1e-6 or oo.std() < 1e-6:
        return 0.0
    return float(np.corrcoef(rr, oo)[0, 1])


def _load_full_signals_for_clip(c: Clip, an) -> dict[int, tuple[np.ndarray, np.ndarray] | None]:
    full_k = roi_key((0.0, 0.0, 1.0, 1.0))
    out: dict[int, tuple[np.ndarray, np.ndarray] | None] = {}
    for p in an.plans:
        sidx = p.scene.index
        sig = None
        path = VN3_SIGNAL_CACHE_DIR / f"{c.name}_{sidx}.npz"
        if path.exists():
            with np.load(path, allow_pickle=False) as d:
                keys = json.loads(str(d["keys"]))
                if full_k in keys:
                    sig = (d[f"{full_k}_t"].copy(), d[f"{full_k}_x"].copy())
        if sig is None:
            sig = p.source
        out[sidx] = sig
    return out


def run_test_vn4(clip_list_all: list[Clip], run_dir: Path = BASELINE_RUN) -> dict[str, Any]:
    settings = Settings()
    fmt = settings.vllm_bbox_format or default_bbox_format(settings.vllm_model)
    assert fmt == "rel1000"
    given, preset = parse_generate_args([])

    # Part 2a: Explicit test on the 20 unmeasured scenes of section M
    print("\n" + "=" * 72)
    print("VN4 Part 2a: Phase-aware 2-Peak+2-Trough keyframes on M20 (20 unmeasured scenes)")
    print("=" * 72)
    manifest = load_manifest()
    prov_sc_ptpt = make_isolated_provider("vn4_m20_scene", settings, enabled=True)
    prov_rg_ptpt = make_isolated_provider("vn4_m20_range", settings, enabled=True)
    prov_pk_ptpt = make_isolated_provider("vn4_pick_ptpt", settings, enabled=True)

    m20_rows = []
    for cname, target_idxs in M20_TARGETS.items():
        c = select_clips(manifest, cname)[0]
        an = load_base_analysis(c, run_dir)
        opts = build(for_analysis(an.key, given, preset))
        res_base = render(an, opts)

        full_sigs = _load_full_signals_for_clip(c, an)
        picked = extract_picked_keyframes(c.video, an.key.get("scene_threshold", 30.0), an.plans, full_sigs)
        new_plans = list(an.plans)

        for idx in target_idxs:
            _, k_std, _, k_ptpt, mode = picked[idx]
            p = an.plans[idx]
            frames = [f.image for f in k_ptpt]
            kf_jpegs = [encode_jpeg(f, settings.vllm_image_max_side) for f in frames]
            labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(k_ptpt)]

            sa, _ = _cached_call(prov_sc_ptpt, labels, kf_jpegs, SCENE_PROMPT, SceneAnalysis)
            ra, _ = _cached_call(prov_rg_ptpt, labels, kf_jpegs, RANGE_PROMPT, RangeAnalysis)
            if _sees_nobody(sa) and opts.rest_empty and not opts.roi:
                new_plans[idx] = replace(p, skip=True, rest=True, analysis=sa, range_analysis=None, source=None,
                                         flow_position=None, pick_name=None, pick_roi=None, pick_source=None)
                continue

            h, w = frames[0].shape[:2]
            new_roi = _general_roi(sa, fmt, w, h)
            new_subj = _subject_boxes(sa, fmt, w, h)
            cands = candidates(new_roi, new_subj)
            regs = [r for _, r in cands]
            shs = make_sheets(frames, regs, panel_side=384)
            pk_labels = labels + [f"Regions {4 * k + 1}-{min(4 * k + 4, len(regs))}:" for k in range(len(shs))]
            pk, _ = _cached_call(prov_pk_ptpt, pk_labels, kf_jpegs + [encode_jpeg(img, 768) for img in shs],
                                 REGION_PROMPT, RegionPick)

            base_roi = new_roi if new_roi is not None else (0.0, 0.0, 1.0, 1.0)
            rois_needed = [base_roi]
            if 2 <= pk.best <= len(cands):
                rois_needed.append(cands[pk.best - 1][1])
            smap = get_vn46_scene_signals(c, an, idx, rois_needed)
            t_b, x_b, pat_b, mar_b = smap[roi_key(base_roi)]
            updated = replace(p, skip=False, rest=False, analysis=sa, roi=new_roi, range_analysis=ra,
                              source=(t_b, x_b), sign_pattern=pat_b, sign_margin=mar_b, flow_position=(t_b, x_b))
            new_plans[idx] = _apply_region_pick_plan(c, an, updated, cands, pk.best, sig_dict=smap)

        res_new = render(replace(an, plans=new_plans), opts)
        for idx in target_idxs:
            p_old = res_base.plans[idx]
            p_new = res_new.plans[idx]
            r_old = _scene_r_vs_gt(c, res_base, p_old.scene.start_ms, p_old.scene.end_ms)
            r_new = _scene_r_vs_gt(c, res_new, p_new.scene.start_ms, p_new.scene.end_ms)
            mode = picked[idx][4]
            m20_rows.append({
                "clip": cname,
                "group": c.group,
                "scene": idx,
                "sampler": mode,
                "skip_new": p_new.skip,
                "r_old": round(r_old, 3),
                "r_new": round(r_new, 3),
                "abs_r_old": round(abs(r_old), 3),
                "abs_r_new": round(abs(r_new), 3),
                "roi_changed": p_new.roi != p_old.roi,
            })
            print(f"  {c.group:4s} {cname:4s} #{idx:2d} [{mode:12s}]: |r| {abs(r_old):.3f} -> {abs(r_new):.3f} "
                  f"({'OK >=0.3' if abs(r_new) >= 0.3 else 'still low'}) roi_chg={p_new.roi != p_old.roi}")

    m20_before = [r["abs_r_old"] for r in m20_rows]
    m20_after = [r["abs_r_new"] for r in m20_rows]
    m20_summary = {
        "n": len(m20_rows),
        "mean_abs_r_old": round(float(np.mean(m20_before)), 4),
        "mean_abs_r_new": round(float(np.mean(m20_after)), 4),
        "median_abs_r_old": round(float(np.median(m20_before)), 4),
        "median_abs_r_new": round(float(np.median(m20_after)), 4),
        "recovered_ge_03": sum(r["abs_r_new"] >= 0.3 for r in m20_rows),
        "rows": m20_rows,
    }
    print(f"  M20 summary: mean |r| {m20_summary['mean_abs_r_old']:.3f} -> {m20_summary['mean_abs_r_new']:.3f} | "
          f"median {m20_summary['median_abs_r_old']:.3f} -> {m20_summary['median_abs_r_new']:.3f} | "
          f"|r|>=0.3: {m20_summary['recovered_ge_03']}/20")

    # Part 2b: 46 clips (dev,test,dev2, 495 scenes) RegionPick evaluation under kf_trim_inner & kf_phase_ptpt
    print("\n" + "=" * 72)
    print(f"VN4 Part 2b: kf_trim_inner & kf_phase_ptpt RegionPick on {len(clip_list_all)} clips")
    print("=" * 72)
    vn3_apc_cache = ResponseCache(directory=Path("out/vn3/cache/pick_apc_label"), enabled=True)
    prov_apc = make_isolated_provider("pick_apc_label", settings, enabled=True)
    prov_trim = make_isolated_provider("vn4_pick_trim", settings, enabled=True)
    prov_ptpt = make_isolated_provider("vn4_pick_ptpt", settings, enabled=True)

    picks_2b: dict[str, dict[int, dict[str, int]]] = {}
    stats_2b: dict[str, int] = defaultdict(int)
    lat_2b: dict[str, list[float]] = defaultdict(list)
    t0 = time.monotonic()

    for ci, c in enumerate(clip_list_all, 1):
        an = load_base_analysis(c, run_dir)
        full_sigs = _load_full_signals_for_clip(c, an)
        picked = extract_picked_keyframes(c.video, an.key.get("scene_threshold", 30.0), an.plans, full_sigs)

        eligible = []
        for p, (idx, k_std, k_trim, k_ptpt, pmode) in zip(an.plans, picked):
            assert idx == p.scene.index
            if p.mode == "flow" and not p.skip and isinstance(p.analysis, SceneAnalysis):
                stats_2b["eligible"] += 1
                stats_2b[f"sampler_{pmode}"] += 1
                h, w = k_std[0].image.shape[:2]
                subj = _subject_boxes(p.analysis, fmt, w, h)
                cands = candidates(p.roi, subj)
                eligible.append((p, k_std, k_trim, k_ptpt, cands))

        def do_pick_2b(item):
            p, k_std, k_trim, k_ptpt, cands = item
            regs = [r for _, r in cands]

            f_std = [f.image for f in k_std]
            r_apc = _lookup_apc_pick(vn3_apc_cache, prov_apc, f_std, k_std, regs, settings)

            # Trim inner
            f_trim = [f.image for f in k_trim]
            sh_trim = make_sheets(f_trim, regs, panel_side=384)
            j_trim = [encode_jpeg(f, 768) for f in f_trim] + [encode_jpeg(img, 768) for img in sh_trim]
            l_trim = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(k_trim)] + [
                f"Regions {4 * k + 1}-{min(4 * k + 4, len(regs))}:" for k in range(len(sh_trim))
            ]
            r_trim, dt_trim = _cached_call(prov_trim, l_trim, j_trim, REGION_PROMPT, RegionPick)

            # Phase peak/trough
            f_ptpt = [f.image for f in k_ptpt]
            sh_ptpt = make_sheets(f_ptpt, regs, panel_side=384)
            j_ptpt = [encode_jpeg(f, 768) for f in f_ptpt] + [encode_jpeg(img, 768) for img in sh_ptpt]
            l_ptpt = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(k_ptpt)] + [
                f"Regions {4 * k + 1}-{min(4 * k + 4, len(regs))}:" for k in range(len(sh_ptpt))
            ]
            r_ptpt, dt_ptpt = _cached_call(prov_ptpt, l_ptpt, j_ptpt, REGION_PROMPT, RegionPick)
            return p.scene.index, r_apc.best, (r_trim.best, dt_trim), (r_ptpt.best, dt_ptpt)

        with ThreadPoolExecutor(max_workers=settings.vllm_concurrency) as pool:
            res_2b = list(pool.map(do_pick_2b, eligible))

        picks_2b[c.name] = {}
        for sidx, b_apc, (b_trim, d_trim), (b_ptpt, d_ptpt) in res_2b:
            picks_2b[c.name][sidx] = {"apc": b_apc, "trim": b_trim, "ptpt": b_ptpt}
            if b_trim != b_apc:
                stats_2b["trim_vs_apc_diff"] += 1
            if b_ptpt != b_apc:
                stats_2b["ptpt_vs_apc_diff"] += 1
            if d_trim > 0:
                lat_2b["trim"].append(d_trim)
            if d_ptpt > 0:
                lat_2b["ptpt"].append(d_ptpt)

        del picked, eligible
        print(f"  [{ci:2d}/{len(clip_list_all)}] {c.name:5s}: {len(res_2b):2d} scenes", flush=True)

    scores_2b: dict[str, dict[str, dict]] = {"baseline": {}, "pick_apc_label": {}, "kf_trim_inner": {}, "kf_phase_ptpt": {}}
    vmap_2b = {"pick_apc_label": "apc", "kf_trim_inner": "trim", "kf_phase_ptpt": "ptpt"}
    for c in clip_list_all:
        an = load_base_analysis(c, run_dir)
        opts = build(for_analysis(an.key, given, preset))
        scores_2b["baseline"][c.name] = render_and_score(c, an, opts)
        for vname, pkey in vmap_2b.items():
            new_plans = []
            for p in an.plans:
                if p.scene.index not in picks_2b[c.name]:
                    new_plans.append(p)
                    continue
                subj = _subject_boxes(p.analysis, "rel1000", 1000, 1000)
                cands = candidates(p.roi, subj)
                new_plans.append(_apply_region_pick_plan(c, an, p, cands, picks_2b[c.name][p.scene.index][pkey]))
            scores_2b[vname][c.name] = render_and_score(c, replace(an, plans=new_plans), opts)

    print(f"\nVN4 Part 2b finished in {time.monotonic() - t0:.1f}s | stats: {dict(stats_2b)}")
    tables_2b_vs_base = {v: compare_tables(f"{v} vs baseline (46 clips)", scores_2b[v], scores_2b["baseline"], clip_list_all) for v in vmap_2b}
    tables_2b_vs_apc = {v: compare_tables(f"{v} vs pick_apc_label (46 clips)", scores_2b[v], scores_2b["pick_apc_label"], clip_list_all) for v in vmap_2b if v != "pick_apc_label"}

    return {
        "m20": m20_summary,
        "stats_2b": dict(stats_2b),
        "avg_latencies": {k: round(float(np.mean(v)), 3) for k, v in lat_2b.items() if v},
        "vs_baseline": tables_2b_vs_base,
        "vs_apc": tables_2b_vs_apc,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bench-vn6", action="store_true")
    ap.add_argument("--test-vn6", action="store_true")
    ap.add_argument("--test-vn4", action="store_true")
    ap.add_argument("--clips", default="dev,test,dev2")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()

    if not any((args.bench_vn6, args.test_vn6, args.test_vn4, args.all)):
        ap.print_help()
        return 1

    _, clip_list = load_safe_clips(args.clips)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    res_path = OUT_DIR / "results.json"
    results = json.loads(res_path.read_text(encoding="utf-8")) if res_path.exists() else {}

    if args.bench_vn6 and not (args.all or args.test_vn6):
        results["vn6_bench"] = run_bench_vn6()
    if args.all or args.test_vn6:
        results["vn6"] = run_test_vn6(clip_list)
    if args.all or args.test_vn4:
        results["vn4"] = run_test_vn4(clip_list)

    res_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved VN4/VN6 results to {res_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
