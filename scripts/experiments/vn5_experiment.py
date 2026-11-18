"""Offline experiment for VN5 Route A: pair existing 10 fps penis boxes with cached off-the-shelf
deepghs anime multi-part ONNX detectors (face, hand, booru_yolo body parts).

Never touches held-out groups (holdout, holdout2, holdout3) or ~/.cache/funscript-gen/ai/.
Caches detected boxes in out/vn5/cache/ and writes summary to out/vn5/results.json.

Usage:
  uv run python scripts/experiments/vn5_experiment.py
"""

from __future__ import annotations

import argparse
import ast
import gc
import json
import os
import pathlib
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download

if os.name == "nt":
    pathlib.PosixPath = pathlib.PurePosixPath  # allow analyses saved on Linux
else:
    pathlib.WindowsPath = pathlib.PureWindowsPath  # allow analyses saved on Windows

SCRIPTS_EXP_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_EXP_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_EXP_DIR))

from vn1_vn2_experiment import (  # noqa: E402
    PartnerAnchorGround,
    VN2_PROMPT,
    _has_valid_penis,
    _prepare_vn2_frames,
    _print_sign_summary,
    compute_vn2_distances,
    score_result_local,
)
from vn3_experiment import (  # noqa: E402
    BASELINE_RUN,
    compare_tables,
    load_base_analysis,
    load_safe_clips,
    render_and_score,
)

from funscript_gen.ai.cache import ResponseCache  # noqa: E402
from funscript_gen.ai.openai_compat import encode_jpeg  # noqa: E402
from funscript_gen.cli import parse_generate_args  # noqa: E402
from funscript_gen.config import Settings  # noqa: E402
from funscript_gen.direction import _cosine, flip_by_asymmetry, flip_by_parts, toggle_flip  # noqa: E402
from funscript_gen.export.funscript import Funscript  # noqa: E402
from funscript_gen.options import build, for_analysis  # noqa: E402
from funscript_gen.pipeline import PipelineResult, finalize, render, render_signals  # noqa: E402
from funscript_gen.signal.process import analyze, reference_scale, scene_scale, to_actions  # noqa: E402
from funscript_gen.tracking.flow import MIN_AMPLITUDE_PX  # noqa: E402
from funscript_gen.tracking.parts import DECODE_SIDE, decode, distance_sign  # noqa: E402
from funscript_gen.validate import Clip  # noqa: E402
from funscript_gen.video.decoder import iter_frames  # noqa: E402
from funscript_gen.video.scenes import detect_scenes  # noqa: E402

OUT_DIR = Path("out/vn5")
CACHE_DIR = OUT_DIR / "cache"

MODEL_SPECS = (
    ("face", "deepghs/anime_face_detection", "face_detect_v1_s/model.onnx", "784dc4c0bb692351ddcdbe6131a050b17d3025d5"),
    ("hand", "deepghs/anime_hand_detection", "hand_detect_v1.0_s/model.onnx", "dba2c5bec15fcee9ac4909b244a84e8783cf46a2"),
    ("booru", "deepghs/booru_yolo", "yolov8s_aa11/model.onnx", "0b38996f5c4dd9c391596c5d5579f44b1b8bc083"),
)

CLEFT_LABELS = frozenset({"vsplt", "vsprd", "split", "sprd"})
HIPS_LABELS = frozenset({"butt", "ass", "hip", "nopan"})
MIN_COVER = 0.45
CONF_THRES = 0.15


class MultiPartBundle:
    """Three shared ONNX CPU sessions with single 640x640 RGB preprocessing per frame."""

    def __init__(self, threads: int = 2, providers: str = "cpu") -> None:
        want = ["DmlExecutionProvider", "CPUExecutionProvider"] if providers == "dml" else ["CPUExecutionProvider"]
        self.sessions: dict[str, tuple[ort.InferenceSession, list[str]]] = {}
        for name, repo, filename, revision in MODEL_SPECS:
            path = hf_hub_download(repo, filename, revision=revision, local_files_only=True)
            so = ort.SessionOptions()
            so.intra_op_num_threads = threads
            so.enable_cpu_mem_arena = False
            so.add_session_config_entry("session.intra_op.allow_spinning", "0")
            sess = None
            if want[0] != "CPUExecutionProvider":
                try:
                    sess = ort.InferenceSession(str(path), so, providers=want)
                except Exception as exc:  # DirectML unavailable: fall back to CPU
                    print(f"  {name}: {want[0]} failed ({exc!s:.80}), using CPU", flush=True)
            if sess is None:
                sess = ort.InferenceSession(str(path), so, providers=["CPUExecutionProvider"])
            print(f"  {name}: ran on {sess.get_providers()[0]}", flush=True)
            names = ast.literal_eval(sess.get_modelmeta().custom_metadata_map["names"])
            labels = [names[i] for i in range(len(names))]
            self.sessions[name] = (sess, labels)

    def detect(self, image: np.ndarray, conf: float = CONF_THRES, iou: float = 0.7) -> dict[str, list]:
        h, w = image.shape[:2]
        rgb = cv2.cvtColor(cv2.resize(image, (640, 640), interpolation=cv2.INTER_LINEAR), cv2.COLOR_BGR2RGB)
        data = (rgb.transpose(2, 0, 1) / 255.0).astype(np.float32)[None]
        scale = (w / 640.0, h / 640.0)
        out: dict[str, list] = {}
        for name, (sess, labels) in self.sessions.items():
            (raw,) = sess.run(["output0"], {"images": data})
            boxes = decode(raw[0], labels, conf, iou, scale, (w, h))
            # Filter booru labels upfront to keep JSON cache compact
            if name == "booru":
                keep = CLEFT_LABELS | HIPS_LABELS | {"head"}
                boxes = [b for b in boxes if b[1] in keep]
            out[name] = [([round(float(v), 1) for v in b], lab, round(float(c), 3)) for b, lab, c in boxes]
        return out


def detect_scene_multiparts(
    bundle: MultiPartBundle,
    pool: ThreadPoolExecutor,
    clip: Clip,
    scene_idx: int,
    times: list[float],
    boxes: list[list],
    start_ms: float,
    span_end_ms: float,
) -> dict[str, Any]:
    """Load cached multi-part detections or stream-run on penis-present 10 fps frames up to `span_end_ms`."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = CACHE_DIR / f"{clip.name}_{scene_idx}.json"
    if cache_path.exists():
        return json.loads(cache_path.read_text(encoding="utf-8"))

    t_arr = np.asarray(times, float)
    keep_n = int(np.searchsorted(t_arr, span_end_ms))
    keep_n = max(min(keep_n, len(times)), min(20, len(times)))
    times_sub = times[:keep_n]
    boxes_sub = boxes[:keep_n]
    t_sub = np.asarray(times_sub, float)
    sub_end = float(times_sub[-1]) + 100.0 if times_sub else span_end_ms

    pen_indices = {i for i, fb in enumerate(boxes_sub) if any(b[1] == "penis" for b in fb)}
    seen_j: set[int] = set()
    dec_size = [0, 0]
    detections: dict[str, dict[str, list]] = {}
    batch: list[tuple[int, np.ndarray]] = []

    def flush_batch() -> None:
        if not batch:
            return
        res = list(pool.map(lambda item: (item[0], bundle.detect(item[1])), batch))
        for j, det in res:
            detections[str(j)] = det
        batch.clear()

    for fr in iter_frames(clip.video, target_fps=10.0, max_side=DECODE_SIDE, start_ms=start_ms, end_ms=sub_end):
        if fr.t_ms >= sub_end:
            break
        dec_size = [fr.image.shape[1], fr.image.shape[0]]
        if not len(t_sub):
            break
        j = int(np.argmin(np.abs(t_sub - fr.t_ms)))
        if abs(float(t_sub[j]) - fr.t_ms) <= 65.0 and j in pen_indices and j not in seen_j:
            seen_j.add(j)
            batch.append((j, fr.image.copy()))
            if len(batch) >= 8:
                flush_batch()
    flush_batch()

    payload = {
        "keep_n": keep_n,
        "times_sub": times_sub,
        "dec_size": dec_size,
        "pen_frames": len(pen_indices),
        "decoded_matched": len(detections),
        "detections": detections,
    }
    tmp = cache_path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.replace(cache_path)
    return payload


def _extract_group_points(
    boxes_sub: list[list],
    dets_by_idx: dict[str, dict[str, list]],
    w: int,
    h: int,
) -> tuple[dict[str, np.ndarray], dict[str, float], np.ndarray, np.ndarray]:
    """Compute filtered 10 fps partner centers (n, 2) for cleft/hips/mouth/hand and penis centers/boxes."""
    n = len(boxes_sub)
    diag = float(np.hypot(w, h))
    pen_centers = np.full((n, 2), np.nan)
    pen_boxes = np.full((n, 4), np.nan)
    pen_ok = np.zeros(n, dtype=bool)

    groups = ("cleft", "hips", "mouth", "hand")
    raw_cands: dict[str, list[list[tuple[float, float]]]] = {g: [[] for _ in range(n)] for g in groups}

    for i, fb in enumerate(boxes_sub):
        pen = [b for b in fb if b[1] == "penis"]
        if not pen:
            continue
        (x1, y1, x2, y2), _, _ = max(pen, key=lambda b: b[2])
        pen_boxes[i] = (x1, y1, x2, y2)
        pen_centers[i] = ((x1 + x2) / 2.0, (y1 + y2) / 2.0)
        pen_ok[i] = True

        det = dets_by_idx.get(str(i))
        if not det:
            continue

        # Booru cleft & hips
        for box, lab, _ in det.get("booru", []):
            bx, by = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
            if lab in CLEFT_LABELS:
                raw_cands["cleft"][i].append((bx, by))
            elif lab in HIPS_LABELS:
                raw_cands["hips"][i].append((bx, by))

        # Mouth: prefer anime_face_detection lower-center (72% down), else booru head lower-center (75% down)
        faces = det.get("face", [])
        if faces:
            for box, _, _ in faces:
                raw_cands["mouth"][i].append(((box[0] + box[2]) / 2.0, box[1] + 0.72 * (box[3] - box[1])))
        else:
            for box, lab, _ in det.get("booru", []):
                if lab == "head":
                    raw_cands["mouth"][i].append(((box[0] + box[2]) / 2.0, box[1] + 0.75 * (box[3] - box[1])))

        # Hand centers
        for box, _, _ in det.get("hand", []):
            raw_cands["hand"][i].append(((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0))

    n_pen = int(pen_ok.sum())
    pts_out: dict[str, np.ndarray] = {}
    cov_out: dict[str, float] = {}

    for g in groups:
        pts = np.full((n, 2), np.nan)
        for i in range(n):
            if pen_ok[i] and raw_cands[g][i]:
                px, py = pen_centers[i]
                best_pt = min(raw_cands[g][i], key=lambda pt: (pt[0] - px) ** 2 + (pt[1] - py) ** 2)
                pts[i] = best_pt
        valid = ~np.isnan(pts[:, 0])
        if valid.sum() >= 5:
            med = np.median(pts[valid], axis=0)
            dists = np.hypot(pts[:, 0] - med[0], pts[:, 1] - med[1])
            pts[valid & (dists > 0.35 * diag)] = np.nan
        pts_out[g] = pts
        cov_out[g] = float((~np.isnan(pts[:, 0]) & pen_ok).sum() / max(n_pen, 1))

    return pts_out, cov_out, pen_centers, pen_boxes


def compute_vn5_distances(
    times_sub: list[float],
    boxes_sub: list[list],
    dets_by_idx: dict[str, dict[str, list]],
    size: tuple[int, int],
    ground: PartnerAnchorGround | None,
) -> tuple[dict[str, tuple[np.ndarray, np.ndarray]], dict[str, float], dict[str, str]]:
    """Compute VN5 distance arrays over `times_sub` (HIGH = pulled out, LOW = inserted)."""
    w, h = size
    diag = float(np.hypot(w, h))
    t_sub_arr = np.asarray(times_sub, float)
    pts_by_grp, cov_by_grp, pen_centers, pen_boxes = _extract_group_points(boxes_sub, dets_by_idx, w, h)
    pen_valid = ~np.isnan(pen_centers[:, 0])
    if not pen_valid.any() or diag <= 0:
        return {}, cov_by_grp, {}
    med_pen = np.median(pen_centers[pen_valid], axis=0)

    covered = [g for g, cov in cov_by_grp.items() if cov >= MIN_COVER]
    if not covered:
        return {}, cov_by_grp, {}

    def med_dist_to_pen(g: str) -> float:
        pts = pts_by_grp[g]
        ok = ~np.isnan(pts[:, 0])
        mp = np.median(pts[ok], axis=0)
        return float(np.hypot(mp[0] - med_pen[0], mp[1] - med_pen[1]))

    nearest_grp = min(covered, key=med_dist_to_pen)

    # VLM-routed priority if cached PartnerAnchorGround is available
    routed_grp = nearest_grp
    if ground is not None:
        if ground.contact_type == "oral":
            prio = ("mouth", "hand", "cleft", "hips")
        elif ground.contact_type in ("vaginal", "anal"):
            prio = ("cleft", "hips", "hand", "mouth")
        elif ground.contact_type == "manual":
            prio = ("hand", "mouth", "cleft", "hips")
        else:
            prio = ()
        for candidate in prio:
            if candidate in covered:
                routed_grp = candidate
                break

    def axis_unit(g: str) -> np.ndarray | None:
        if ground is not None:
            entry = np.array([ground.partner_entry_x * w / 1000.0, ground.partner_entry_y * h / 1000.0], float)
            base = np.array([ground.penis_base_x * w / 1000.0, ground.penis_base_y * h / 1000.0], float)
            vec = entry - base
            norm = float(np.hypot(vec[0], vec[1]))
            if norm >= 0.02 * diag:
                return vec / norm
        pts = pts_by_grp[g]
        ok = ~np.isnan(pts[:, 0])
        mp = np.median(pts[ok], axis=0)
        vec = mp - med_pen
        norm = float(np.hypot(vec[0], vec[1]))
        return (vec / norm) if norm >= 1e-3 * diag else None

    def euclid_dist(g: str) -> np.ndarray:
        pts = pts_by_grp[g]
        return np.hypot(pen_centers[:, 0] - pts[:, 0], pen_centers[:, 1] - pts[:, 1]) / diag

    def signed_rel_proj(g: str) -> np.ndarray | None:
        u = axis_unit(g)
        if u is None:
            return None
        pts = pts_by_grp[g]
        n = len(boxes_sub)
        out = np.full(n, np.nan)
        for i in range(n):
            if np.isnan(pts[i, 0]) or np.isnan(pen_boxes[i, 0]):
                continue
            x1, y1, x2, y2 = pen_boxes[i]
            base_end = min(x1 * u[0], x2 * u[0]) + min(y1 * u[1], y2 * u[1])
            part_p = float(pts[i, 0] * u[0] + pts[i, 1] * u[1])
            out[i] = (part_p - base_end) / diag
        return out

    def partner_only_proj(g: str) -> np.ndarray | None:
        u = axis_unit(g)
        if u is None:
            return None
        pts = pts_by_grp[g]
        return (pts[:, 0] * u[0] + pts[:, 1] * u[1]) / diag

    dists: dict[str, tuple[np.ndarray, np.ndarray]] = {
        "vn5_nearest_euclid": (t_sub_arr, euclid_dist(nearest_grp)),
        "vn5_vlm_routed_euclid": (t_sub_arr, euclid_dist(routed_grp)),
    }
    p_near = signed_rel_proj(nearest_grp)
    if p_near is not None:
        dists["vn5_nearest_proj"] = (t_sub_arr, p_near)
    p_route = signed_rel_proj(routed_grp)
    if p_route is not None:
        dists["vn5_vlm_routed_proj"] = (t_sub_arr, p_route)
    p_only = partner_only_proj(routed_grp)
    if p_only is not None:
        dists["vn5_partner_only_proj"] = (t_sub_arr, p_only)

    return dists, cov_by_grp, {"nearest": nearest_grp, "routed": routed_grp}


def _flip_by_vn5_fallback(plans, opts, vn5_entries: dict[int, tuple[np.ndarray, np.ndarray]], threshold: float) -> None:
    """Apply VN5 distance_sign ONLY on chunk groups where native penis_vulva_distance had no clear sign."""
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
        native_clear = [
            (pl.part_sign, pl.scene.end_ms - pl.scene.start_ms)
            for pl in group
            if pl.part_sign is not None and abs(pl.part_sign) >= opts.part_sign_threshold
        ]
        if native_clear:
            continue
        vn5_clear: list[tuple[float, float]] = []
        vn5_vals: dict[int, float] = {}
        for pl in group:
            item = vn5_entries.get(pl.scene.index)
            if item is None:
                continue
            t_arr, dist = item
            t, x = pl.flow_position
            r = distance_sign(t_arr, dist, t, x, opts.part_fps, MIN_COVER)
            if r is not None:
                val = out * r
                vn5_vals[pl.scene.index] = val
                if abs(val) >= threshold:
                    vn5_clear.append((val, pl.scene.end_ms - pl.scene.start_ms))
        if not vn5_clear:
            continue
        ps = sum(s * d for s, d in vn5_clear) / sum(d for _, d in vn5_clear)
        if abs(ps) < threshold:
            continue
        for pl in group:
            if pl.scene.index in vn5_vals:
                pl.part_sign = vn5_vals[pl.scene.index]
        if ps < 0:
            for pl in group:
                t, x = pl.flow_position
                pl.flow_position, pl.part_flipped = (t, -x), True
                if pl.part_sign is not None:
                    pl.part_sign = -pl.part_sign
                if pl.sign_pattern is not None:
                    pl.sign_pattern = -pl.sign_pattern
                pl.signal = analyze(t, -x, p_sig)


def render_with_vn5(analysis, opts, vn5_entries: dict[int, tuple[np.ndarray, np.ndarray]], threshold: float):
    plans = render_signals(analysis, opts)
    if opts.part_sign:
        flip_by_parts(plans, opts, analysis.parts_error)
        _flip_by_vn5_fallback(plans, opts, vn5_entries, threshold)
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


def _lookup_vn2_ground(vn2_cache: ResponseCache, settings: Settings, sc, parts_found) -> PartnerAnchorGround | None:
    if not vn2_cache.enabled:
        return None
    frames, frame_note = _prepare_vn2_frames(sc, parts_found)
    jpegs = [encode_jpeg(f, settings.vllm_image_max_side) for f in frames]
    prompt = f"{VN2_PROMPT}\nNote: {frame_note}"
    key = ResponseCache.key(settings.vllm_model, prompt, PartnerAnchorGround.model_json_schema(), jpegs)
    cached = vn2_cache.get(key)
    return PartnerAnchorGround.model_validate(cached) if cached is not None else None


def run_vn5(clip_list: list[Clip], run_dir: Path = BASELINE_RUN, providers: str = "cpu") -> dict[str, Any]:
    print("\n" + "=" * 72)
    print(f"Subexperiment VN5 Route A: Cached deepghs ONNX partner parts on {len(clip_list)} clips")
    print("=" * 72)
    t_all = time.monotonic()
    bundle = MultiPartBundle(threads=2, providers=providers)
    settings = Settings()
    vn2_cache = ResponseCache(directory=Path("out/vn1_vn2/cache/vn2_anchor"), enabled=True)
    grounds_cache_path = OUT_DIR / "vn2_grounds.json"
    grounds_disk: dict[str, dict] = json.loads(grounds_cache_path.read_text(encoding="utf-8")) if grounds_cache_path.exists() else {}
    given, preset = parse_generate_args([])

    formulas = (
        "vn5_nearest_euclid",
        "vn5_vlm_routed_euclid",
        "vn5_nearest_proj",
        "vn5_vlm_routed_proj",
        "vn5_partner_only_proj",
        "vn5_tip_plus_partner",
    )

    cov_records: dict[str, dict[str, list[float]]] = {
        "has_pussy": defaultdict(list),
        "missing_pussy": defaultdict(list),
    }
    group_choice_counts: dict[str, int] = defaultdict(int)
    diag_stats: dict[str, dict[str, dict[str, int]]] = {
        "has_pussy": {f: defaultdict(int) for f in formulas},
        "missing_pussy": {f: defaultdict(int) for f in formulas},
    }
    wrong_fixes: dict[str, dict[str, int]] = {f: defaultdict(int) for f in formulas}
    vn5_entries_by_clip: dict[str, dict[str, dict[int, tuple[np.ndarray, np.ndarray]]]] = {
        f: defaultdict(dict) for f in formulas
    }

    total_frames_run = 0
    pool = ThreadPoolExecutor(max_workers=4)
    try:
        for ci, c in enumerate(clip_list, 1):
            an = load_base_analysis(c, run_dir)
            opts = build(for_analysis(an.key, given, preset))
            res_base = render(an, opts)

            elig = [
                p for p in res_base.plans
                if p.mode == "flow" and not p.skip and p.flow_position is not None and _has_valid_penis(p.parts_found, opts)
            ]
            if not elig:
                print(f"  [{ci:2d}/{len(clip_list)}] {c.name:5s}: 0 eligible penis scenes", flush=True)
                continue

            # Precompute native penis_vulva_distance clear mask to split has_pussy vs missing_pussy cleanly
            pre_plans = render_signals(an, opts)
            flip_by_parts(pre_plans, opts, an.parts_error)

            # Resolve cached VN2 groundings once per clip, persist to vn2_grounds.json, then free scenes immediately
            need_ground_keys = [f"{c.name}_{p.scene.index}" for p in elig if f"{c.name}_{p.scene.index}" not in grounds_disk]
            if need_ground_keys and vn2_cache.directory.exists():
                scs = detect_scenes(c.video, threshold=an.key.get("scene_threshold", 30.0))
                assert len(scs) == len(an.plans)
                for p_res in elig:
                    gk = f"{c.name}_{p_res.scene.index}"
                    if gk not in grounds_disk:
                        g = _lookup_vn2_ground(vn2_cache, settings, scs[p_res.scene.index], p_res.parts_found)
                        grounds_disk[gk] = g.model_dump(mode="json") if g is not None else None
                del scs
                gc.collect()
                OUT_DIR.mkdir(parents=True, exist_ok=True)
                grounds_cache_path.write_text(json.dumps(grounds_disk), encoding="utf-8")

            ref_acts = json.loads(c.reference.read_text(encoding="utf-8"))["actions"]
            ref_t = np.array([a["at"] for a in ref_acts], float)
            ref_v = np.array([a["pos"] for a in ref_acts], float)
            out_t = np.array([a.at for a in res_base.funscript.actions], float)
            out_v = np.array([a.pos for a in res_base.funscript.actions], float)

            t_clip = time.monotonic()
            clip_frames = 0
            for p_res in elig:
                sidx = p_res.scene.index
                pre_p = pre_plans[sidx]
                has_pussy = pre_p.part_sign is not None and abs(pre_p.part_sign) >= opts.part_sign_threshold
                bucket = "has_pussy" if has_pussy else "missing_pussy"
                span_ms = 6000.0 if has_pussy else 8000.0
                end_ms = min(p_res.scene.end_ms, p_res.scene.start_ms + span_ms)

                times, boxes, size = p_res.parts_found
                det_data = detect_scene_multiparts(
                    bundle, pool, c, sidx, times, boxes, p_res.scene.start_ms, end_ms,
                )
                clip_frames += det_data.get("decoded_matched", 0)
                total_frames_run += det_data.get("decoded_matched", 0)

                keep_n = det_data["keep_n"]
                times_sub = det_data["times_sub"]
                boxes_sub = boxes[:keep_n]
                g_raw = grounds_disk.get(f"{c.name}_{sidx}")
                ground = PartnerAnchorGround.model_validate(g_raw) if g_raw is not None else None

                dists_map, cov_map, chosen = compute_vn5_distances(
                    times_sub, boxes_sub, det_data["detections"], size, ground,
                )
                for grp, cv in cov_map.items():
                    cov_records[bucket][grp].append(cv)
                if "nearest" in chosen:
                    group_choice_counts[f"nearest_{chosen['nearest']}"] += 1
                if "routed" in chosen:
                    group_choice_counts[f"routed_{chosen['routed']}"] += 1

                # Also compute vn2_tip_exposure over `times_sub` when ground available for `vn5_tip_plus_partner`
                tip_sub = None
                if ground is not None:
                    d_vn2 = compute_vn2_distances((times_sub, boxes_sub, size), ground)
                    if d_vn2 is not None:
                        tip_sub = d_vn2["vn2_tip_exposure"]

                if tip_sub is not None and "vn5_vlm_routed_proj" in dists_map:
                    t_a, arr_p = dists_map["vn5_vlm_routed_proj"]
                    # Normalized mean of tip_exposure and dynamic partner projection where both valid
                    tip_ok = ~np.isnan(tip_sub)
                    par_ok = ~np.isnan(arr_p)
                    if tip_ok.sum() >= 10 and par_ok.sum() >= 10:
                        comb = np.full(len(times_sub), np.nan)
                        both = tip_ok & par_ok
                        if both.any():
                            t_z = (tip_sub[both] - tip_sub[both].mean()) / max(float(tip_sub[both].std()), 1e-6)
                            p_z = (arr_p[both] - arr_p[both].mean()) / max(float(arr_p[both].std()), 1e-6)
                            comb[both] = 0.5 * (t_z + p_z)
                            dists_map["vn5_tip_plus_partner"] = (t_a, comb)

                for fname, item in dists_map.items():
                    vn5_entries_by_clip[fname][c.name][sidx] = item

                # Clear scene-level sign agreement vs GT-aligned pre-asym flow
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
                out_dir = -1.0 if opts.invert else 1.0
                ft_pre, fx_pre = pre_p.flow_position
                fv_pre = np.interp(grid, ft_pre, fx_pre)
                if fv_pre.std() < 1e-6:
                    continue
                pre_matches_gt = (out_dir * float(np.corrcoef(fv_pre, rv)[0, 1])) > 0

                for fname in formulas:
                    item = dists_map.get(fname)
                    if item is None:
                        diag_stats[bucket][fname]["no_cover"] += 1
                        continue
                    t_sub_arr, d_arr = item
                    ds = distance_sign(t_sub_arr, d_arr, ft_pre, fx_pre, opts.part_fps, MIN_COVER)
                    if ds is None or abs(ds) < 0.2:
                        diag_stats[bucket][fname]["unclear"] += 1
                        continue
                    pred_keep = (out_dir * ds) > 0
                    if pred_keep == pre_matches_gt:
                        diag_stats[bucket][fname]["agree"] += 1
                        if not has_pussy and base_wrong and not pred_keep:
                            wrong_fixes[fname]["fixed_wrong_scene"] += 1
                    else:
                        diag_stats[bucket][fname]["disagree"] += 1
                        if not has_pussy and not base_wrong and not pred_keep:
                            wrong_fixes[fname]["broke_right_scene"] += 1

            del an, res_base, pre_plans
            gc.collect()
            print(f"  [{ci:2d}/{len(clip_list)}] {c.name:5s}: {len(elig):2d} scenes, {clip_frames:4d} frames ({time.monotonic() - t_clip:.1f}s)", flush=True)
    finally:
        pool.shutdown(wait=True)

    print(f"\nVN5 ONNX scan & scene diag completed in {time.monotonic() - t_all:.1f}s (frames matched={total_frames_run})")
    print(f"  Chosen group counts: {dict(group_choice_counts)}")
    for bucket in ("has_pussy", "missing_pussy"):
        cov_str = ", ".join(
            f"{g}={np.mean(v):.1%} (cov>=0.45: {sum(x >= MIN_COVER for x in v)}/{len(v)})"
            for g, v in cov_records[bucket].items()
        )
        print(f"  Coverage [{bucket}]: {cov_str}")

    # Sanity-check baseline native pussy sign agreement on the same truncated times_sub
    for bucket in ("has_pussy", "missing_pussy"):
        print(f"\n  Scene-level sign agreement vs GT-aligned pre-asym flow ({bucket}, |r|>=0.3, |ds|>=0.2):")
        for fname in formulas:
            st = diag_stats[bucket][fname]
            ag, dis, unc, nc = st["agree"], st["disagree"], st["unclear"], st["no_cover"]
            tot = ag + dis
            acc = (100.0 * ag / tot) if tot else 0.0
            extra = f" | fix={wrong_fixes[fname]['fixed_wrong_scene']}, broke={wrong_fixes[fname]['broke_right_scene']}" if bucket == "missing_pussy" else ""
            print(f"    {fname:22s}: {ag:2d}/{tot:2d} ({acc:5.1f}%) | unclear={unc:2d} no_cov={nc:2d}{extra}")

    # End-to-end 46-clip render evaluation
    base_scores: dict[str, dict] = {}
    configs = [(fname, thr) for fname in formulas for thr in (0.2, 0.3)]
    variant_scores: dict[str, dict[str, dict]] = {f"{fn}@{thr:.1f}": {} for fn, thr in configs}

    for c in clip_list:
        an = load_base_analysis(c, run_dir)
        opts = build(for_analysis(an.key, given, preset))
        base_scores[c.name] = render_and_score(c, an, opts)
        for fn, thr in configs:
            vkey = f"{fn}@{thr:.1f}"
            res_v = render_with_vn5(an, opts, vn5_entries_by_clip[fn].get(c.name, {}), thr)
            variant_scores[vkey][c.name] = score_result_local(c, res_v)

    tables = {}
    sign_tables = {}
    for vkey, sc_map in variant_scores.items():
        tables[vkey] = compare_tables(f"{vkey} vs baseline", sc_map, base_scores, clip_list)
        sign_tables[vkey] = _print_sign_summary(vkey, sc_map, base_scores, clip_list)

    return {
        "group_choice_counts": dict(group_choice_counts),
        "coverage_summary": {
            b: {
                g: {"mean": round(float(np.mean(v)), 4), "ge_45": sum(x >= MIN_COVER for x in v), "n": len(v)}
                for g, v in m.items()
            }
            for b, m in cov_records.items()
        },
        "diag_stats": {b: {f: dict(d) for f, d in m.items()} for b, m in diag_stats.items()},
        "wrong_fixes": {f: dict(d) for f, d in wrong_fixes.items()},
        "tables": tables,
        "sign_tables": sign_tables,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--clips", default="dev,test,dev2")
    ap.add_argument("--reverse", action="store_true", help="walk the clip list in reverse order")
    ap.add_argument("--providers", default="cpu", choices=("cpu", "dml"))
    args = ap.parse_args()

    _, clip_list = load_safe_clips(args.clips)
    if args.reverse:
        clip_list = clip_list[::-1]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    res_path = OUT_DIR / "results.json"
    results = run_vn5(clip_list, providers=args.providers)
    res_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved VN5 results to {res_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
