"""Pipeline job orchestration services (prepare_video, render_clips, reburn_subtitles, job status/logs/cancel)."""

import contextlib
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from viralcutter_mcp.protocol import _redact_structure
from viralcutter_mcp.security import (
    ValidationError,
    resolve_image_path,
    resolve_input_video_path,
    resolve_project_dir,
)


def hex_to_ass_color(color: str) -> str:
    """Convert #RGB or #RRGGBB hex color to ASS &H00BBGGRR& format."""
    if not color or not isinstance(color, str):
        return "&H00FFFFFF&"
    c = color.strip()
    if c.upper().startswith("&H"):
        return c if c.endswith("&") else f"{c}&"
    m3 = re.fullmatch(r"#?([0-9a-fA-F]{3})", c)
    if m3:
        r, g, b = m3.group(1).upper()
        return f"&H00{b}{b}{g}{g}{r}{r}&"
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", c)
    if not m:
        return c
    hex6 = m.group(1).upper()
    rr, gg, bb = hex6[0:2], hex6[2:4], hex6[4:6]
    return f"&H00{bb}{gg}{rr}&"


def build_subtitle_config(
    subtitle_preset: Optional[str] = None,
    subtitle_config: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Resolve preset + custom overrides into main_improved.py subtitle_config dict."""
    if not subtitle_preset and not subtitle_config:
        return None

    merged: Dict[str, Any] = {}
    if subtitle_preset:
        from webui.backend.core.subtitle_presets import SUBTITLE_PRESETS

        preset_key = None
        if subtitle_preset in SUBTITLE_PRESETS:
            preset_key = subtitle_preset
        else:
            lowered = subtitle_preset.strip().lower()
            for k in SUBTITLE_PRESETS:
                if k.lower() == lowered:
                    preset_key = k
                    break
        if not preset_key:
            raise ValidationError(
                f"Unknown subtitle_preset '{subtitle_preset}'. Available: {list(SUBTITLE_PRESETS.keys())}"
            )
        p = SUBTITLE_PRESETS[preset_key]
        merged = {
            "font": p.get("font_name", "Montserrat-ExtraBold"),
            "base_size": int(p.get("font_size", 30)),
            "base_color": hex_to_ass_color(p.get("base_color", "#FFFFFF")),
            "highlight_color": hex_to_ass_color(p.get("highlight_color", "#00FF00")),
            "outline_color": hex_to_ass_color(p.get("outline_color", "#000000")),
            "shadow_color": hex_to_ass_color(p.get("shadow_color", "#000000")),
            "outline_thickness": float(p.get("outline_thickness", 1.5)),
            "shadow_size": int(p.get("shadow_size", 2)),
            "bold": 1 if p.get("bold") else 0,
            "italic": 1 if p.get("italic") else 0,
            "underline": 1 if p.get("underline") else 0,
            "strikeout": 1 if p.get("strikeout") else 0,
            "uppercase": bool(p.get("uppercase", False)),
            "highlight_size": int(p.get("highlight_size", 35)),
            "words_per_block": int(p.get("words_per_block", 3)),
            "gap_limit": float(p.get("gap_limit", 0.5)),
            "mode": str(p.get("mode", "highlight")),
            "border_style": int(p.get("border_style", 1)),
            "vertical_position": int(p.get("vertical_position", 210)),
            "alignment": int(p.get("alignment", 2)),
            "remove_punctuation": bool(p.get("remove_punctuation", True)),
        }

    if isinstance(subtitle_config, dict):
        for k, v in subtitle_config.items():
            if k == "font_name":
                if "font" not in subtitle_config:
                    merged["font"] = v
            elif k == "font_size":
                if "base_size" not in subtitle_config:
                    merged["base_size"] = int(v)
            elif k in {"base_color", "highlight_color", "outline_color", "shadow_color"} and isinstance(v, str):
                merged[k] = hex_to_ass_color(v)
            elif k in {"bold", "italic", "underline", "strikeout"}:
                if isinstance(v, str):
                    merged[k] = 1 if v.strip().lower() in {"1", "true", "yes", "on"} else 0
                else:
                    merged[k] = 1 if v else 0
            elif k in {"uppercase", "remove_punctuation"}:
                if isinstance(v, str):
                    merged[k] = v.strip().lower() in {"1", "true", "yes", "on"}
                else:
                    merged[k] = bool(v)
            elif k in {
                "base_size",
                "shadow_size",
                "highlight_size",
                "words_per_block",
                "border_style",
                "vertical_position",
                "alignment",
            }:
                merged[k] = int(v)
            elif k in {"outline_thickness", "gap_limit"}:
                merged[k] = float(v)
            else:
                merged[k] = v

    return merged


def _get_job_manager_and_request():
    from webui.backend.core.job_manager import job_manager
    from webui.backend.schemas.jobs import JobRunRequest

    return job_manager, JobRunRequest


HTTP_MAX_WAIT_SECONDS = 60.0


def _wait_for_job(job: Any, timeout: float, transport_mode: str = "stdio") -> Dict[str, Any]:
    req_timeout = max(1.0, float(timeout))
    capped = False
    if transport_mode == "http" and req_timeout > HTTP_MAX_WAIT_SECONDS:
        eff_timeout = HTTP_MAX_WAIT_SECONDS
        capped = True
    else:
        eff_timeout = req_timeout

    job_lock = getattr(job, "lock", None) or contextlib.nullcontext()
    deadline = time.monotonic() + eff_timeout
    while time.monotonic() < deadline:
        with job_lock:
            status_now = job.status
        if status_now in {"completed", "failed", "cancelled"}:
            break
        time.sleep(0.25)

    with job_lock:
        resp = _redact_structure(job.to_status_response().model_dump())
        timed_out = job.status not in {"completed", "failed", "cancelled"}
    resp["timed_out"] = timed_out
    if capped and timed_out:
        resp["warning"] = (
            f"HTTP wait timeout capped at {int(HTTP_MAX_WAIT_SECONDS)}s to avoid reverse-proxy "
            "timeouts; poll get_job_status/get_job_logs to monitor completion."
        )
    return resp


def _verify_existing_segments(proj_dir: Path) -> int:
    for fname in ("viral_segments.txt", "viral_segments.json"):
        cand = proj_dir / fname
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                segs = data.get("segments", []) if isinstance(data, dict) else []
                if isinstance(segs, list) and len(segs) > 0:
                    return len(segs)
            except Exception:
                continue
    raise FileNotFoundError(
        f"No valid viral_segments.txt or viral_segments.json found in '{proj_dir.name}'. "
        "Call save_viral_segments first."
    )


def prepare_video(
    url: Optional[str] = None,
    video_path: Optional[str] = None,
    gdrive_url: Optional[str] = None,
    gdrive_file_id: Optional[str] = None,
    gdrive_file_name: Optional[str] = None,
    project_name: Optional[str] = None,
    model: str = "medium",
    language: str = "auto",
    whisper_preset: str = "custom",
    whisper_prompt: Optional[str] = None,
    video_quality: str = "best",
    skip_youtube_subs: bool = False,
    wait: bool = False,
    timeout: float = 1800.0,
    transport_mode: str = "stdio",
) -> Dict[str, Any]:
    """Download/import a video and run WhisperX transcription only (no external LLM API key)."""
    if not any([url, video_path, gdrive_url, gdrive_file_id, project_name]):
        raise ValidationError(
            "Provide one of: url, video_path, gdrive_url, gdrive_file_id, or project_name"
        )
    if project_name and any([url, gdrive_url, gdrive_file_id]):
        raise ValidationError(
            "project_name cannot be combined with url, gdrive_url, or gdrive_file_id; "
            "use project_name only for existing projects or naming a local video_path import"
        )

    resolved_video: Optional[str] = None
    resolved_proj_path: Optional[str] = None
    safe_proj_name: Optional[str] = None

    if video_path:
        v_path = resolve_input_video_path(video_path, transport_mode=transport_mode)
        resolved_video = str(v_path)
        input_source = "upload"
        if project_name:
            proj_dir = resolve_project_dir(project_name, must_exist=False)
            safe_proj_name = proj_dir.name
    elif project_name:
        proj_dir = resolve_project_dir(project_name, must_exist=True)
        resolved_proj_path = str(proj_dir)
        safe_proj_name = proj_dir.name
        input_source = "existing"
    elif gdrive_file_id or gdrive_url:
        input_source = "gdrive"
    else:
        input_source = "youtube"

    job_manager, JobRunRequest = _get_job_manager_and_request()
    req = JobRunRequest(
        input_source=input_source,
        url=url,
        gdrive_url=gdrive_url,
        gdrive_file_id=gdrive_file_id,
        gdrive_file_name=gdrive_file_name,
        project_name=safe_proj_name,
        project_path=resolved_proj_path,
        video_path=resolved_video,
        video_quality=video_quality,
        skip_youtube_subs=skip_youtube_subs,
        model=model,
        language=language,
        whisper_preset=whisper_preset,
        whisper_prompt=whisper_prompt,
        ai_backend="manual",
        transcribe_only=True,
        skip_prompts=True,
    )
    job = job_manager.start_job(req)
    if wait:
        return _wait_for_job(job, timeout=timeout, transport_mode=transport_mode)
    return _redact_structure(job.to_status_response().model_dump())


def render_clips(
    project_name: str,
    pipeline_mode: str = "podcast",
    workflow: str = "1",
    orientation: str = "9:16",
    smart_clipping: bool = False,
    smart_clipping_mode: str = "splice",
    smart_remove_dead_air: bool = False,
    smart_silence_threshold: float = 0.6,
    face_model: str = "insightface",
    face_mode: str = "auto",
    no_face_mode: str = "padding",
    face_dead_zone: Optional[Union[str, int, float]] = None,
    focus_active_speaker: Optional[bool] = None,
    camera_transition: Optional[str] = None,
    min_cut_hold_seconds: Optional[float] = None,
    active_speaker_mar: Optional[float] = None,
    active_speaker_score_diff: Optional[float] = None,
    gaming_layout: str = "split_30_70",
    gaming_facecam_crop: Optional[str] = None,
    gaming_gameplay_crop: Optional[str] = None,
    gaming_killfeed_crop: Optional[str] = None,
    manual_crop: Optional[str] = None,
    subtitle_preset: Optional[str] = None,
    subtitle_config: Optional[Dict[str, Any]] = None,
    enable_hook_header: bool = True,
    hook_header_style: str = "yellow_box",
    watermark_mode: str = "disabled",
    watermark_image: Optional[str] = None,
    watermark_text: Optional[str] = None,
    enable_html_broll: bool = False,
    enable_broll_sfx: bool = True,
    broll_sfx_volume: float = 0.35,
    translate_target: Optional[str] = None,
    wait: bool = False,
    timeout: float = 3600.0,
    transport_mode: str = "stdio",
) -> Dict[str, Any]:
    """Render viral clips from pre-saved viral_segments without calling any external LLM.

    Note: ``smart_clipping_mode``, ``smart_remove_dead_air``, and ``smart_silence_threshold``
    are accepted for schema/CLI parity, but are no-ops when rendering pre-saved segments
    (``--use-existing-segments``), because splice ranges are already defined by ``save_viral_segments``.
    """
    proj_dir = resolve_project_dir(project_name, must_exist=True)
    seg_count = _verify_existing_segments(proj_dir)

    validated_wm_image: Optional[str] = None
    if watermark_mode == "image":
        if not watermark_image:
            raise ValidationError("watermark_image is required when watermark_mode='image'")
        validated_wm_image = str(resolve_image_path(watermark_image, transport_mode=transport_mode))

    merged_sub_config = build_subtitle_config(
        subtitle_preset=subtitle_preset, subtitle_config=subtitle_config
    )

    job_manager, JobRunRequest = _get_job_manager_and_request()
    req_kwargs: Dict[str, Any] = {
        "input_source": "existing",
        "project_name": proj_dir.name,
        "project_path": str(proj_dir),
        "segments": seg_count,
        "workflow": workflow,
        "pipeline_mode": pipeline_mode,
        "orientation": orientation,
        "smart_clipping": smart_clipping,
        "smart_clipping_mode": smart_clipping_mode,
        "smart_remove_dead_air": smart_remove_dead_air,
        "smart_silence_threshold": smart_silence_threshold,
        "face_model": face_model,
        "face_mode": face_mode,
        "no_face_mode": no_face_mode,
        "gaming_layout": gaming_layout,
        "gaming_facecam_crop": gaming_facecam_crop,
        "gaming_gameplay_crop": gaming_gameplay_crop,
        "gaming_killfeed_crop": gaming_killfeed_crop,
        "manual_crop": manual_crop,
        "use_custom_subs": bool(merged_sub_config),
        "subtitle_config": merged_sub_config,
        "enable_hook_header": enable_hook_header,
        "hook_header_style": hook_header_style,
        "watermark_mode": watermark_mode,
        "watermark_image": validated_wm_image,
        "watermark_text": watermark_text or "",
        "enable_html_broll": enable_html_broll,
        "enable_broll_sfx": enable_broll_sfx,
        "broll_sfx_volume": broll_sfx_volume,
        "translate_target": translate_target,
        "use_existing_segments": True,
        "ai_backend": "manual",
        "skip_prompts": True,
    }
    if face_dead_zone is not None:
        req_kwargs["face_dead_zone"] = str(face_dead_zone)
    if focus_active_speaker is not None:
        req_kwargs["focus_active_speaker"] = bool(focus_active_speaker)
    if camera_transition is not None:
        req_kwargs["camera_transition"] = str(camera_transition)
    if min_cut_hold_seconds is not None:
        req_kwargs["min_cut_hold_seconds"] = float(min_cut_hold_seconds)
    if active_speaker_mar is not None:
        req_kwargs["active_speaker_mar"] = float(active_speaker_mar)
    if active_speaker_score_diff is not None:
        req_kwargs["active_speaker_score_diff"] = float(active_speaker_score_diff)

    req = JobRunRequest(**req_kwargs)
    job = job_manager.start_job(req)
    if wait:
        res = _wait_for_job(job, timeout=timeout, transport_mode=transport_mode)
        res["segment_count"] = seg_count
        return res
    out = _redact_structure(job.to_status_response().model_dump())
    out["segment_count"] = seg_count
    return out


def reburn_subtitles(
    project_name: str,
    subtitle_preset: Optional[str] = None,
    subtitle_config: Optional[Dict[str, Any]] = None,
    enable_hook_header: bool = True,
    hook_header_style: str = "yellow_box",
    watermark_mode: str = "disabled",
    watermark_image: Optional[str] = None,
    watermark_text: Optional[str] = None,
    enable_html_broll: bool = False,
    enable_broll_sfx: bool = True,
    broll_sfx_volume: float = 0.35,
    translate_target: Optional[str] = None,
    wait: bool = False,
    timeout: float = 1800.0,
    transport_mode: str = "stdio",
) -> Dict[str, Any]:
    """Re-burn subtitles/watermark/B-roll on an existing rendered project (Workflow 3)."""
    proj_dir = resolve_project_dir(project_name, must_exist=True)
    subs_dir = proj_dir / "subs"
    if not subs_dir.is_dir() or not any(
        p.is_file() and p.suffix.lower() == ".json" for p in subs_dir.iterdir()
    ):
        raise FileNotFoundError(
            f"No subtitle .json files found in '{proj_dir.name}/subs'. Render clips first before reburning."
        )

    validated_wm_image: Optional[str] = None
    if watermark_mode == "image":
        if not watermark_image:
            raise ValidationError("watermark_image is required when watermark_mode='image'")
        validated_wm_image = str(resolve_image_path(watermark_image, transport_mode=transport_mode))

    merged_sub_config = build_subtitle_config(
        subtitle_preset=subtitle_preset, subtitle_config=subtitle_config
    )

    job_manager, JobRunRequest = _get_job_manager_and_request()
    req = JobRunRequest(
        input_source="existing",
        project_name=proj_dir.name,
        project_path=str(proj_dir),
        workflow="3",
        burn_only=True,
        use_custom_subs=bool(merged_sub_config),
        subtitle_config=merged_sub_config,
        enable_hook_header=enable_hook_header,
        hook_header_style=hook_header_style,
        watermark_mode=watermark_mode,
        watermark_image=validated_wm_image,
        watermark_text=watermark_text or "",
        enable_html_broll=enable_html_broll,
        enable_broll_sfx=enable_broll_sfx,
        broll_sfx_volume=broll_sfx_volume,
        translate_target=translate_target,
        use_existing_segments=True,
        ai_backend="manual",
        skip_prompts=True,
    )
    job = job_manager.start_job(req)
    if wait:
        return _wait_for_job(job, timeout=timeout, transport_mode=transport_mode)
    return _redact_structure(job.to_status_response().model_dump())


def get_job_status(job_id: Optional[str] = None) -> Dict[str, Any]:
    """Return status for a specific job_id, active job, or latest job."""
    from webui.backend.core.job_manager import job_manager

    jm_lock = getattr(job_manager, "lock", None) or contextlib.nullcontext()
    if job_id:
        job = job_manager.get_job(job_id)
        if job is None:
            raise FileNotFoundError(f"Job '{job_id}' not found")
        job_lock = getattr(job, "lock", None) or contextlib.nullcontext()
        with job_lock:
            resp = _redact_structure(job.to_status_response().model_dump())
        return resp

    with jm_lock:
        job = job_manager.get_active_job()
        if job is None and job_manager.jobs:
            last_key = list(job_manager.jobs.keys())[-1]
            job = job_manager.jobs[last_key]
        active_flag = job_manager.is_running()
    if job is None:
        return {"active": False, "job": None}

    job_lock = getattr(job, "lock", None) or contextlib.nullcontext()
    with job_lock:
        resp = _redact_structure(job.to_status_response().model_dump())
    return {"active": active_flag, "job": resp}


def get_job_logs(
    job_id: Optional[str] = None, cursor: int = 0, limit: int = 200
) -> Dict[str, Any]:
    """Return cursor-paginated, secret-redacted logs for a job."""
    from webui.backend.core.job_manager import job_manager

    jm_lock = getattr(job_manager, "lock", None) or contextlib.nullcontext()
    with jm_lock:
        job = job_manager.get_job(job_id) if job_id else job_manager.get_active_job()
        if job is None and not job_id and job_manager.jobs:
            last_key = list(job_manager.jobs.keys())[-1]
            job = job_manager.jobs[last_key]
    if job is None:
        raise FileNotFoundError(f"Job '{job_id}' not found" if job_id else "No jobs found")

    cursor_val = max(0, int(cursor))
    limit_val = max(1, min(1000, int(limit)))

    collected: List[Dict[str, Any]] = []
    job_lock = getattr(job, "lock", None) or contextlib.nullcontext()
    with job_lock:
        for ev in job.events:
            ev_id = int(ev.get("id", 0))
            if ev_id >= cursor_val:
                ev_copy = {
                    "id": ev_id,
                    "event": _redact_structure(ev.get("event")),
                    "data": _redact_structure(dict(ev.get("data", {}))),
                }
                collected.append(ev_copy)
                if len(collected) >= limit_val:
                    break
        status_str = job.status

    next_cursor = (collected[-1]["id"] + 1) if collected else cursor_val
    return {
        "job_id": job.job_id,
        "status": status_str,
        "cursor": cursor_val,
        "next_cursor": next_cursor,
        "count": len(collected),
        "events": collected,
    }


def cancel_job(job_id: Optional[str] = None) -> Dict[str, Any]:
    """Cancel a running job by job_id (or the currently active job)."""
    from webui.backend.core.job_manager import job_manager

    target_id = job_id
    if not target_id:
        active = job_manager.get_active_job()
        if active is None:
            return {"cancelled": False, "message": "No active job to cancel"}
        target_id = active.job_id

    ok = job_manager.cancel_job_sync(target_id)
    return {"cancelled": bool(ok), "job_id": target_id}
