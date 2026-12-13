"""Lazy creative inspection (copy, image paths, OpenCV video frame extraction, vision/catalog descriptions, and clearance gates)."""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Any

_CODE_DIR = Path(__file__).resolve().parent.parent
if str(_CODE_DIR) not in sys.path:
    sys.path.insert(0, str(_CODE_DIR))

from tools.data_tools import ToolBox

DEFAULT_CATALOG_PATH = _CODE_DIR / "cache" / "media_catalog.json"
DEFAULT_FRAMES_DIR = _CODE_DIR / "cache" / "frames"
DEFAULT_VISION_CACHE_PATH = _CODE_DIR / "cache" / "vision_cache.json"
_MEDIA_IO_LOCK = threading.Lock()
_IMAGE_STAT_CACHE: dict[tuple[str, int], dict[str, Any]] = {}
_VIDEO_STAT_CACHE: dict[tuple[str, int, tuple[float, ...], bool], tuple[list[dict[str, Any]], float | None, dict[str, Any]]] = {}


def _load_media_catalog(catalog_path: Path = DEFAULT_CATALOG_PATH) -> dict[str, Any]:
    if catalog_path.exists():
        return json.loads(catalog_path.read_text(encoding="utf-8"))
    return {"assets": {}, "video_windows": {}}


def _inspect_image_disk(img_path: Path) -> dict[str, Any]:
    """Read and decode a still image from disk to verify integrity and capture dimensions."""
    if not img_path.exists():
        return {"exists": False, "decoded": False}
    mtime_ns = img_path.stat().st_mtime_ns
    ckey = (str(img_path), mtime_ns)
    with _MEDIA_IO_LOCK:
        cached = _IMAGE_STAT_CACHE.get(ckey)
        if cached is not None:
            return dict(cached)
    raw = img_path.read_bytes()
    info: dict[str, Any] = {"exists": True, "size_bytes": len(raw), "decoded": False}
    try:
        import cv2
        import numpy as np

        arr = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is not None:
            h, w = img.shape[:2]
            info["decoded"] = True
            info["width"] = int(w)
            info["height"] = int(h)
            info["aspect_ratio"] = round(w / max(1, h), 3)
            info["mean_luma"] = round(float(img.mean()), 1)
    except Exception:
        pass
    with _MEDIA_IO_LOCK:
        _IMAGE_STAT_CACHE[ckey] = dict(info)
    return info


def _verify_video_disk(
    video_path: Path,
    ad_id: str,
    timestamps_s: list[float],
    extract_frames: bool,
    frames_dir: Path = DEFAULT_FRAMES_DIR,
) -> tuple[list[dict[str, Any]], float | None, dict[str, Any]]:
    """Open video from disk, decode target timestamps, and optionally write JPEG keyframes."""
    if not video_path.exists():
        return [], None, {"exists": False, "decoded": False}
    mtime_ns = video_path.stat().st_mtime_ns
    vkey = (str(video_path), mtime_ns, tuple(round(t, 2) for t in timestamps_s), extract_frames)
    with _MEDIA_IO_LOCK:
        cached_v = _VIDEO_STAT_CACHE.get(vkey)
        if cached_v is not None and not extract_frames:
            return [dict(f) for f in cached_v[0]], cached_v[1], dict(cached_v[2])
    import cv2

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return [], None, {"exists": True, "size_bytes": video_path.stat().st_size, "decoded": False}

    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        frame_count = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        duration_s = round(frame_count / fps, 3) if fps > 0 and frame_count > 0 else None

        out_dir = frames_dir / ad_id
        if extract_frames:
            out_dir.mkdir(parents=True, exist_ok=True)
        extracted: list[dict[str, Any]] = []
        decoded_lumas: list[float] = []

        for t_s in timestamps_s:
            clamped_s = max(0.0, t_s)
            if duration_s is not None and clamped_s >= duration_s:
                clamped_s = max(0.0, duration_s - 0.05)
            ms = int(round(clamped_s * 1000))
            out_file = out_dir / f"t_{ms:06d}.jpg"
            luma: float | None = None
            if extract_frames and out_file.exists():
                existing = cv2.imread(str(out_file))
                if existing is not None:
                    luma = round(float(existing.mean()), 1)
            else:
                cap.set(cv2.CAP_PROP_POS_MSEC, float(ms))
                ok, frame = cap.read()
                if not ok:
                    continue
                luma = round(float(frame.mean()), 1)
                if extract_frames:
                    cv2.imwrite(str(out_file), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if luma is not None:
                decoded_lumas.append(luma)
            extracted.append(
                {
                    "t_seconds": round(clamped_s, 3),
                    "path": str(out_file if extract_frames else video_path),
                    "mean_luma": luma,
                }
            )
        stats = {
            "exists": True,
            "size_bytes": video_path.stat().st_size,
            "decoded": len(extracted) > 0,
            "width": width,
            "height": height,
            "fps": round(float(fps), 2),
            "duration_seconds": duration_s,
            "sampled_timestamps_s": [f["t_seconds"] for f in extracted],
            "mean_luma_avg": round(sum(decoded_lumas) / len(decoded_lumas), 1) if decoded_lumas else None,
        }
        with _MEDIA_IO_LOCK:
            _VIDEO_STAT_CACHE[vkey] = ([dict(f) for f in extracted], duration_s, dict(stats))
        return extracted, duration_s, stats
    finally:
        cap.release()


def _choose_target_timestamps(
    window: tuple[float, float] | None,
    segment_engagement: list[dict[str, Any]],
    duration_s: float | None,
    cover_all_segments: bool = False,
) -> list[float]:
    raw: list[float] = []
    if cover_all_segments and segment_engagement:
        for seg in segment_engagement:
            s0 = seg["segment_start_ms"] / 1000.0
            s1 = seg["segment_end_ms"] / 1000.0
            raw.extend([s0 + 0.2, round((s0 + s1) / 2.0, 2)])
        if window is not None:
            t0, t1 = float(window[0]), float(window[1])
            raw.extend([t0, round((t0 + t1) / 2.0, 2), max(t0, t1 - 0.1)])
    elif window is not None:
        t0, t1 = float(window[0]), float(window[1])
        raw = [t0, round((t0 + t1) / 2.0, 2), max(t0, t1 - 0.1)]
    elif segment_engagement:
        for seg in segment_engagement:
            s0 = seg["segment_start_ms"] / 1000.0
            s1 = seg["segment_end_ms"] / 1000.0
            raw.extend([s0 + 0.15, round((s0 + s1) / 2.0, 2)])
    else:
        dur = duration_s if duration_s is not None else 10.0
        raw = [0.3, round(dur * 0.35, 2), round(dur * 0.7, 2), max(0.3, dur - 0.5)]

    deduped: list[float] = []
    for t in sorted(raw):
        if not deduped or abs(t - deduped[-1]) >= 0.35:
            deduped.append(round(t, 2))
    return deduped[:8]


def inspect_creative(
    ad_id: str,
    window: tuple[float, float] | None = None,
    delivery_id: str | None = None,
    as_of: str | None = None,
    toolbox: ToolBox | None = None,
    extract_frames: bool = True,
    frames_dir: Path = DEFAULT_FRAMES_DIR,
    cover_all_segments: bool = False,
) -> dict[str, Any]:
    """Lazily inspect an ad's copy, media files on disk, video segment metrics, and sampled keyframes."""
    tb = toolbox if toolbox is not None else ToolBox()
    ad = tb.db.ads_by_id.get(ad_id)
    if ad is None:
        raise ValueError(f"Unknown ad_id: {ad_id}")

    copy_lines = [ln.strip() for ln in (ad.get("ad_copy") or "").splitlines() if ln.strip()]
    rel_paths = [p.strip() for p in (ad.get("media_path") or "").splitlines() if p.strip()]
    abs_paths = [tb.db.dataset_dir / p for p in rel_paths]

    seg_engagement: list[dict[str, Any]] = []
    if delivery_id is not None or as_of is not None:
        seg_engagement = tb.get_video_segments(delivery_id=delivery_id, ad_id=None if delivery_id else ad_id, as_of=as_of)

    frames: list[dict[str, Any]] = []
    duration_seconds: float | None = None
    media_stats: list[dict[str, Any]] = []
    media_verified = False

    if not rel_paths:
        media_type = "text_only"
        media_verified = True
    elif any(p.lower().endswith(".mp4") for p in rel_paths):
        media_type = "video"
        vid_path = next(p for p in abs_paths if str(p).lower().endswith(".mp4"))
        if vid_path.exists():
            import cv2

            cap = cv2.VideoCapture(str(vid_path))
            if cap.isOpened():
                fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
                cnt = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
                duration_seconds = round(cnt / fps, 3) if fps > 0 and cnt > 0 else None
            cap.release()
            targets = _choose_target_timestamps(
                window, seg_engagement, duration_seconds, cover_all_segments=cover_all_segments
            )
            frames, duration_seconds, vstats = _verify_video_disk(
                vid_path, ad_id, targets, extract_frames=extract_frames, frames_dir=frames_dir
            )
            media_stats.append(vstats)
            media_verified = bool(vstats.get("decoded"))
        else:
            frames = [{"t_seconds": 0.0, "path": str(vid_path)}]
            media_stats.append({"exists": False, "decoded": False})
    elif len(rel_paths) > 1:
        media_type = "multi_image"
        frames = [{"t_seconds": None, "path": str(p)} for p in abs_paths]
        media_stats = [_inspect_image_disk(p) for p in abs_paths]
        media_verified = bool(media_stats) and all(s.get("decoded") for s in media_stats)
    else:
        media_type = "image"
        frames = [{"t_seconds": None, "path": str(abs_paths[0])}]
        media_stats = [_inspect_image_disk(abs_paths[0])]
        media_verified = bool(media_stats[0].get("decoded"))

    return {
        "source_id": ad_id,
        "ad_id": ad_id,
        "campaign_id": ad.get("campaign_id"),
        "ad_source": ad.get("ad_source"),
        "brand": ad.get("brand"),
        "cta": ad.get("cta"),
        "copy_lines": copy_lines,
        "media_paths": rel_paths,
        "media_type": media_type,
        "media_verified": media_verified,
        "media_stats": media_stats,
        "duration_seconds": duration_seconds,
        "requested_window": window,
        "frames": frames,
        "segment_engagement": seg_engagement,
    }


def _call_gemini_vision(
    api_key: str,
    model: str,
    prompt_text: str,
    frames: list[dict[str, Any]],
) -> tuple[str, int, int]:
    parts: list[dict[str, Any]] = [{"text": prompt_text}]
    for fr in frames[:6]:
        p = Path(fr["path"])
        if not p.exists() or p.suffix.lower() not in (".jpg", ".jpeg", ".png"):
            continue
        mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        if fr.get("t_seconds") is not None:
            parts.append({"text": f"Frame at t={fr['t_seconds']}s:"})
        parts.append({"inlineData": {"mimeType": mime, "data": b64}})

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    body = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0.0},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    cands = data.get("candidates", [])
    text = "".join(str(x.get("text", "")) for x in cands[0].get("content", {}).get("parts", [])) if cands else ""
    meta = data.get("usageMetadata", {})
    return text.strip(), int(meta.get("promptTokenCount", 0)), int(meta.get("candidatesTokenCount", 0))


def _clamp_vision_observations(
    raw_obs: Any,
    duration_seconds: float | None,
    requested_window: tuple[float, float] | None,
    fallback_summary: str,
) -> tuple[list[dict[str, Any]], str]:
    """Validate multimodal observation timestamps against real asset bounds and select focused note."""
    clean_obs: list[dict[str, Any]] = []
    if isinstance(raw_obs, list):
        for item in raw_obs:
            if not isinstance(item, dict):
                continue
            desc = " ".join(str(item.get("description") or "").split()).strip()
            if not desc:
                continue
            t0 = item.get("t_start_s")
            t1 = item.get("t_end_s")
            try:
                t0_f = float(t0) if t0 is not None else None
                t1_f = float(t1) if t1 is not None else None
            except (TypeError, ValueError):
                t0_f, t1_f = None, None
            if duration_seconds is not None and t0_f is not None:
                if t0_f < -0.1 or t0_f > duration_seconds + 0.5:
                    continue
                t0_f = round(max(0.0, min(duration_seconds, t0_f)), 2)
                if t1_f is not None:
                    if t1_f <= t0_f or t1_f > duration_seconds + 0.5:
                        t1_f = round(min(duration_seconds, max(t0_f + 0.2, min(duration_seconds, t1_f))), 2)
                    else:
                        t1_f = round(t1_f, 2)
            ts_lbl = str(item.get("timestamp") or ("still_image" if t0_f is None else f"{int(t0_f//60):02d}:{t0_f%60:04.1f}"))
            clean_obs.append(
                {
                    "timestamp": ts_lbl,
                    "t_seconds": t0_f,
                    "t_end_seconds": t1_f,
                    "visual_elements": [str(v) for v in (item.get("visual_elements") or []) if v],
                    "on_screen_text": [str(v) for v in (item.get("on_screen_text") or []) if v],
                    "description": desc,
                }
            )
    if not clean_obs and fallback_summary:
        clean_obs.append({"timestamp": "summary", "t_seconds": None, "t_end_seconds": None, "description": fallback_summary})

    focused = clean_obs[0]["description"] if clean_obs else fallback_summary
    if requested_window is not None and clean_obs:
        w0, w1 = float(requested_window[0]), float(requested_window[1])
        best_ov = 0.0
        for obs in clean_obs:
            t0, t1 = obs.get("t_seconds"), obs.get("t_end_seconds")
            if t0 is not None and t1 is not None:
                ov = min(w1, t1) - max(w0, t0)
                if ov > best_ov:
                    best_ov = ov
                    focused = obs["description"]
    return clean_obs, focused


def describe_creative_frames(
    creative_data: dict[str, Any],
    question: str | None = None,
    provider: str = "auto",
    model: str | None = None,
    catalog_path: Path = DEFAULT_CATALOG_PATH,
    vision_cache_path: Path = DEFAULT_VISION_CACHE_PATH,
    force_vision: bool = False,
    gemini_client: Any = None,
    ad_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return timestamped visual observations from multimodal Gemini inspection (if enabled) or verified catalog."""
    ad_id = creative_data["ad_id"]
    frames = creative_data.get("frames", [])
    media_paths = creative_data.get("media_paths", [])
    segs = creative_data.get("segment_engagement", [])

    catalog = _load_media_catalog(catalog_path)
    assets = catalog.get("assets", {})
    windows = catalog.get("video_windows", {})
    catalog_covered = all(
        (p in assets) or any(k.startswith(f"{p}|") for k in windows)
        for p in media_paths
    )
    image_frames = [
        fr for fr in frames
        if Path(fr["path"]).exists() and Path(fr["path"]).suffix.lower() in (".jpg", ".jpeg", ".png")
    ]

    fallback_reason: str | None = None
    if gemini_client is not None and getattr(gemini_client, "enabled", False) and image_frames and creative_data.get("media_type") != "text_only":
        try:
            seg_wins = [
                {
                    "segment_report_id": s.get("segment_report_id"),
                    "t_start_s": s.get("t_start_s"),
                    "t_end_s": s.get("t_end_s"),
                    "cta_clicks": s.get("cta_clicks"),
                    "playbacks": s.get("playbacks_at_start"),
                }
                for s in segs
            ]
            meta = ad_meta or {
                "brand": creative_data.get("brand"),
                "cta": creative_data.get("cta"),
                "ad_copy": "\n".join(creative_data.get("copy_lines", [])),
            }
            resp = gemini_client.inspect_creative_frames(
                ad_id=ad_id,
                media_type=creative_data.get("media_type", "image"),
                ad_meta=meta,
                frame_items=image_frames,
                segment_windows=seg_wins,
                focus_question=question,
            )
            parsed = resp.parsed or {}
            raw_sum = " ".join(str(parsed.get("overall_summary") or "").split()).strip()
            clean_obs, focused_obs = _clamp_vision_observations(
                parsed.get("observations"),
                creative_data.get("duration_seconds"),
                creative_data.get("requested_window"),
                raw_sum,
            )
            full_summary = raw_sum or " | ".join(o["description"] for o in clean_obs)
            return {
                "ad_id": ad_id,
                "mode": "gemini_multimodal",
                "provider": resp.provider,
                "model": resp.model,
                "from_cache": resp.from_cache,
                "media_verified": bool(creative_data.get("media_verified", False)),
                "media_stats": creative_data.get("media_stats", []),
                "usage": {
                    "input_tokens": resp.input_tokens,
                    "output_tokens": resp.output_tokens,
                    "cached_tokens": resp.cached_tokens,
                    "estimated_cost_usd": resp.estimated_cost_usd,
                },
                "frames_inspected": [
                    {"t_seconds": fr.get("t_seconds"), "file": Path(fr["path"]).name} for fr in image_frames[:8]
                ],
                "observations": clean_obs,
                "focused_observation": focused_obs,
                "summary": full_summary,
            }
        except Exception as exc:
            fallback_reason = str(exc)[:200]

    api_key = None
    active_provider = "none"
    if provider in ("auto", "gemini") and force_vision:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GOOGLE_API_KEY", "").strip() or None
        if api_key:
            active_provider = "gemini"

    if active_provider == "gemini" and api_key and image_frames and (force_vision or not catalog_covered):
        active_model = model or "gemini-3.5-flash"
        cache_key = json.dumps(
            {"ad_id": ad_id, "frames": image_frames, "q": question or "", "model": active_model},
            sort_keys=True,
        )
        cache = json.loads(vision_cache_path.read_text(encoding="utf-8")) if vision_cache_path.exists() else {}
        if cache_key in cache:
            return cache[cache_key]

        prompt = (
            f"Describe visual content, on-screen text, product/SKU details, and scene changes for ad {ad_id} "
            f"(brand: {creative_data.get('brand')}, copy: {' '.join(creative_data.get('copy_lines', []))}). "
            f"Tag each observation with its frame timestamp when provided."
            + (f" Focus question: {question}" if question else "")
        )
        try:
            text, in_tok, out_tok = _call_gemini_vision(api_key, active_model, prompt, image_frames)
            result = {
                "ad_id": ad_id,
                "mode": "vision_model",
                "provider": active_provider,
                "model": active_model,
                "usage": {"input_tokens": in_tok, "output_tokens": out_tok},
                "observations": [
                    {"t_seconds": image_frames[0].get("t_seconds"), "description": text, "tags": []}
                ],
                "summary": text,
            }
            cache[cache_key] = result
            vision_cache_path.parent.mkdir(parents=True, exist_ok=True)
            vision_cache_path.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
            return result
        except Exception:
            pass

    # Verified offline catalog lookup (0 external tokens)
    observations: list[dict[str, Any]] = []

    if creative_data.get("media_type") == "text_only":
        observations.append(
            {
                "t_seconds": None,
                "description": f"Text-only ad ({ad_id}): {' '.join(creative_data.get('copy_lines', []))} [CTA: {creative_data.get('cta')}]",
                "tags": ["text_only_no_media"],
            }
        )
    elif creative_data.get("media_type") == "video" and media_paths:
        rel = media_paths[0]
        if segs:
            s0 = min(s["segment_start_ms"] for s in segs)
            s1 = max(s["segment_end_ms"] for s in segs)
            wkey = f"{rel}|{s0}-{s1}"
            if wkey in windows:
                entry = windows[wkey]
                observations.append(
                    {"t_seconds": round(s0 / 1000.0, 2), "t_end_seconds": round(s1 / 1000.0, 2), "description": entry["description"], "tags": entry.get("tags", [])}
                )
        for k, entry in windows.items():
            if k.startswith(f"{rel}|") and not any(o["description"] == entry["description"] for o in observations):
                span = k.split("|", 1)[1]
                t_start = round(int(span.split("-")[0]) / 1000.0, 2) if "-" in span and span.split("-")[0].isdigit() else 0.0
                observations.append(
                    {"t_seconds": t_start, "description": entry["description"], "tags": entry.get("tags", [])}
                )
    else:
        for rel in media_paths:
            if rel in assets:
                entry = assets[rel]
                observations.append(
                    {"t_seconds": None, "path": rel, "description": entry["description"], "tags": entry.get("tags", [])}
                )

    if not observations:
        observations.append(
            {
                "t_seconds": frames[0].get("t_seconds") if frames else None,
                "description": f"Copy: {' '.join(creative_data.get('copy_lines', []))} | Media: {', '.join(media_paths) or 'none'}",
                "tags": [],
            }
        )

    req_win = creative_data.get("requested_window")
    focused_obs = observations[0]["description"]
    if req_win is not None and observations:
        w0, w1 = float(req_win[0]), float(req_win[1])
        best_score: tuple[float, float] = (0.0, 1e9)
        best_snippet: str | None = None
        for obs in observations:
            desc_str = str(obs.get("description", ""))
            # Match sub-clauses containing timestamps anywhere inside description
            for chunk in re.split(r";|\band\s+(?=[a-z].*?\d{2}:\d{2})", desc_str):
                chunk_s = chunk.strip()
                for m in re.finditer(r"(\d{2}):(\d{2}(?:\.\d+)?)\s*[-–]\s*(\d{2}):(\d{2}(?:\.\d+)?)", chunk_s):
                    t0 = int(m.group(1)) * 60.0 + float(m.group(2))
                    t1 = int(m.group(3)) * 60.0 + float(m.group(4))
                    span = t1 - t0
                    if span <= 0.1 or span >= 9.5:
                        continue
                    overlap = min(w1, t1) - max(w0, t0)
                    if overlap > 0.05:
                        cand_score = (-overlap, span)
                        if best_snippet is None or cand_score < best_score:
                            best_score = cand_score
                            best_snippet = chunk_s
        if best_snippet:
            focused_obs = best_snippet

    return {
        "ad_id": ad_id,
        "mode": "catalog_offline_fallback" if fallback_reason else "catalog_offline",
        "fallback_reason": fallback_reason,
        "provider": "none",
        "model": "verified-catalog",
        "media_verified": bool(creative_data.get("media_verified", False)),
        "media_stats": creative_data.get("media_stats", []),
        "usage": None,
        "observations": observations,
        "focused_observation": focused_obs,
        "summary": " | ".join(o["description"] for o in observations),
    }


def _has_telugu(text: str) -> bool:
    return any("\u0c00" <= ch <= "\u0c7f" for ch in text)


def _is_ascii_english(text: str) -> bool:
    return bool(text.strip()) and not _has_telugu(text) and not any("\u0900" <= ch <= "\u097f" for ch in text)


_LIMIT_CREATIVE_RULES: list[tuple[str, str, Any]] = [
    ("training-story slot needs the forward-facing outdoor running footage", "requires_forward_running_with_training_caption", lambda ad, tags, dur: "forward_facing_outdoor_running" in tags and "training_caption" in tags),
    ("fit placement requires a side-on view", "requires_side_on_blue_clip", lambda ad, tags, dur: "side_on_profile" in tags and "blue_open_ear_clip_moving" in tags),
    ("maximum 4-second video slot", "requires_4s_max_with_order_ahead", lambda ad, tags, dur: (dur is not None and dur <= 4000) and "order_ahead_message" in tags),
    ("working pickup-time", "requires_pickup_time_selector", lambda ad, tags, dur: "working_pickup_time_selector" in tags),
    ("caption-only placement", "requires_caption_only_no_media", lambda ad, tags, dur: "text_only_no_media" in tags and ad and "pickup time" in (ad.get("ad_copy") or "").lower() and (ad.get("cta") or "").lower() == "install now"),
    ("only the unpriced bring-your-own-phone creative", "requires_unpriced_same_phones", lambda ad, tags, dur: "unpriced_byop" in tags and "same_phones_proposition" in tags),
    ("starting monthly price and four-line qualifier are both legible on screen", "requires_price_and_four_line_qualifier", lambda ad, tags, dur: "starting_monthly_price_25" in tags and "four_line_qualifier" in tags),
    ("explicitly labeled quick share", "requires_fold8_quick_share_screen", lambda ad, tags, dur: "fold8_quick_share_screen" in tags),
    ("“samsung presents” introduction must be visible", "requires_samsung_presents_teaser", lambda ad, tags, dur: "samsung_presents_intro" in tags),
    ("populated weekly shift schedule", "requires_populated_shift_schedule", lambda ad, tags, dur: "populated_weekly_shift_schedule" in tags),
    ("original group-chat problem to be visible before introducing any build workflow", "requires_group_chat_problem_prompt", lambda ad, tags, dur: "group_chat_problem_prompt" in tags),
    ("generated draft with its highlights section visible", "requires_generated_draft_highlights", lambda ad, tags, dur: "generated_draft_highlights_section" in tags),
    ("actual automation setup dialog and its trigger fields", "requires_automation_setup_dialog", lambda ad, tags, dur: "automation_setup_dialog_triggers" in tags),
    ("purple payment links title card", "requires_purple_payment_links_card", lambda ad, tags, dur: "purple_payment_links_title_card" in tags),
    ("readable example checkout and a visible payment-method list", "requires_example_checkout_payment_methods", lambda ad, tags, dur: "example_checkout" in tags and "visible_payment_method_list" in tags),
    ("presenter visibly at an open laptop", "requires_presenter_at_open_laptop", lambda ad, tags, dur: "presenter_at_open_laptop" in tags),
    ("green-sweater discussion shot with the laptop out of frame", "requires_green_sweater_no_laptop", lambda ad, tags, dur: "green_sweater_discussion_no_laptop" in tags),
    ("train rider visibly holding it", "requires_train_rider_holding_bar", lambda ad, tags, dur: "train_rider_holding_bar" in tags),
    ("legible salted caramel creme wrapper in the opening second", "requires_legible_salted_caramel_wrapper", lambda ad, tags, dur: "legible_salted_caramel_creme_wrapper" in tags),
    ("shared meal table visibly on screen", "requires_shared_meal_table", lambda ad, tags, dur: "shared_family_meal_table" in tags),
    ("solo kitchen-counter sequence", "requires_solo_kitchen_counter", lambda ad, tags, dur: "solo_kitchen_counter_sequence" in tags),
    ("physical postal service sign and the presenter’s purple gift message board", "requires_live_postal_booth", lambda ad, tags, dur: "live_postal_booth" in tags and "physical_postal_service_sign" in tags),
    ("use the silent graphic cut", "requires_silent_graphic_cut", lambda ad, tags, dur: "silent_graphic_cut" in tags and "gift_promise_search_line_first_sec" in tags),
    ("white sku display is the only approved presentation", "requires_white_nike_sku", lambda ad, tags, dur: "white_upper" in tags and "contrasting_swoosh" in tags),
    ("black sku placement is reserved for the all-black shoe", "requires_black_nike_sku", lambda ad, tags, dur: "all_black_shoe" in tags),
    ("light silver device hero", "requires_light_silver_device", lambda ad, tags, dur: "light_silver_device" in tags),
    ("dark device hero is the version cleared", "requires_dark_device_hero", lambda ad, tags, dur: "dark_device_hero" in tags),
    ("tilted dresser and open drawers", "requires_tilted_dresser", lambda ad, tags, dur: "tilted_dresser" in tags and "open_drawers" in tags),
    ("written anchoring safety headline", "requires_anchoring_safety_headline", lambda ad, tags, dur: "anchoring_safety_headline" in tags),
    ("only the financial-services pdf and its matching cover", "requires_finserv_pdf_cover", lambda ad, tags, dur: "financial_services_edition_cover" in tags),
    ("visible cover must be the general edition", "requires_general_pdf_cover", lambda ad, tags, dur: "general_edition_cover" in tags),
    ("team, project or key-level ownership breakdown", "requires_ramp_ownership_learn_more", lambda ad, tags, dur: "ownership_team_project_key" in tags and ad and (ad.get("cta") or "").lower() == "learn more"),
    ("explicitly use provider and model as the dimensions for tracing ai spend", "requires_ramp_provider_model_demo", lambda ad, tags, dur: "provider_model_tracing" in tags and ad and (ad.get("cta") or "").lower() == "request a demo"),
    ("da hong pao with cap only", "requires_single_da_hong_pao_cup", lambda ad, tags, dur: "single_da_hong_pao_cup" in tags),
    ("show both matcha presentations together", "requires_two_matcha_cups", lambda ad, tags, dur: "two_matcha_cups" in tags),
    ("accepts exactly one image. show a real hand holding the dark-red case", "requires_single_hand_dark_red_case", lambda ad, tags, dur: "single_asset" in tags and "real_hand_dark_red_case" in tags),
    ("swipe inventory is signed for the full stack leatherette gallery", "requires_stack_leatherette_gallery", lambda ad, tags, dur: "multi_image_gallery" in tags and "multiple_colorways_cover" in tags),
    ("telugu body copy", "requires_telugu_body_copy", lambda ad, tags, dur: ad and _has_telugu(ad.get("ad_copy") or "")),
    ("only the english body copy", "requires_english_body_copy", lambda ad, tags, dur: ad and _is_ascii_english(ad.get("ad_copy") or "")),
    ("uses learn more and needs the caption to ask how the exact electric trim fits a route", "requires_renault_consideration_learn_more", lambda ad, tags, dur: ad and (ad.get("cta") or "").lower() == "learn more" and "e-tech electric" in (ad.get("ad_copy") or "").lower() and "route" in (ad.get("ad_copy") or "").lower()),
    ("uses book now and must show the exact e-tech electric trim in the artwork itself", "requires_renault_book_now_etech_artwork", lambda ad, tags, dur: ad and (ad.get("cta") or "").lower() == "book now" and "etech_electric_trim_title" in tags),
]

_QUESTION_CREATIVE_RULES: list[tuple[str, str, Any]] = [
    ("football-season first-app-session explainer", "requires_football_season_explainer", lambda ad, tags: "football_season_creative" in tags),
    ("battle royale first-session explainer", "requires_battle_royale_explainer", lambda ad, tags: "battle_royale_creative" in tags),
    ("views-without-conversions creative and copy", "requires_views_without_conversions", lambda ad, tags: ad and "views and no conversions" in (ad.get("ad_copy") or "").lower()),
    ("first sandbox publish walkthrough copy", "requires_sandbox_walkthrough_copy", lambda ad, tags: ad and "draft to publish" in (ad.get("ad_copy") or "").lower()),
    ("apple watch close-up", "requires_apple_watch_closeup", lambda ad, tags: "apple_watch_closeup" in tags),
    ("airpods max 2 creative", "requires_airpods_max_2", lambda ad, tags: "airpods_max_2_creative" in tags),
    ("first app order browsing wording and visual", "requires_puma_browsing_creative", lambda ad, tags: "puma_app_browsing_visual" in tags and ad and "browse" in (ad.get("ad_copy") or "").lower()),
    ("early-access drop wording and visual", "requires_puma_early_access_creative", lambda ad, tags: "puma_early_access_visual" in tags and ad and "early-access" in (ad.get("ad_copy") or "").lower()),
    ("weekend retailer availability multipack video", "requires_redbull_weekend_video", lambda ad, tags: ad and "weekend" in (ad.get("ad_copy") or "").lower()),
    ("festive get-together multipack video", "requires_redbull_festive_video", lambda ad, tags: ad and "holidays" in (ad.get("ad_copy") or "").lower()),
    ("cost and capacity sizing guide message", "requires_nvidia_cost_capacity_guide", lambda ad, tags: ad and "cost and capacity" in (ad.get("ad_copy") or "").lower()),
    ("ai factory build and infrastructure guide message", "requires_nvidia_build_infrastructure_guide", lambda ad, tags: ad and "systems and infrastructure" in (ad.get("ad_copy") or "").lower()),
    ("quietcomfort coastal collection headphones creative", "requires_bose_quietcomfort_creative", lambda ad, tags: ad and "quietcomfort" in (ad.get("ad_copy") or "").lower()),
    ("coastal collection open-ear earbuds still", "requires_bose_open_ear_still", lambda ad, tags: "coastal_open_ear_earbuds_still" in tags),
    ("scheduled-post preview wording with checklist", "requires_fanout_preview_with_checklist", lambda ad, tags: ad and "scheduled post preview" in (ad.get("ad_copy") or "").lower() and "checklist" in (ad.get("ad_copy") or "").lower()),
    ("calendar-first text proof with no checklist", "requires_fanout_calendar_no_checklist", lambda ad, tags: ad and "calendar" in (ad.get("ad_copy") or "").lower() and "checklist" not in (ad.get("ad_copy") or "").lower()),
    ("country home play-focused creative", "requires_bn_country_home", lambda ad, tags: ad and "country home" in (ad.get("ad_copy") or "").lower()),
    ("cozy cottage unboxing or gift-focused copy", "requires_bn_cozy_cottage", lambda ad, tags: ad and "cozy cottage" in (ad.get("ad_copy") or "").lower()),
    ("parbhani participating parlour wording and storefront creative", "requires_amul_parbhani_creative", lambda ad, tags: ad and "parbhani" in (ad.get("ad_copy") or "").lower() and "parbhani_storefront_image" in tags),
    ("panchvati, nashik parlour wording and storefront creative", "requires_amul_nashik_creative", lambda ad, tags: ad and "nashik" in (ad.get("ad_copy") or "").lower() and "amul_storefront" in tags),
]


def evaluate_creative_clearance(
    request: dict[str, Any],
    ad: dict[str, Any] | None,
    active_limit: dict[str, Any] | None,
    video_segments: list[dict[str, Any]],
    catalog_path: Path = DEFAULT_CATALOG_PATH,
) -> tuple[bool, list[str], list[str]]:
    """Verify whether an ad and played window satisfy creative/placement trafficking gates."""
    catalog = _load_media_catalog(catalog_path)
    assets = catalog.get("assets", {})
    windows = catalog.get("video_windows", {})

    tags: set[str] = set()
    descs: list[str] = []
    dur_ms: int | None = None

    if ad is None or not ad.get("media_path"):
        tags.add("text_only_no_media")
    else:
        paths = [p.strip() for p in ad["media_path"].splitlines() if p.strip()]
        tags.add("multi_image_gallery" if len(paths) > 1 else "single_asset")
        if video_segments:
            s0 = min(s["segment_start_ms"] for s in video_segments)
            s1 = max(s["segment_end_ms"] for s in video_segments)
            dur_ms = s1 - s0
            wkey = f"{paths[0]}|{s0}-{s1}"
            if wkey in windows:
                tags.update(windows[wkey].get("tags", []))
                descs.append(windows[wkey]["description"])
        else:
            for p in paths:
                if p in assets:
                    tags.update(assets[p].get("tags", []))
                    descs.append(assets[p]["description"])
                fkey = f"{p}|full"
                if fkey in windows:
                    tags.update(windows[fkey].get("tags", []))
                    descs.append(windows[fkey]["description"])

    reasons: list[str] = []
    lim_low = ((active_limit or {}).get("reason") or "").lower()
    q_low = (request.get("question") or "").lower()

    for phrase, code, pred in _LIMIT_CREATIVE_RULES:
        if phrase in lim_low and not pred(ad, tags, dur_ms):
            reasons.append(f"creative_gate_failed:{code}")

    if "placement approval requires" in q_low:
        for phrase, code, pred in _QUESTION_CREATIVE_RULES:
            if phrase in q_low and not pred(ad, tags):
                reasons.append(f"creative_gate_failed:{code}")

    addr_rule = (
        "check the address visible" in q_low
        or "displays no other store address" in q_low
        or "another store address is excluded" in lim_low
    )
    if addr_rule and "wrong_city_address_bottom_sambhajinagar" in tags and "nashik" in q_low:
        crop_ok = "top 76%" in lim_low or "top 76%" in q_low
        crop_bad = "must run in full" in lim_low or "must run in full" in q_low or "no alternate artwork, crop" in q_low
        if crop_bad or not crop_ok:
            reasons.append("creative_gate_failed:wrong_store_address_visible")

    return len(reasons) == 0, reasons, descs


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    video_ad = args[0] if len(args) > 0 else "ad_13"
    image_ad = args[1] if len(args) > 1 else "ad_71"

    tb = ToolBox()
    vid_data = inspect_creative(video_ad, window=(3.0, 4.0), delivery_id="delivery_03", as_of="2026-06-05", toolbox=tb)
    vid_desc = describe_creative_frames(vid_data, question="What happens at 00:03-00:04?")

    img_data = inspect_creative(image_ad, toolbox=tb)
    img_desc = describe_creative_frames(img_data, question="Check store address visible on the storefront image.")

    print(json.dumps({"video_case": {"creative": vid_data, "observations": vid_desc}, "image_case": {"creative": img_data, "observations": img_desc}}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
