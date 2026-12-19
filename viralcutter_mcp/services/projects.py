"""Project, clip, system diagnostics, and Google Drive listing services (stdlib-safe)."""

import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from viralcutter_mcp import PROTOCOL_VERSION, __version__
from viralcutter_mcp.protocol import _redact_structure
from viralcutter_mcp.security import (
    ALLOWED_SUBTITLE_EXTENSIONS,
    ALLOWED_VIDEO_EXTENSIONS,
    BASE_DIR,
    ValidationError,
    get_previews_dir,
    get_uploads_dir,
    get_virals_dir,
    is_protected_project_dir,
    resolve_project_dir,
    sanitize_project_name,
)


def _normalize_rubric_fallback(score: int) -> Dict[str, Any]:
    base_dim = max(1.0, min(10.0, round(float(score) / 10.0, 1)))
    if score >= 90:
        verdict = "Elite Hook & Peak Retention: high viral breakout probability."
    elif score >= 80:
        verdict = "Solid Narrative: consistent retention across the core idea."
    elif score >= 70:
        verdict = "Decent Content: good topic, moderate conversion velocity."
    else:
        verdict = "Niche Appeal: lower virality threshold, recommended for loyal audience."
    return {
        "composite_score": int(score),
        "hook_strength": base_dim,
        "retention_flow": base_dim,
        "emotional_resonance": base_dim,
        "shareability": base_dim,
        "audio_dynamics": base_dim,
        "verdict": verdict,
    }


def _normalize_rubric(raw_rubric: Any, score: int) -> Dict[str, Any]:
    if isinstance(raw_rubric, dict) and "hook_strength" in raw_rubric:
        return raw_rubric
    try:
        from scripts import virality_rubric

        return virality_rubric.normalize_rubric_dict(raw_rubric, int(score))
    except Exception:
        return _normalize_rubric_fallback(int(score))


def _load_segments_for_dir(proj_dir: Path) -> List[Dict[str, Any]]:
    for s_dir in (proj_dir, proj_dir / "smart_clips", proj_dir / "cuts", proj_dir / "final"):
        for fname in ("viral_segments.txt", "viral_segments.json"):
            cand = s_dir / fname
            if cand.is_file():
                try:
                    data = json.loads(cand.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and isinstance(data.get("segments"), list):
                        return data["segments"]
                    if isinstance(data, list):
                        return data
                except Exception:
                    continue
    return []


def _probe_duration(file_path: Path) -> Optional[float]:
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin:
        return None
    try:
        res = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(file_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=3,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return round(float(res.stdout.strip()), 2)
    except Exception:
        pass
    return None


def _format_size(size: Optional[int]) -> str:
    if not size:
        return "unknown size"
    val = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024:
            return f"{int(val)} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


def get_system_info(transport_mode: str = "stdio") -> Dict[str, Any]:
    """Return runtime diagnostics, paths, ffmpeg/GPU/package availability, and active job."""
    virals_dir = get_virals_dir()
    uploads_dir = get_uploads_dir()
    previews_dir = get_previews_dir()

    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    ffmpeg_ver = None
    if ffmpeg_bin:
        try:
            res = subprocess.run(
                [ffmpeg_bin, "-version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=3,
                check=False,
            )
            if res.stdout:
                ffmpeg_ver = res.stdout.splitlines()[0].strip()
        except Exception:
            ffmpeg_ver = "installed"

    gpu_info: Dict[str, Any] = {
        "available": False,
        "count": 0,
        "device_name": None,
        "cuda_version": None,
        "nvidia_smi": bool(shutil.which("nvidia-smi")),
    }
    try:
        if importlib.util.find_spec("torch") is not None:
            import torch

            gpu_info["available"] = bool(torch.cuda.is_available())
            gpu_info["cuda_version"] = getattr(torch.version, "cuda", None)
            if gpu_info["available"]:
                gpu_info["count"] = int(torch.cuda.device_count())
                gpu_info["device_name"] = torch.cuda.get_device_name(0)
    except Exception:
        pass

    disk_target = virals_dir if virals_dir.exists() else BASE_DIR
    try:
        usage = shutil.disk_usage(disk_target)
        disk_info: Dict[str, Any] = {
            "total_gb": round(usage.total / (1024**3), 2),
            "used_gb": round(usage.used / (1024**3), 2),
            "free_gb": round(usage.free / (1024**3), 2),
            "percent_used": round((usage.used / usage.total) * 100, 1) if usage.total else 0.0,
        }
    except Exception as exc:
        disk_info = {"error": str(exc)}

    tools_avail = {}
    for mod in (
        "fastapi",
        "pydantic",
        "numpy",
        "cv2",
        "torch",
        "whisperx",
        "faster_whisper",
        "ctranslate2",
        "insightface",
        "mediapipe",
        "yt_dlp",
        "PIL",
    ):
        try:
            tools_avail[mod] = importlib.util.find_spec(mod) is not None
        except Exception:
            tools_avail[mod] = False
    tools_avail["ffmpeg"] = bool(ffmpeg_bin)
    tools_avail["ffprobe"] = bool(ffprobe_bin)

    active_job = None
    try:
        from webui.backend.core.job_manager import job_manager

        aj = job_manager.get_active_job()
        if aj is not None:
            active_job = _redact_structure(aj.to_status_response().model_dump())
    except Exception:
        active_job = None

    return {
        "status": "ok",
        "server_version": __version__,
        "protocol_version": PROTOCOL_VERSION,
        "transport_mode": transport_mode,
        "paths": {
            "repo_root": str(BASE_DIR.resolve()),
            "virals_dir": str(virals_dir.resolve()),
            "uploads_dir": str(uploads_dir.resolve()),
            "previews_dir": str(previews_dir.resolve()),
        },
        "python": {
            "version": sys.version.replace("\n", " "),
            "executable": sys.executable,
            "platform": platform.platform(),
        },
        "ffmpeg": {
            "installed": bool(ffmpeg_bin),
            "path": ffmpeg_bin,
            "version": ffmpeg_ver,
            "ffprobe_installed": bool(ffprobe_bin),
            "ffprobe_path": ffprobe_bin,
        },
        "gpu": gpu_info,
        "disk": disk_info,
        "tools": tools_avail,
        "active_job": active_job,
    }


def list_projects() -> Dict[str, Any]:
    """List ViralCutter projects under VIRALS_DIR, newest first."""
    virals_dir = get_virals_dir()
    uploads_dir = get_uploads_dir()
    if not virals_dir.is_dir():
        return {"projects": [], "count": 0, "virals_dir": str(virals_dir)}

    virals_resolved = virals_dir.resolve()
    uploads_resolved = uploads_dir.resolve()
    items: List[Dict[str, Any]] = []
    for entry in virals_dir.iterdir():
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        try:
            entry_resolved = entry.resolve()
            if entry_resolved.parent != virals_resolved:
                continue
            if entry_resolved == uploads_resolved or is_protected_project_dir(entry_resolved, entry.name):
                continue
        except OSError:
            continue

        try:
            st = entry.stat()
        except OSError:
            continue

        segs = _load_segments_for_dir(entry)
        has_transcript = any(
            (entry / fname).is_file() for fname in ("input.json", "input.tsv", "input.srt")
        )
        video_count = 0
        for _, _, files in os.walk(entry):
            for fname in files:
                if Path(fname).suffix.lower() in ALLOWED_VIDEO_EXTENSIONS:
                    video_count += 1

        burned_dir = entry / "burned_sub"
        burned_count = 0
        if burned_dir.is_dir():
            burned_count = sum(
                1
                for p in burned_dir.iterdir()
                if p.is_file()
                and p.suffix.lower() in ALLOWED_VIDEO_EXTENSIONS
                and "input" not in p.name.lower()
            )

        items.append(
            {
                "name": entry.name,
                "path": str(entry.resolve()),
                "created_at": st.st_ctime,
                "modified_at": st.st_mtime,
                "has_transcript": has_transcript,
                "has_segments": len(segs) > 0,
                "segment_count": len(segs),
                "video_count": video_count,
                "burned_clip_count": burned_count,
            }
        )

    items.sort(key=lambda x: x["modified_at"], reverse=True)
    return {"projects": items, "count": len(items), "virals_dir": str(virals_dir.resolve())}


def get_project(project_name: str) -> Dict[str, Any]:
    """Retrieve detailed project metadata, transcript status, segments, and files."""
    proj_dir = resolve_project_dir(project_name, must_exist=True)
    st = proj_dir.stat()
    segments = _load_segments_for_dir(proj_dir)

    transcript_files = [
        fname for fname in ("input.json", "input.tsv", "input.srt") if (proj_dir / fname).is_file()
    ]
    video_files: List[str] = []
    for root, _, filenames in os.walk(proj_dir):
        for fname in sorted(filenames):
            if Path(fname).suffix.lower() in ALLOWED_VIDEO_EXTENSIONS:
                rel = (Path(root) / fname).relative_to(proj_dir)
                video_files.append(str(rel))

    subs_dir = proj_dir / "subs"
    subtitle_files: List[str] = []
    if subs_dir.is_dir():
        subtitle_files = sorted(
            p.name
            for p in subs_dir.iterdir()
            if p.is_file() and p.suffix.lower() in ALLOWED_SUBTITLE_EXTENSIONS
        )

    burned_dir = proj_dir / "burned_sub"
    burned_clips: List[str] = []
    if burned_dir.is_dir():
        burned_clips = sorted(
            p.name
            for p in burned_dir.iterdir()
            if p.is_file()
            and p.suffix.lower() in ALLOWED_VIDEO_EXTENSIONS
            and "input" not in p.name.lower()
        )

    def _sanitize_cfg(obj: Any) -> Any:
        if isinstance(obj, dict):
            cleaned: Dict[str, Any] = {}
            for k, v in obj.items():
                kl = str(k).lower()
                if kl in {"api_key", "secret", "password"} or kl.endswith("_api_key"):
                    continue
                cleaned[k] = _sanitize_cfg(v)
            return cleaned
        if isinstance(obj, list):
            return [_sanitize_cfg(item) for item in obj]
        return _redact_structure(obj)

    process_config = None
    cfg_path = proj_dir / "process_config.json"
    if cfg_path.is_file():
        try:
            raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw_cfg, dict):
                process_config = _sanitize_cfg(raw_cfg)
        except Exception:
            pass

    return {
        "name": proj_dir.name,
        "path": str(proj_dir.resolve()),
        "created_at": st.st_ctime,
        "modified_at": st.st_mtime,
        "has_input_video": (proj_dir / "input.mp4").is_file() or (proj_dir / "input_video.mp4").is_file(),
        "has_transcript": len(transcript_files) > 0,
        "transcript_files": transcript_files,
        "segment_count": len(segments),
        "segments": segments,
        "files": video_files,
        "subtitle_files": subtitle_files,
        "burned_clips": burned_clips,
        "process_config": process_config,
    }


def rename_project(project_name: str, new_name: str) -> Dict[str, Any]:
    """Safely rename an existing project folder."""
    old_dir = resolve_project_dir(project_name, must_exist=True)
    safe_new = sanitize_project_name(new_name)
    new_dir = (get_virals_dir().resolve() / safe_new).resolve()

    if is_protected_project_dir(new_dir, safe_new):
        raise ValidationError(f"Cannot rename project to protected directory '{safe_new}'")
    if new_dir.exists():
        raise FileExistsError(f"Project '{safe_new}' already exists")

    old_dir.rename(new_dir)
    return {
        "status": "renamed",
        "old_name": old_dir.name,
        "new_name": safe_new,
        "path": str(new_dir.resolve()),
    }


def delete_project(project_name: str, confirm: bool = False) -> Dict[str, Any]:
    """Delete a project folder permanently (requires confirm=True)."""
    if confirm is not True:
        raise ValidationError("Project deletion requires confirm=True")
    target_dir = resolve_project_dir(project_name, must_exist=True)
    shutil.rmtree(target_dir)
    return {"status": "deleted", "project_name": target_dir.name}


def export_project(project_name: str) -> Dict[str, Any]:
    """Build a downloadable ZIP export for the project."""
    proj_dir = resolve_project_dir(project_name, must_exist=True)
    from webui.project_export import build_project_zip

    zip_path = Path(build_project_zip(str(proj_dir)))
    return {
        "status": "exported",
        "project_name": proj_dir.name,
        "zip_path": str(zip_path.resolve()),
        "filename": zip_path.name,
        "size_bytes": zip_path.stat().st_size,
    }


def list_clips(project_name: str) -> Dict[str, Any]:
    """List finalized burned clips for a project with scores, hook titles, and rubric."""
    proj_dir = resolve_project_dir(project_name, must_exist=True)
    burned_dir = proj_dir / "burned_sub"
    burned_files: List[Path] = []
    if burned_dir.is_dir():
        burned_files = sorted(
            [
                p
                for p in burned_dir.iterdir()
                if p.is_file()
                and p.suffix.lower() in ALLOWED_VIDEO_EXTENSIONS
                and "input" not in p.name.lower()
            ],
            key=lambda p: p.name,
        )

    segments_list = _load_segments_for_dir(proj_dir)
    clips: List[Dict[str, Any]] = []

    for i, clip_file in enumerate(burned_files):
        fname = clip_file.name
        stem = clip_file.stem
        clean_stem = re.sub(r"(_subtitled|_processed|_original_scale)+$", "", stem, flags=re.IGNORECASE)

        name_match = re.match(r"^(\d+)_(\d+)_(.+)$", clean_stem)
        name_score = float(name_match.group(2)) if name_match else None
        name_title = name_match.group(3).replace("_", " ").strip() if name_match else None

        hook_from_tl = None
        for tl_dir in (proj_dir / "final", proj_dir / "burned_sub", proj_dir):
            for tl_name in (f"{clean_stem}_timeline.json", f"{stem}_timeline.json"):
                tl_p = tl_dir / tl_name
                if tl_p.is_file():
                    try:
                        tl_data = json.loads(tl_p.read_text(encoding="utf-8"))
                        if isinstance(tl_data, list):
                            for item in tl_data:
                                if isinstance(item, dict) and item.get("hook_title"):
                                    hook_from_tl = str(item["hook_title"]).strip()
                                    break
                        elif isinstance(tl_data, dict) and tl_data.get("hook_title"):
                            hook_from_tl = str(tl_data["hook_title"]).strip()
                        if hook_from_tl:
                            break
                    except Exception:
                        pass
            if hook_from_tl:
                break

        matched_seg = None
        for seg in segments_list:
            if isinstance(seg, dict):
                sf = seg.get("filename") or seg.get("filepath") or seg.get("smart_clip_path")
                if sf and (
                    sf == fname
                    or Path(sf).name == fname
                    or Path(sf).stem == clean_stem
                    or Path(sf).stem == stem
                ):
                    matched_seg = seg
                    break

        if not matched_seg:
            for seg in segments_list:
                if isinstance(seg, dict):
                    t = str(seg.get("title") or seg.get("hook_title") or "").strip()
                    if t:
                        safe_t = "".join(c for c in t if c.isalnum() or c in " _-").strip().replace(" ", "_").lower()
                        if safe_t and (safe_t in stem.lower() or stem.lower() in safe_t):
                            matched_seg = seg
                            break

        if not matched_seg and i < len(segments_list) and isinstance(segments_list[i], dict):
            matched_seg = segments_list[i]

        score = None
        hook_title = hook_from_tl
        duration = None

        if matched_seg:
            raw_score = (
                matched_seg.get("score")
                or matched_seg.get("virality_score")
                or matched_seg.get("rating")
                or matched_seg.get("ai_rating")
            )
            if raw_score is not None:
                try:
                    if isinstance(raw_score, str):
                        raw_clean = re.sub(r"[^\d.]", "", raw_score.split("/")[0])
                        score = float(raw_clean)
                    else:
                        score = float(raw_score)
                except (TypeError, ValueError):
                    score = None

            if score is None and name_score is not None:
                score = name_score
            if not hook_title:
                cand_title = matched_seg.get("hook_title") or matched_seg.get("title") or name_title
                if cand_title:
                    hook_title = str(cand_title).strip()

            dur_cand = matched_seg.get("duration")
            if dur_cand is not None:
                try:
                    duration = float(dur_cand)
                except (TypeError, ValueError):
                    pass
            if duration is None:
                st_v = matched_seg.get("start_time") or matched_seg.get("start")
                et_v = matched_seg.get("end_time") or matched_seg.get("end")
                if st_v is not None and et_v is not None:
                    try:
                        duration = round(float(et_v) - float(st_v), 2)
                    except (TypeError, ValueError):
                        pass
        elif name_score is not None:
            score = name_score
            if not hook_title and name_title:
                hook_title = name_title

        if duration is None:
            duration = _probe_duration(clip_file)

        clip_rubric = matched_seg.get("rubric") if matched_seg else None
        if not clip_rubric and score is not None:
            clip_rubric = _normalize_rubric(None, int(score))

        clips.append(
            {
                "name": fname,
                "path": str(clip_file.resolve()),
                "size": clip_file.stat().st_size,
                "folder_type": "burned_sub",
                "score": score,
                "hook_title": hook_title,
                "duration": duration,
                "rubric": clip_rubric,
            }
        )

    return {"project_name": proj_dir.name, "clips": clips, "count": len(clips)}


def list_gdrive_videos(
    query: str = "", limit: int = 50, force_refresh: bool = False
) -> Dict[str, Any]:
    """List video files available on Google Drive (Colab mount or OAuth API)."""
    limit = max(1, min(200, int(limit)))

    try:
        from webui.drive_browser import is_colab_drive_available, list_drive_videos as list_colab_videos

        if is_colab_drive_available():
            pairs = list_colab_videos(search_query=query, limit=limit, force_refresh=force_refresh)
            videos = []
            for _label, full_path in pairs:
                try:
                    sz = os.path.getsize(full_path)
                except OSError:
                    sz = None
                videos.append(
                    {
                        "id": None,
                        "gdrive_file_id": None,
                        "name": os.path.basename(full_path),
                        "size": sz,
                        "size_formatted": _format_size(sz),
                        "path": full_path,
                        "video_path": full_path,
                    }
                )
            return {
                "available": True,
                "mode": "colab_mount",
                "videos": videos,
                "count": len(videos),
                "hint": "Colab Drive mount detected; pass 'path' as video_path to prepare_video (not gdrive_file_id).",
            }
    except Exception:
        pass

    token_path = BASE_DIR / "token_drive.json"
    cred_path = BASE_DIR / "credentials.json"
    if token_path.exists() or cred_path.exists():
        try:
            from scripts.gdrive_client import list_drive_videos as list_oauth_videos

            files = list_oauth_videos(search_query=query, page_size=limit)
            videos = []
            for f in files:
                sz = int(f["size"]) if f.get("size") else None
                videos.append(
                    {
                        "id": f["id"],
                        "name": f.get("name", "Untitled"),
                        "size": sz,
                        "size_formatted": _format_size(sz),
                        "modified_time": f.get("modifiedTime"),
                        "path": None,
                    }
                )
            return {"available": True, "mode": "oauth", "videos": videos, "count": len(videos)}
        except ImportError:
            return {
                "available": False,
                "mode": "oauth_missing_deps",
                "videos": [],
                "count": 0,
                "message": "Google Drive client library (google-api-python-client) is not installed",
            }
        except Exception as exc:
            raise RuntimeError(f"Failed to query Google Drive API: {exc}") from exc

    return {
        "available": False,
        "mode": "unconfigured",
        "videos": [],
        "count": 0,
        "message": "Google Drive is not mounted and no credentials.json / token_drive.json was found",
    }
