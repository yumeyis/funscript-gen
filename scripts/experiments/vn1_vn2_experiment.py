"""Offline experiments for VN2 (VLM Point Grounding for partner anchor / penis base in S1 direction)
and VN1 (Motion-guided visual prompting and part/flow candidate expansion in region_pick).

Never writes to ~/.cache/funscript-gen/ai/ or out/vn3/cand_signals/ (uses out/vn1_vn2/).
Refuses any held-out clips (holdout, holdout2, holdout3).

Usage:
  uv run python scripts/experiments/vn1_vn2_experiment.py --test-vn2
  uv run python scripts/experiments/vn1_vn2_experiment.py --test-vn1
  uv run python scripts/experiments/vn1_vn2_experiment.py --all
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field

if os.name != "nt":
    pathlib.WindowsPath = pathlib.PureWindowsPath  # allow analyses saved on Windows

SCRIPTS_EXP_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_EXP_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_EXP_DIR))

from vn3_experiment import (  # noqa: E402
    BASELINE_RUN,
    SIGNAL_CACHE_DIR as VN3_SIGNAL_CACHE_DIR,
    _call_with_bytes,
    _flow_scene,
    _rhythm_score,
    _subject_boxes,
    compare_tables,
    load_base_analysis,
    load_safe_clips,
    make_panel,
    make_sheets,
    render_and_score,
    roi_key,
)

from funscript_gen.ai.cache import ResponseCache  # noqa: E402
from funscript_gen.ai.openai_compat import OpenAICompatProvider, encode_jpeg  # noqa: E402
from funscript_gen.ai.prompts import REGION_PROMPT, RegionPick, SceneAnalysis, default_bbox_format  # noqa: E402
from funscript_gen.ai.regions import MAX_KEYFRAMES, _iou, candidates  # noqa: E402
from funscript_gen.cli import parse_generate_args  # noqa: E402
from funscript_gen.config import Settings  # noqa: E402
from funscript_gen.direction import _cosine, flip_by_asymmetry, flip_by_parts, motion_size, toggle_flip  # noqa: E402
from funscript_gen.export.funscript import Funscript  # noqa: E402
from funscript_gen.options import build, for_analysis  # noqa: E402
from funscript_gen.pipeline import PipelineResult, finalize, render, render_signals  # noqa: E402
from funscript_gen.report import debug_data  # noqa: E402
from funscript_gen.signal.process import analyze, reference_scale, scene_scale, to_actions  # noqa: E402
from funscript_gen.tracking.flow import MIN_AMPLITUDE_PX  # noqa: E402
from funscript_gen.tracking.metrics import Roi  # noqa: E402
from funscript_gen.tracking.parts import distance_sign  # noqa: E402
from funscript_gen.validate import Clip, score  # noqa: E402
from funscript_gen.video.scenes import Scene, detect_scenes  # noqa: E402

OUT_DIR = Path("out/vn1_vn2")
CACHE_ROOT = OUT_DIR / "cache"
SIGNAL_CACHE_DIR = OUT_DIR / "cand_signals"


# --- Isolated cache & signal helpers --------------------------------------------------------------------------------


def make_isolated_provider(variant: str, settings: Settings | None = None, enabled: bool = True) -> OpenAICompatProvider:
    s = settings or Settings()
    cache = ResponseCache(directory=(CACHE_ROOT / variant) if enabled else (OUT_DIR / "_nocache"), enabled=enabled)
    return OpenAICompatProvider(
        s.vllm_base_url,
        s.vllm_api_key,
        s.vllm_model,
        image_max_side=s.vllm_image_max_side,
        timeout_s=s.vllm_timeout_s,
        cache=cache,
    )


def get_vn1_scene_signals(
    clip: Clip, an, scene_idx: int, rois: list[Roi],
) -> dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, float]]:
    """Read-only lookup in out/vn3/cand_signals/ first, computing missing ROIs into out/vn1_vn2/cand_signals/."""
    cached: dict[str, Any] = {}
    for directory in (VN3_SIGNAL_CACHE_DIR, SIGNAL_CACHE_DIR):
        path = directory / f"{clip.name}_{scene_idx}.npz"
        if path.exists():
            with np.load(path, allow_pickle=False) as data:
                keys = json.loads(str(data["keys"]))
                for k in keys:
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
    schema: type[BaseModel],
    extra_key: str = "",
):
    """Call OpenAICompatProvider with deterministic isolated disk cache (optional extra_key in hash)."""
    json_schema = schema.model_json_schema()
    prompt_key = f"{prompt}\n__extra__:{extra_key}" if extra_key else prompt
    key = ResponseCache.key(provider.model, prompt_key, json_schema, jpegs)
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


def _print_sign_summary(name: str, scores: dict[str, dict], base: dict[str, dict], clip_list: list[Clip]) -> dict[str, Any]:
    out = {}
    parts = []
    for g in ("dev", "test", "dev2", "dev3", "all"):
        names = [c.name for c in clip_list if (g == "all" or c.group == g) and c.name in scores and c.name in base]
        if not names:
            continue
        ok = sum(scores[n].get("sign_ok", 0) for n in names)
        tot = sum(scores[n].get("sign_n", 0) for n in names)
        bok = sum(base[n].get("sign_ok", 0) for n in names)
        btot = sum(base[n].get("sign_n", 0) for n in names)
        out[g] = {"ok": ok, "n": tot, "base_ok": bok, "base_n": btot}
        parts.append(f"{g}: {bok}/{btot}->{ok}/{tot} ({ok - bok:+d})")
    print(f"  sign_ok [{name}]: " + " | ".join(parts))
    return out


# --- VN2: VLM Point Grounding for partner anchor & penis base --------------------------------------------------------


class PartnerAnchorGround(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contact_type: Literal["vaginal", "oral", "manual", "anal", "other", "none"]
    who_moves_more: Literal["male", "partner", "both"] = Field(
        description="who moves faster/more along the penis axis: male body/hips, partner head/hand/hips, or both"
    )
    partner_entry_x: int = Field(
        ge=0, le=1000,
        description="x coordinate (0..1000) of the partner's contact/entry opening (mouth, hand, vulva, or anus) in the reference frame",
    )
    partner_entry_y: int = Field(
        ge=0, le=1000,
        description="y coordinate (0..1000) of the partner's contact/entry opening in the reference frame",
    )
    penis_base_x: int = Field(
        ge=0, le=1000,
        description="x coordinate (0..1000) of the root/base of the penis attached to the male pelvis in the reference frame",
    )
    penis_base_y: int = Field(
        ge=0, le=1000,
        description="y coordinate (0..1000) of the root/base of the penis in the reference frame",
    )


VN2_PROMPT = """\
The images above are frames from one continuous shot of an adult anime video, in time order.
A cyan bounding box labeled [P] marks the detected penis in frames where it was found.
Locate two anatomical anchor points in the FIRST frame marked with [P] (or Frame 1 if none is marked):
1. partner_entry_x, partner_entry_y: the exact entry opening or contact center on the partner's body \
(lips/mouth, gripping hand, vulva, or anus/buttocks) where the penis enters or strokes into.
2. penis_base_x, penis_base_y: the base/root of the penis where it attaches to the male's groin/pelvis \
(the end opposite the tip).
Also report contact_type and who_moves_more ("male" if the male pelvis/penis thrusts more, \
"partner" if the partner's head/hand/hips move more, or "both").
Coordinates are normalized integers 0..1000 (0,0 = top-left, 1000,1000 = bottom-right)."""


def _prepare_vn2_frames(sc: Scene, parts_found: tuple[list[float], list[list], tuple[int, int]]) -> tuple[list[np.ndarray], str]:
    times, boxes, (pw, ph) = parts_found
    t_arr = np.asarray(times, float)
    out_frames: list[np.ndarray] = []
    marked_indices: list[int] = []
    for k, kf in enumerate(sc.keyframes, 1):
        img = kf.image.copy()
        fh, fw = img.shape[:2]
        if len(t_arr):
            j = int(np.argmin(np.abs(t_arr - kf.t_ms)))
            if abs(float(t_arr[j]) - kf.t_ms) <= 250.0:
                pen = [b for b in boxes[j] if b[1] == "penis"]
                if pen and pw > 0 and ph > 0:
                    (x1, y1, x2, y2), _, _ = max(pen, key=lambda b: b[2])
                    p1 = (int(round(x1 * fw / pw)), int(round(y1 * fh / ph)))
                    p2 = (int(round(x2 * fw / pw)), int(round(y2 * fh / ph)))
                    cv2.rectangle(img, p1, p2, (255, 255, 0), 2)
                    cv2.putText(img, "P", (p1[0] + 2, max(16, p1[1] - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 0), 2)
                    marked_indices.append(k)
        out_frames.append(img)
    ref_idx = marked_indices[0] if marked_indices else 1
    note = f"Marked cyan [P] on Frame(s) {marked_indices}; point coordinates refer to Frame {ref_idx}."
    return out_frames, note


def _has_valid_penis(parts_found, opts) -> bool:
    if parts_found is None:
        return False
    times, boxes, size = parts_found
    if len(times) < 20 or len(boxes) != len(times):
        return False
    w, h = size
    pen_count = 0
    edge_flags = []
    for fb in boxes:
        pen = [b for b in fb if b[1] == "penis"]
        if pen:
            pen_count += 1
            (x1, y1, x2, y2), _, _ = max(pen, key=lambda b: b[2])
            edge_flags.append(x1 <= 2 or y1 <= 2 or x2 >= w - 2 or y2 >= h - 2)
    cover = pen_count / len(boxes)
    edge = float(np.mean(edge_flags)) if edge_flags else 1.0
    return cover >= opts.part_min_cover and edge < opts.part_max_edge


def compute_vn2_distances(
    parts_found: tuple[list[float], list[list], tuple[int, int]],
    ground: PartnerAnchorGround,
) -> dict[str, np.ndarray] | None:
    """Compute the 5 candidate distance arrays (high = pulled out, NaN when penis missing) for one scene."""
    if ground.contact_type == "none":
        return None
    times, boxes, (w, h) = parts_found
    diag = float(np.hypot(w, h))
    if diag <= 0 or w <= 0 or h <= 0:
        return None
    entry = np.array([ground.partner_entry_x * w / 1000.0, ground.partner_entry_y * h / 1000.0], float)
    base = np.array([ground.penis_base_x * w / 1000.0, ground.penis_base_y * h / 1000.0], float)
    vec = entry - base
    norm = float(np.hypot(vec[0], vec[1]))
    if norm < 1e-3 * diag:
        return None
    u = vec / norm
    base_p = float(np.dot(base, u))
    entry_p = float(np.dot(entry, u))

    n = len(boxes)
    d_center = np.full(n, np.nan)
    d_base = np.full(n, np.nan)
    d_tip = np.full(n, np.nan)
    d_span = np.full(n, np.nan)

    for i, fb in enumerate(boxes):
        pen = [b for b in fb if b[1] == "penis"]
        if not pen:
            continue
        (x1, y1, x2, y2), _, _ = max(pen, key=lambda b: b[2])
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        min_proj = min(x1 * u[0], x2 * u[0]) + min(y1 * u[1], y2 * u[1])
        max_proj = max(x1 * u[0], x2 * u[0]) + max(y1 * u[1], y2 * u[1])
        d_center[i] = float(np.hypot(cx - entry[0], cy - entry[1])) / diag
        d_base[i] = (entry_p - min_proj) / diag
        d_tip[i] = (max_proj - base_p) / diag
        d_span[i] = (max_proj - min_proj) / diag

    if ground.who_moves_more == "male":
        d_hybrid = d_base
        d_hybrid_span = d_base
    elif ground.who_moves_more == "partner":
        d_hybrid = d_tip
        d_hybrid_span = d_tip
    else:
        d_hybrid = d_center
        d_hybrid_span = d_span

    return {
        "vn2_center_dist": d_center,
        "vn2_base_end_dist": d_base,
        "vn2_tip_exposure": d_tip,
        "vn2_span_len": d_span,
        "vn2_hybrid_who": d_hybrid,
        "vn2_hybrid_span": d_hybrid_span,
    }


def _flip_by_vn2_fallback(plans, opts, vn2_dists: dict[int, np.ndarray], threshold: float) -> None:
    """Apply VN2 distance_sign ONLY on chunk groups where native penis_vulva_distance did not yield a clear sign."""
    todo = [p for p in plans if p.signal is not None and p.flow_position is not None and not p.skip]
    if not todo:
        return
    p_sig = replace(opts.signal, min_amplitude=MIN_AMPLITUDE_PX)
    out = -1.0 if opts.invert else 1.0
    groups: list[list] = []
    for plan in todo:
        prev = groups[-1][-1] if groups else None
        linked = (
            prev is not None
            and plan.scene.continued
            and prev.scene.index == plan.scene.index - 1
            and plan.sign_pattern is not None
            and prev.sign_pattern is not None
            and _cosine(plan.sign_pattern, prev.sign_pattern) >= opts.chunk_align_similarity
        )
        if linked:
            groups[-1].append(plan)
        else:
            groups.append([plan])

    for group in groups:
        # Respect native penis_vulva_distance whenever that group already had a clear native part_sign
        native_clear = [
            (pl.part_sign, pl.scene.end_ms - pl.scene.start_ms)
            for pl in group
            if pl.part_sign is not None and abs(pl.part_sign) >= opts.part_sign_threshold
        ]
        if native_clear:
            continue
        vn2_clear: list[tuple[float, float]] = []
        vn2_vals: dict[int, float] = {}
        for pl in group:
            dist = vn2_dists.get(pl.scene.index)
            if dist is None or pl.parts_found is None:
                continue
            times = pl.parts_found[0]
            t, x = pl.flow_position
            r = distance_sign(np.asarray(times, float), dist, t, x, opts.part_fps, opts.part_min_cover)
            if r is not None:
                val = out * r
                vn2_vals[pl.scene.index] = val
                if abs(val) >= threshold:
                    vn2_clear.append((val, pl.scene.end_ms - pl.scene.start_ms))
        if not vn2_clear:
            continue
        ps = sum(s * d for s, d in vn2_clear) / sum(d for _, d in vn2_clear)
        if abs(ps) < threshold:
            continue
        for pl in group:
            if pl.scene.index in vn2_vals:
                pl.part_sign = vn2_vals[pl.scene.index]
        if ps < 0:
            for pl in group:
                t, x = pl.flow_position
                pl.flow_position, pl.part_flipped = (t, -x), True
                if pl.part_sign is not None:
                    pl.part_sign = -pl.part_sign
                if pl.sign_pattern is not None:
                    pl.sign_pattern = -pl.sign_pattern
                pl.signal = analyze(t, -x, p_sig)


def render_with_vn2(analysis, opts, vn2_dists: dict[int, np.ndarray], threshold: float):
    plans = render_signals(analysis, opts)
    if opts.part_sign:
        flip_by_parts(plans, opts, analysis.parts_error)
        _flip_by_vn2_fallback(plans, opts, vn2_dists, threshold)
    flip_by_asymmetry(plans, opts, analysis.envelope)
    for mode in ("flow", "pose"):
        group = [p.signal for p in plans if p.mode == mode and p.signal is not None]
        scale = reference_scale(group, opts.signal)
        for sig in group:
            sig.actions = to_actions(sig, opts.signal, scene_scale(scale, sig, opts.signal))
    for p in plans:
        if p.scene.index in opts.flip_scenes:
            toggle_flip(p)
    actions = finalize(plans, opts)
    script = Funscript(actions=actions, metadata={"title": analysis.video.stem}).normalized()
    return PipelineResult(
        script,
        plans,
        part_device=analysis.part_device if opts.part_sign else None,
        analysis=analysis,
        flow_device=analysis.flow_device,
        ai_notice=getattr(analysis, "ai_notice", None),
    )


def run_test_vn2(clip_list: list[Clip], run_dir: Path = BASELINE_RUN) -> dict[str, Any]:
    print("\n" + "=" * 72)
    print(f"Subexperiment VN2: VLM Point Grounding for partner anchor on {len(clip_list)} clips")
    print("=" * 72)
    settings = Settings()
    prov = make_isolated_provider("vn2_anchor", settings, enabled=True)
    given, preset = parse_generate_args([])

    formulas = (
        "vn2_center_dist",
        "vn2_base_end_dist",
        "vn2_tip_exposure",
        "vn2_span_len",
        "vn2_hybrid_who",
        "vn2_hybrid_span",
    )

    grounds_by_clip: dict[str, dict[int, PartnerAnchorGround]] = {}
    latencies: list[float] = []
    contact_counts: dict[str, int] = defaultdict(int)
    who_counts: dict[str, int] = defaultdict(int)

    # Diagnostic tallies per group ("has_pussy" vs "missing_pussy")
    diag_stats: dict[str, dict[str, dict[str, int]]] = {
        "has_pussy": {f: defaultdict(int) for f in formulas},
        "missing_pussy": {f: defaultdict(int) for f in formulas},
    }
    wrong_scene_fixes: dict[str, dict[str, int]] = {f: defaultdict(int) for f in formulas}

    t0 = time.monotonic()
    for ci, c in enumerate(clip_list, 1):
        an = load_base_analysis(c, run_dir)
        opts = build(for_analysis(an.key, given, preset))
        res_base = render(an, opts)

        elig_plans = [
            p for p in res_base.plans
            if p.mode == "flow" and not p.skip and p.flow_position is not None and _has_valid_penis(p.parts_found, opts)
        ]
        grounds_by_clip[c.name] = {}
        if not elig_plans:
            print(f"  [{ci:2d}/{len(clip_list)}] {c.name:5s}: 0 eligible penis scenes", flush=True)
            continue

        scs = detect_scenes(c.video, threshold=an.key.get("scene_threshold", 30.0))
        assert len(scs) == len(an.plans), f"{c.name}: scene count mismatch"

        ref_actions = json.loads(c.reference.read_text(encoding="utf-8"))["actions"]
        ref_t = np.array([a["at"] for a in ref_actions], float)
        ref_v = np.array([a["pos"] for a in ref_actions], float)
        out_t = np.array([a.at for a in res_base.funscript.actions], float)
        out_v = np.array([a.pos for a in res_base.funscript.actions], float)

        jobs = [(p, scs[p.scene.index]) for p in elig_plans]

        def process_one(item):
            p, sc = item
            frames, frame_note = _prepare_vn2_frames(sc, p.parts_found)
            jpegs = [encode_jpeg(f, settings.vllm_image_max_side) for f in frames]
            labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]
            prompt = f"{VN2_PROMPT}\nNote: {frame_note}"
            ans, dt = _cached_call(prov, labels, jpegs, prompt, PartnerAnchorGround)
            return p, ans, dt

        with ThreadPoolExecutor(max_workers=settings.vllm_concurrency) as pool:
            results = list(pool.map(process_one, jobs))

        pre_plans = render_signals(an, opts)
        flip_by_parts(pre_plans, opts, an.parts_error)

        for p_res, ans, dt in results:
            sidx = p_res.scene.index
            grounds_by_clip[c.name][sidx] = ans
            if dt > 0:
                latencies.append(dt)
            contact_counts[ans.contact_type] += 1
            who_counts[ans.who_moves_more] += 1

            # Determine clear GT alignment & current baseline correctness
            grid = np.arange(p_res.scene.start_ms, p_res.scene.end_ms, 50.0)
            if len(grid) < 10 or len(ref_t) < 2 or len(out_t) < 2:
                continue
            rv = np.interp(grid, ref_t, ref_v)
            ov = np.interp(grid, out_t, out_v)
            if rv.std() < 1e-6 or ov.std() < 1e-6:
                continue
            r_out_gt = float(np.corrcoef(rv, ov)[0, 1])
            if abs(r_out_gt) < 0.3:
                continue
            base_wrong = r_out_gt < 0

            # Pre-asym flow signal (what flip_by_parts inspects)
            pre_p = pre_plans[sidx]
            has_pussy = pre_p.part_sign is not None and abs(pre_p.part_sign) >= opts.part_sign_threshold
            bucket = "has_pussy" if has_pussy else "missing_pussy"

            # Native sign agreement vs baseline output
            out_dir = -1.0 if opts.invert else 1.0
            # Expected sign of (dist vs pre_p.flow_position): positive means pre_p matches GT orientation
            # Wait: check directly what flip_by_parts + align does vs GT!
            ft_pre, fx_pre = pre_p.flow_position
            # True sign of pre_p relative to GT funscript:
            fv_pre = np.interp(grid, ft_pre, fx_pre)
            if fv_pre.std() < 1e-6:
                continue
            pre_matches_gt = (out_dir * float(np.corrcoef(fv_pre, rv)[0, 1])) > 0

            dists = compute_vn2_distances(p_res.parts_found, ans)
            if dists is None:
                for f in formulas:
                    diag_stats[bucket][f]["skipped_geom"] += 1
                continue

            times_arr = np.asarray(p_res.parts_found[0], float)
            for f, arr in dists.items():
                ds = distance_sign(times_arr, arr, ft_pre, fx_pre, opts.part_fps, opts.part_min_cover)
                if ds is None or abs(ds) < 0.2:
                    diag_stats[bucket][f]["unclear"] += 1
                    continue
                pred_keep = (out_dir * ds) > 0
                if pred_keep == pre_matches_gt:
                    diag_stats[bucket][f]["agree"] += 1
                    if not has_pussy and base_wrong and not pred_keep:
                        wrong_scene_fixes[f]["fixed_wrong_scene"] += 1
                else:
                    diag_stats[bucket][f]["disagree"] += 1
                    if not has_pussy and not base_wrong and not pred_keep:
                        wrong_scene_fixes[f]["broke_right_scene"] += 1

        del scs, jobs
        print(f"  [{ci:2d}/{len(clip_list)}] {c.name:5s}: {len(elig_plans):2d} penis scenes grounded", flush=True)

    print(f"\nVN2 grounding completed in {time.monotonic() - t0:.1f}s "
          f"(uncached={len(latencies)}, avg={np.mean(latencies):.2f}s if uncached)")
    print(f"  contact_type counts: {dict(contact_counts)}")
    print(f"  who_moves_more counts: {dict(who_counts)}")

    for bucket in ("has_pussy", "missing_pussy"):
        print(f"\n  Scene-level sign agreement vs GT-aligned pre-asym flow ({bucket}, |r|>=0.3 scenes, |ds|>=0.2):")
        for f in formulas:
            st = diag_stats[bucket][f]
            ag, dis, unc, sk = st["agree"], st["disagree"], st["unclear"], st["skipped_geom"]
            tot = ag + dis
            acc = (ag / tot * 100) if tot else 0.0
            extra = f" | fix={wrong_scene_fixes[f]['fixed_wrong_scene']}, broke={wrong_scene_fixes[f]['broke_right_scene']}" if bucket == "missing_pussy" else ""
            print(f"    {f:18s}: {ag:2d}/{tot:2d} ({acc:5.1f}%) | unclear={unc:2d} geom_skip={sk:2d}{extra}")

    # End-to-end render evaluation across all clips
    base_scores: dict[str, dict] = {}
    variant_scores: dict[str, dict[str, dict]] = {}
    configs = [(f, thr) for f in formulas for thr in (0.2, 0.3)]
    for f, thr in configs:
        variant_scores[f"{f}@{thr:.1f}"] = {}

    for c in clip_list:
        an = load_base_analysis(c, run_dir)
        opts = build(for_analysis(an.key, given, preset))
        base_scores[c.name] = render_and_score(c, an, opts)

        per_formula_dists: dict[str, dict[int, np.ndarray]] = {f: {} for f in formulas}
        for sidx, ans in grounds_by_clip[c.name].items():
            pf = an.plans[sidx].parts_found
            if pf is None:
                continue
            dmap = compute_vn2_distances(pf, ans)
            if dmap is None:
                continue
            for f, arr in dmap.items():
                per_formula_dists[f][sidx] = arr

        for f, thr in configs:
            vkey = f"{f}@{thr:.1f}"
            res_v = render_with_vn2(an, opts, per_formula_dists[f], thr)
            variant_scores[vkey][c.name] = score_result_local(c, res_v)

    tables = {}
    sign_tables = {}
    for vkey, sc_map in variant_scores.items():
        tables[vkey] = compare_tables(f"{vkey} vs baseline", sc_map, base_scores, clip_list)
        sign_tables[vkey] = _print_sign_summary(vkey, sc_map, base_scores, clip_list)

    return {
        "contact_counts": dict(contact_counts),
        "who_counts": dict(who_counts),
        "diag_stats": {b: {f: dict(d) for f, d in m.items()} for b, m in diag_stats.items()},
        "wrong_scene_fixes": {f: dict(d) for f, d in wrong_scene_fixes.items()},
        "tables": tables,
        "sign_tables": sign_tables,
    }


def score_result_local(clip: Clip, result) -> dict:
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / f"{clip.name}.funscript"
        dbg = out.with_suffix(".debug.json")
        result.funscript.save(out)
        dbg.write_text(json.dumps(debug_data(result)), encoding="utf-8")
        sc = score(clip.reference, out, dbg, False)
    return {
        "f1": sc["f1"],
        "f1_upright": sc.get("f1_upright"),
        "r100": sc["r100"],
        "sha": sc["sha"],
        "sign_ok": sc.get("sign_ok", 0),
        "sign_n": sc.get("sign_n", 0),
        "group": clip.group,
    }


# --- VN1: Motion-guided visual prompting & part/flow candidates -----------------------------------------------------


REGION_PROMPT_MOTION = """\
The first images are frames from one continuous shot of a video, in time order. The following \
images are sheets of numbered candidate regions. Each numbered panel is one region cut out of those \
frames, as a 2x2 grid (top-left = first frame, then top-right, bottom-left, bottom-right), with \
its candidate number and local optical-flow rhythm score shown in the corner.
A motion-tracking tool will measure the repeated back-and-forth movement between the two people \
inside ONE of these regions:
{metrics_table}
Use BOTH the images and the motion metrics above: pick the region with strong periodic rhythm AND \
actual visual contact where the two bodies touch and stroke against each other, avoiding periodic \
background sway or unrelated limb/hair bounce.
Return JSON: best = the number of that region, second = the next best region number."""


REGION_PROMPT_SPOT = """\
The first images are frames from one continuous shot of a video, in time order. Frame 1 includes a \
motion spotlight overlay (warm glow and yellow contours = highest movement across the frames). The \
following images are sheets of numbered candidate regions. Each numbered panel is one region cut \
out of those frames, as a 2x2 grid (top-left = first frame, then top-right, bottom-left, bottom-right).
A motion-tracking tool will measure the repeated back-and-forth movement between the two people \
inside ONE of these regions. Use the highlighted motion spotlight in Frame 1 together with the frames \
to pick the region that contains the active contact point where the two bodies touch and move against \
each other, with as little other movement (other body parts, background) as possible.
Return JSON: best = the number of that region, second = the next best region number."""


def make_motion_panel(frames: list[np.ndarray], roi: Roi, number: int, rhythm: float, panel_side: int = 384) -> np.ndarray:
    img = make_panel(frames, roi, number, panel_side=panel_side)
    # Replace top-left number badge cleanly with "#N r0.XX"
    label = f"{number} r{rhythm:.2f}"
    (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.85, 2)
    cv2.rectangle(img, (6, 6), (max(74, tw + 20), 48), (0, 0, 0), -1)
    cv2.putText(img, label, (12, 37), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 2)
    return img


def make_motion_sheets(frames: list[np.ndarray], regions: list[Roi], rhythms: list[float], panel_side: int = 384) -> list[np.ndarray]:
    panels = [make_motion_panel(frames, r, n, rhy, panel_side) for n, (r, rhy) in enumerate(zip(regions, rhythms), start=1)]
    out = []
    for k in range(0, len(panels), 4):
        group = panels[k : k + 4]
        group += [np.zeros_like(panels[0])] * (4 - len(group))
        out.append(np.vstack([np.hstack(group[:2]), np.hstack(group[2:])]))
    return out


def make_motion_spotlight(frames: list[np.ndarray]) -> np.ndarray:
    """Overlay a semi-transparent warm spotlight and contours of inter-frame motion onto Frame 1."""
    grays = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32) for f in frames[:MAX_KEYFRAMES]]
    if len(grays) >= 2:
        diff = np.mean([np.abs(grays[k + 1] - grays[k]) for k in range(len(grays) - 1)], axis=0)
    else:
        diff = np.zeros_like(grays[0])
    ksize = max(15, (min(diff.shape) // 16) | 1)
    diff = cv2.GaussianBlur(diff, (ksize, ksize), 0)
    p_hi = float(np.percentile(diff, 99.5)) if diff.size else 1.0
    norm = np.clip(diff / max(p_hi, 5.0), 0.0, 1.0)
    heat = cv2.applyColorMap((norm * 255.0).astype(np.uint8), cv2.COLORMAP_INFERNO).astype(np.float32)
    alpha = (0.38 * norm)[..., None]
    out = np.clip(frames[0].astype(np.float32) * (1.0 - alpha) + heat * alpha, 0, 255).astype(np.uint8)
    contours, _ = cv2.findContours((norm >= 0.45).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if contours:
        cv2.drawContours(out, contours, -1, (0, 255, 255), 2)
    return out


def _clamp_min_box(x1: float, y1: float, x2: float, y2: float, min_side: float = 0.20) -> Roi:
    cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    w = max(min_side, min(1.0, x2 - x1))
    h = max(min_side, min(1.0, y2 - y1))
    nx1 = min(max(0.0, cx - w / 2.0), 1.0 - w)
    ny1 = min(max(0.0, cy - h / 2.0), 1.0 - h)
    return (round(nx1, 4), round(ny1, 4), round(nx1 + w, 4), round(ny1 + h, 4))


def extra_part_flow_candidates(
    base_cands: list[tuple[str, Roi]],
    parts_found,
    full_pattern: np.ndarray | None,
) -> list[tuple[str, Roi]]:
    """Build extended candidate list adding `penis_ctx` and `flow_peak` if sufficiently distinct (IoU <= 0.85)."""
    cands = list(base_cands)

    # 1. penis_ctx: 2.5x expanded median detected penis box
    if parts_found is not None:
        _, boxes, (w, h) = parts_found
        pen_boxes = []
        if w > 0 and h > 0:
            for fb in boxes:
                pen = [b for b in fb if b[1] == "penis"]
                if pen:
                    (x1, y1, x2, y2), _, _ = max(pen, key=lambda b: b[2])
                    pen_boxes.append((x1 / w, y1 / h, x2 / w, y2 / h))
        if len(pen_boxes) >= 3:
            arr = np.asarray(pen_boxes, float)
            mx1, my1, mx2, my2 = np.median(arr, axis=0)
            cx, cy = (mx1 + mx2) / 2.0, (my1 + my2) / 2.0
            hw = 1.25 * (mx2 - mx1)
            hh = 1.25 * (my2 - my1)
            pen_roi = _clamp_min_box(cx - hw, cy - hh, cx + hw, cy + hh, min_side=0.25)
            if all(_iou(pen_roi, kept) <= 0.85 for _, kept in cands):
                cands.append(("penis_ctx", pen_roi))

    # 2. flow_peak: largest connected cluster with magnitude >= 0.5 * max_mag in full-frame flow pattern
    if full_pattern is not None and full_pattern.ndim == 3 and full_pattern.shape[2] == 2:
        mag = np.hypot(full_pattern[..., 0], full_pattern[..., 1])
        mmax = float(mag.max()) if mag.size else 0.0
        if mmax > 1e-6:
            rows, cols = mag.shape
            mask = (mag >= 0.5 * mmax).astype(np.uint8)
            num_lab, labels_img, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
            if num_lab > 1:
                # Pick connected component with highest integrated motion energy (not just largest area)
                best_energy, best_cc = -1.0, 1
                for cc in range(1, num_lab):
                    e = float(mag[labels_img == cc].sum())
                    if e > best_energy:
                        best_energy, best_cc = e, cc
                x0 = int(stats[best_cc, cv2.CC_STAT_LEFT])
                y0 = int(stats[best_cc, cv2.CC_STAT_TOP])
                bw = int(stats[best_cc, cv2.CC_STAT_WIDTH])
                bh = int(stats[best_cc, cv2.CC_STAT_HEIGHT])
                pad = 0.08
                fp_roi = _clamp_min_box(
                    x0 / cols - pad,
                    y0 / rows - pad,
                    (x0 + bw) / cols + pad,
                    (y0 + bh) / rows + pad,
                    min_side=0.20,
                )
                if all(_iou(fp_roi, kept) <= 0.85 for _, kept in cands):
                    cands.append(("flow_peak", fp_roi))

    return cands


def run_test_vn1(clip_list: list[Clip], run_dir: Path = BASELINE_RUN) -> dict[str, Any]:
    print("\n" + "=" * 72)
    print(f"Subexperiment VN1: Motion-guided RegionPick & extra candidates on {len(clip_list)} clips")
    print("=" * 72)
    settings = Settings()
    fmt = settings.vllm_bbox_format or default_bbox_format(settings.vllm_model)
    assert fmt == "rel1000"
    given, preset = parse_generate_args([])

    # Reuse out/vn3/cache/pick_apc_label READ-ONLY as our exact APC baseline if available, plus write into out/vn1_vn2/cache
    vn3_apc_cache = ResponseCache(directory=Path("out/vn3/cache/pick_apc_label"), enabled=True)
    prov_apc = OpenAICompatProvider(
        settings.vllm_base_url,
        settings.vllm_api_key,
        settings.vllm_model,
        image_max_side=settings.vllm_image_max_side,
        timeout_s=settings.vllm_timeout_s,
        cache=ResponseCache(directory=CACHE_ROOT / "pick_apc_label", enabled=True),
    )
    prov_mot = make_isolated_provider("vn1_motion_prompt", settings, enabled=True)
    prov_spot = make_isolated_provider("vn1_motion_spot", settings, enabled=True)
    prov_ext = make_isolated_provider("vn1_part_flow_cands", settings, enabled=True)

    full_k = roi_key((0.0, 0.0, 1.0, 1.0))

    picks_by_clip: dict[str, dict[int, dict[str, Any]]] = {}
    ext_cands_by_clip: dict[str, dict[int, list[tuple[str, Roi]]]] = {}
    flow_jobs: list[tuple[Clip, Any, int, list[Roi]]] = []
    stats: dict[str, int] = defaultdict(int)
    latencies: dict[str, list[float]] = defaultdict(list)

    t0 = time.monotonic()
    for ci, c in enumerate(clip_list, 1):
        an = load_base_analysis(c, run_dir)
        opts = build(for_analysis(an.key, given, preset))
        scs = detect_scenes(c.video, threshold=an.key.get("scene_threshold", 30.0))
        assert len(scs) == len(an.plans), f"{c.name}: scene count mismatch"

        # Preload precomputed candidate metrics & full pattern per scene on CPU before spawning VLM threads
        eligible = []
        for p, sc in zip(an.plans, scs):
            if p.mode == "flow" and not p.skip and isinstance(p.analysis, SceneAnalysis):
                frames = [f.image for f in sc.keyframes]
                h, w = frames[0].shape[:2]
                subj = _subject_boxes(p.analysis, fmt, w, h)
                base_cands = candidates(p.roi, subj)
                regs_base = [r for _, r in base_cands]
                sig_dict = get_vn1_scene_signals(c, an, p.scene.index, regs_base)

                rhythms = []
                amps = []
                for _, rk in base_cands:
                    t_k, x_k, _, _ = sig_dict[roi_key(rk)]
                    rhythms.append(_rhythm_score(t_k, x_k, opts.signal) if len(t_k) >= 3 else 0.0)
                    amps.append(motion_size(x_k))

                full_pat = sig_dict[full_k][2] if full_k in sig_dict else p.sign_pattern
                ext_cands = extra_part_flow_candidates(base_cands, p.parts_found, full_pat)
                kf_jpegs = [encode_jpeg(f, settings.vllm_image_max_side) for f in frames]
                eligible.append((p, sc, frames, kf_jpegs, base_cands, rhythms, amps, ext_cands))

        def process_scene(item):
            p, sc, frames, kf_jpegs, base_cands, rhythms, amps, ext_cands = item
            regs_base = [r for _, r in base_cands]
            base_labels = [f"Frame {i + 1} (t={kf.t_ms / 1000:.2f}s):" for i, kf in enumerate(sc.keyframes)]

            # 0. Exact APC baseline (check vn3 read-only cache first so 0 redundant requests)
            sh_std = make_sheets(frames, regs_base, panel_side=384)
            sh_std_jpegs = [encode_jpeg(img, settings.vllm_image_max_side) for img in sh_std]
            jpegs_std = kf_jpegs + sh_std_jpegs
            labels_std = base_labels + [f"Regions {4 * k + 1}-{min(4 * k + 4, len(regs_base))}:" for k in range(len(sh_std))]
            apc_key = ResponseCache.key(prov_apc.model, REGION_PROMPT, RegionPick.model_json_schema(), jpegs_std)
            apc_cached = vn3_apc_cache.get(apc_key)
            if apc_cached is not None:
                r_apc, dt_apc = RegionPick.model_validate(apc_cached), 0.0
            else:
                r_apc, dt_apc = _cached_call(prov_apc, labels_std, jpegs_std, REGION_PROMPT, RegionPick)

            # A. Motion-prompted sheets (rhythm badge on panel + rhythm/amp table in prompt)
            sh_mot = make_motion_sheets(frames, regs_base, rhythms, panel_side=384)
            jpegs_mot = kf_jpegs + [encode_jpeg(img, settings.vllm_image_max_side) for img in sh_mot]
            lines = [
                f"  Region {k} ({name}): rhythm={rhy:.2f}, amp={amp:.1f}px"
                for k, ((name, _), rhy, amp) in enumerate(zip(base_cands, rhythms, amps), start=1)
            ]
            prompt_mot = REGION_PROMPT_MOTION.format(metrics_table="\n".join(lines))
            r_mot, dt_mot = _cached_call(prov_mot, labels_std, jpegs_mot, prompt_mot, RegionPick)

            # B. Motion spotlight overlaid onto Frame 1 (keeps 4 keyframes + <=4 sheets = <=8 images)
            spot_f1 = make_motion_spotlight(frames)
            spot_f1_jpeg = encode_jpeg(spot_f1, settings.vllm_image_max_side)
            jpegs_spot = [spot_f1_jpeg, *kf_jpegs[1:], *sh_std_jpegs]
            r_spot, dt_spot = _cached_call(prov_spot, labels_std, jpegs_spot, REGION_PROMPT_SPOT, RegionPick)

            # C. Extra part/flow candidates (capped at 16 so <=4 sheets + 4 keyframes <= 8 images)
            ext_capped = ext_cands[:16]
            if len(ext_capped) == len(base_cands):
                r_ext, dt_ext = r_apc, 0.0
            else:
                regs_ext = [r for _, r in ext_capped]
                sh_ext = make_sheets(frames, regs_ext, panel_side=384)
                jpegs_ext = kf_jpegs + [encode_jpeg(img, settings.vllm_image_max_side) for img in sh_ext]
                labels_ext = base_labels + [
                    f"Regions {4 * k + 1}-{min(4 * k + 4, len(regs_ext))}:" for k in range(len(sh_ext))
                ]
                r_ext, dt_ext = _cached_call(prov_ext, labels_ext, jpegs_ext, REGION_PROMPT, RegionPick)

            return p.scene.index, base_cands, ext_capped, (r_apc, dt_apc), (r_mot, dt_mot), (r_spot, dt_spot), (r_ext, dt_ext)

        with ThreadPoolExecutor(max_workers=settings.vllm_concurrency) as pool:
            scene_results = list(pool.map(process_scene, eligible))

        picks_by_clip[c.name] = {}
        ext_cands_by_clip[c.name] = {}
        n_ext_flow = 0
        for sidx, base_cands, ext_cands, (r_apc, dt_apc), (r_mot, dt_mot), (r_spot, dt_spot), (r_ext, dt_ext) in scene_results:
            stats["eligible"] += 1
            for kname, dt in (("apc", dt_apc), ("mot", dt_mot), ("spot", dt_spot), ("ext", dt_ext)):
                if dt > 0:
                    latencies[kname].append(dt)
            ext_added = len(ext_cands) - len(base_cands)
            if ext_added > 0:
                stats["scenes_with_extra_cands"] += 1
                for en, _ in ext_cands[len(base_cands) :]:
                    stats[f"added_{en}"] += 1

            picks_by_clip[c.name][sidx] = {
                "apc": r_apc.best,
                "mot": r_mot.best,
                "spot": r_spot.best,
                "ext": r_ext.best,
            }
            ext_cands_by_clip[c.name][sidx] = ext_cands

            if r_mot.best != r_apc.best:
                stats["mot_vs_apc_diff"] += 1
            if r_spot.best != r_apc.best:
                stats["spot_vs_apc_diff"] += 1
            if r_ext.best != r_apc.best:
                stats["ext_vs_apc_diff"] += 1
            if 1 <= r_ext.best <= len(ext_cands) and ext_cands[r_ext.best - 1][0] in ("penis_ctx", "flow_peak"):
                stats[f"ext_picked_{ext_cands[r_ext.best - 1][0]}"] += 1

            # Check if ext picked any ROI not already in vn3/vn1 signal cache
            if 2 <= r_ext.best <= len(ext_cands):
                rk = ext_cands[r_ext.best - 1][1]
                flow_jobs.append((c, an, sidx, [rk]))
                if ext_cands[r_ext.best - 1][0] in ("penis_ctx", "flow_peak"):
                    n_ext_flow += 1

        del eligible, scs
        print(f"  [{ci:2d}/{len(clip_list)}] {c.name:5s}: {len(scene_results):2d} scenes (extra picked: {n_ext_flow})", flush=True)

    if flow_jobs:
        print("Checking/computing optical flow (6 workers) for picked regions...", flush=True)
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda job: get_vn1_scene_signals(*job), flow_jobs))

    # Score baseline (full-1112) + pick_apc_label + VN1 variants
    variants = ("pick_apc_label", "vn1_motion_prompt", "vn1_motion_spot", "vn1_part_flow_cands")
    vkey_map = {
        "pick_apc_label": ("apc", False),
        "vn1_motion_prompt": ("mot", False),
        "vn1_motion_spot": ("spot", False),
        "vn1_part_flow_cands": ("ext", True),
    }
    scores: dict[str, dict[str, dict]] = {"baseline": {}, **{v: {} for v in variants}}
    for c in clip_list:
        an = load_base_analysis(c, run_dir)
        opts = build(for_analysis(an.key, given, preset))
        scores["baseline"][c.name] = render_and_score(c, an, opts)

        for vname in variants:
            pkey, use_ext = vkey_map[vname]
            new_plans = []
            for p in an.plans:
                sidx = p.scene.index
                if sidx not in picks_by_clip[c.name]:
                    new_plans.append(p)
                    continue
                subj = _subject_boxes(p.analysis, "rel1000", 1000, 1000)
                cands = ext_cands_by_clip[c.name][sidx] if use_ext else candidates(p.roi, subj)
                best = picks_by_clip[c.name][sidx][pkey]
                if 2 <= best <= len(cands):
                    name_k, roi_k = cands[best - 1]
                    if roi_k == p.roi:
                        new_plans.append(
                            replace(p, pick_name=name_k, pick_roi=roi_k, pick_source=p.source,
                                    pick_pattern=p.sign_pattern, pick_margin=p.sign_margin)
                        )
                    elif roi_k == p.pick_roi and p.pick_source is not None:
                        new_plans.append(replace(p, pick_name=name_k, pick_roi=roi_k))
                    else:
                        sig_dict = get_vn1_scene_signals(c, an, sidx, [roi_k])
                        t_k, x_k, pat_k, mar_k = sig_dict[roi_key(roi_k)]
                        new_plans.append(
                            replace(p, pick_name=name_k, pick_roi=roi_k, pick_source=(t_k, x_k),
                                    pick_pattern=pat_k, pick_margin=mar_k)
                        )
                else:
                    new_plans.append(
                        replace(p, pick_name=None, pick_roi=None, pick_source=None,
                                pick_pattern=None, pick_margin=None)
                    )
            scores[vname][c.name] = render_and_score(c, replace(an, plans=new_plans), opts)

    elapsed = time.monotonic() - t0
    print(f"\nVN1 evaluation finished in {elapsed:.1f}s | stats: {dict(stats)}")
    for k, lats in latencies.items():
        if lats:
            print(f"  avg uncached latency [{k}]: {np.mean(lats):.2f}s over {len(lats)} calls")

    tables_vs_base = {}
    tables_vs_apc = {}
    for vname in variants:
        tables_vs_base[vname] = compare_tables(f"{vname} vs baseline", scores[vname], scores["baseline"], clip_list)
        if vname != "pick_apc_label":
            tables_vs_apc[vname] = compare_tables(f"{vname} vs pick_apc_label", scores[vname], scores["pick_apc_label"], clip_list)

    return {
        "stats": dict(stats),
        "avg_latencies": {k: round(float(np.mean(v)), 3) for k, v in latencies.items() if v},
        "vs_baseline": tables_vs_base,
        "vs_apc": tables_vs_apc,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--test-vn2", action="store_true")
    ap.add_argument("--test-vn1", action="store_true")
    ap.add_argument("--clips", default="dev,test,dev2")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()

    if not any((args.test_vn2, args.test_vn1, args.all)):
        ap.print_help()
        return 1

    _, clip_list = load_safe_clips(args.clips)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    res_path = OUT_DIR / "results.json"
    results = json.loads(res_path.read_text(encoding="utf-8")) if res_path.exists() else {}

    if args.all or args.test_vn2:
        results["vn2"] = run_test_vn2(clip_list)
    if args.all or args.test_vn1:
        results["vn1"] = run_test_vn1(clip_list)

    res_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved VN1/VN2 results to {res_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
