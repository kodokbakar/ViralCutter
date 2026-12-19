"""Transcript reading, analysis guides, gaming signal analysis, and template catalogs (stdlib-safe)."""

import json
import math
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from viralcutter_mcp.security import BASE_DIR, ValidationError, resolve_project_dir


def _srt_time_to_seconds(t_str: str) -> float:
    parts = t_str.strip().replace(",", ".").split(":")
    if len(parts) == 3:
        h, m, s = parts
        return int(h) * 3600 + int(m) * 60 + float(s)
    if len(parts) == 2:
        m, s = parts
        return int(m) * 60 + float(s)
    return float(parts[0] or 0.0)


def _parse_srt_blocks(srt_content: str) -> List[Dict[str, Any]]:
    normalized = srt_content.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []
    ts_re = re.compile(r"(\d{2}:\d{2}:\d{2}[,\.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,\.]\d{3})")
    cues: List[Dict[str, Any]] = []
    for block in re.split(r"\n\s*\n", normalized):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        for i, ln in enumerate(lines):
            m = ts_re.search(ln)
            if m:
                body = " ".join(lines[i + 1 :]).strip()
                cues.append(
                    {
                        "start": _srt_time_to_seconds(m.group(1)),
                        "end": _srt_time_to_seconds(m.group(2)),
                        "text": body,
                    }
                )
                break
    return cues


def _seconds_to_srt_time(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms >= 1000:
        s += 1
        ms = 0
    if s >= 60:
        m += 1
        s = 0
    if m >= 60:
        h += 1
        m = 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def load_project_transcript_data(proj_dir: Path) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], str]:
    """Load (segments, words, language) from input.json / input.tsv / input.srt using pure stdlib."""
    segments: List[Dict[str, Any]] = []
    words: List[Dict[str, Any]] = []
    language = "auto"

    input_json = proj_dir / "input.json"
    if input_json.is_file():
        try:
            data = json.loads(input_json.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                language = str(data.get("language") or "auto")
                raw_segs = data.get("segments", [])
            elif isinstance(data, list):
                raw_segs = data
            else:
                raw_segs = []

            for seg in raw_segs:
                if not isinstance(seg, dict):
                    continue
                s_val = seg.get("start")
                e_val = seg.get("end")
                text = str(seg.get("text") or "").strip()
                seg_words = seg.get("words") or []
                if s_val is not None and e_val is not None:
                    segments.append(
                        {
                            "start": float(s_val),
                            "end": float(e_val),
                            "text": text,
                            "words": seg_words if isinstance(seg_words, list) else [],
                        }
                    )
                if isinstance(seg_words, list):
                    for w in seg_words:
                        if not isinstance(w, dict):
                            continue
                        w_text = str(w.get("word") or "").strip()
                        ws = w.get("start")
                        we = w.get("end")
                        if w_text and ws is not None and we is not None:
                            words.append(
                                {
                                    "word": w_text,
                                    "start": float(ws),
                                    "end": float(we),
                                    "score": float(w.get("score", 1.0) or 1.0),
                                }
                            )
        except Exception:
            segments = []
            words = []

    if not segments:
        input_tsv = proj_dir / "input.tsv"
        if input_tsv.is_file():
            lines = input_tsv.read_text(encoding="utf-8").splitlines()
            for line in lines[1:]:
                parts = line.strip().split("\t")
                if len(parts) >= 3:
                    try:
                        segments.append(
                            {
                                "start": float(parts[0]) / 1000.0,
                                "end": float(parts[1]) / 1000.0,
                                "text": parts[2].strip(),
                            }
                        )
                    except (ValueError, TypeError):
                        continue

    if not segments:
        input_srt = proj_dir / "input.srt"
        if input_srt.is_file():
            srt_content = input_srt.read_text(encoding="utf-8-sig")
            segments.extend(_parse_srt_blocks(srt_content))

    if not segments:
        raise FileNotFoundError(
            f"No transcript found in '{proj_dir.name}' (expected input.json, input.tsv, or input.srt)"
        )

    if not words:
        for seg in segments:
            text = str(seg.get("text") or "").strip()
            s = float(seg.get("start", 0.0))
            e = float(seg.get("end", s))
            tokens = text.split()
            if tokens and e > s:
                step = (e - s) / len(tokens)
                for idx, tok in enumerate(tokens):
                    words.append(
                        {
                            "word": tok,
                            "start": round(s + idx * step, 3),
                            "end": round(s + (idx + 1) * step, 3),
                            "score": 1.0,
                        }
                    )

    return segments, words, language


def format_tagged_transcript(segments: List[Dict[str, Any]], tag_interval: float = 12.0) -> str:
    """Format segments into continuous stream with (XXs) tags matching create_viral_segments.py."""
    if not segments:
        return ""
    first_start = float(segments[0].get("start", 0.0))
    parts = [f"({int(first_start)}s)"]
    last_tag_time = first_start
    for seg in segments:
        text = str(seg.get("text") or "").strip()
        end_time = float(seg.get("end", 0.0))
        if text:
            parts.append(text)
        if end_time - last_tag_time >= float(tag_interval):
            parts.append(f"({int(end_time)}s)")
            last_tag_time = end_time
    return " ".join(parts).strip()


def chunk_text_with_overlap(content: str, chunk_size: int = 20000) -> List[str]:
    """Split transcript into ~10%-overlap chunks respecting word boundaries."""
    if not content:
        return []
    chunk_size = max(50, int(chunk_size))
    if len(content) <= chunk_size:
        return [content]

    overlap_size = max(1000, int(chunk_size * 0.1)) if chunk_size >= 2000 else max(10, int(chunk_size * 0.1))
    overlap_size = min(overlap_size, max(1, chunk_size // 2))

    chunks: List[str] = []
    start = 0
    content_len = len(content)

    while start < content_len:
        end = min(start + chunk_size, content_len)
        if end < content_len:
            last_space = content.rfind(" ", start, end)
            if last_space != -1 and last_space > start:
                end = last_space
        chunk_text = content[start:end].strip()
        if chunk_text:
            chunks.append(chunk_text)
        if end >= content_len:
            break
        next_start = max(start + 1, end - overlap_size)
        safe_space = content.rfind(" ", start, next_start)
        if safe_space != -1 and safe_space + 1 > start:
            start = safe_space + 1
        else:
            start = next_start
    return chunks


def _filter_by_time_window(
    items: List[Dict[str, Any]],
    start_time: Optional[float],
    end_time: Optional[float],
) -> List[Dict[str, Any]]:
    if start_time is None and end_time is None:
        return items
    filtered: List[Dict[str, Any]] = []
    for item in items:
        s = float(item.get("start", 0.0))
        e = float(item.get("end", s))
        if start_time is not None and e < start_time:
            continue
        if end_time is not None and s > end_time:
            continue
        filtered.append(item)
    return filtered


def read_transcript(
    project_name: str,
    format: str = "tagged",
    chunk_index: Optional[int] = None,
    chunk_size: int = 20000,
    tag_interval: float = 12.0,
    start_time: Optional[float] = None,
    end_time: Optional[float] = None,
    offset: int = 0,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """Read project transcript in tagged (XXs), words, segments, or srt format."""
    proj_dir = resolve_project_dir(project_name, must_exist=True)
    fmt = str(format or "tagged").lower().strip()
    if fmt not in {"tagged", "words", "segments", "srt"}:
        raise ValidationError(f"Unsupported transcript format '{format}'. Must be tagged, words, segments, or srt")

    start_f: Optional[float] = None
    end_f: Optional[float] = None
    if start_time is not None:
        start_f = float(start_time)
        if not math.isfinite(start_f) or start_f < 0.0:
            raise ValidationError("start_time must be a finite number >= 0")
    if end_time is not None:
        end_f = float(end_time)
        if not math.isfinite(end_f) or end_f < 0.0:
            raise ValidationError("end_time must be a finite number >= 0")
    if start_f is not None and end_f is not None and end_f < start_f:
        raise ValidationError(f"end_time ({end_f}) must be >= start_time ({start_f})")

    offset_val = int(offset)
    if offset_val < 0:
        raise ValidationError("offset must be >= 0")
    if limit is not None and int(limit) < 1:
        raise ValidationError("limit must be >= 1")

    segments, words, language = load_project_transcript_data(proj_dir)
    duration_seconds = round(max((float(s.get("end", 0.0)) for s in segments), default=0.0), 3)

    if fmt == "words":
        filtered_words = _filter_by_time_window(words, start_f, end_f)
        eff_limit = 500 if limit is None else min(2000, int(limit))
        sliced = filtered_words[offset_val : offset_val + eff_limit]
        total_count = len(filtered_words)
        has_more = (offset_val + len(sliced)) < total_count
        return {
            "project_name": proj_dir.name,
            "format": "words",
            "language": language,
            "duration_seconds": duration_seconds,
            "total_count": total_count,
            "offset": offset_val,
            "limit": eff_limit,
            "count": len(sliced),
            "has_more": has_more,
            "next_offset": (offset_val + len(sliced)) if has_more else None,
            "words": sliced,
        }

    if fmt == "segments":
        filtered_segs = _filter_by_time_window(segments, start_f, end_f)
        eff_limit = 200 if limit is None else min(1000, int(limit))
        sliced = filtered_segs[offset_val : offset_val + eff_limit]
        total_count = len(filtered_segs)
        has_more = (offset_val + len(sliced)) < total_count
        return {
            "project_name": proj_dir.name,
            "format": "segments",
            "language": language,
            "duration_seconds": duration_seconds,
            "total_count": total_count,
            "offset": offset_val,
            "limit": eff_limit,
            "count": len(sliced),
            "has_more": has_more,
            "next_offset": (offset_val + len(sliced)) if has_more else None,
            "segments": sliced,
        }

    if fmt == "srt":
        input_srt = proj_dir / "input.srt"
        raw_srt_text: Optional[str] = None
        if input_srt.is_file():
            raw_srt_text = input_srt.read_text(encoding="utf-8-sig")
            srt_cues = _parse_srt_blocks(raw_srt_text) or segments
        else:
            srt_cues = segments

        filtered_cues = _filter_by_time_window(srt_cues, start_f, end_f)
        eff_limit = 200 if limit is None else min(2000, int(limit))
        sliced = filtered_cues[offset_val : offset_val + eff_limit]
        total_count = len(filtered_cues)
        has_more = (offset_val + len(sliced)) < total_count
        max_raw_chars = max(20000, int(chunk_size))

        if (
            raw_srt_text is not None
            and start_f is None
            and end_f is None
            and offset_val == 0
            and not has_more
            and len(raw_srt_text) <= max_raw_chars
        ):
            srt_text = raw_srt_text
        else:
            lines: List[str] = []
            for idx, seg in enumerate(sliced, start=offset_val + 1):
                lines.append(str(idx))
                lines.append(
                    f"{_seconds_to_srt_time(seg['start'])} --> {_seconds_to_srt_time(seg['end'])}"
                )
                lines.append(str(seg.get("text") or ""))
                lines.append("")
            srt_text = "\n".join(lines)

        return {
            "project_name": proj_dir.name,
            "format": "srt",
            "language": language,
            "duration_seconds": duration_seconds,
            "total_count": total_count,
            "offset": offset_val,
            "limit": eff_limit,
            "count": len(sliced),
            "has_more": has_more,
            "next_offset": (offset_val + len(sliced)) if has_more else None,
            "text": srt_text,
        }

    # Tagged format with 10% overlap chunking
    tagged = format_tagged_transcript(segments, tag_interval=float(tag_interval))
    chunks = chunk_text_with_overlap(tagged, chunk_size=int(chunk_size))
    total_chunks = max(1, len(chunks))
    idx = 0 if chunk_index is None else int(chunk_index)
    if idx < 0 or idx >= total_chunks:
        raise ValidationError(f"chunk_index {idx} out of range (0..{total_chunks - 1})")

    return {
        "project_name": proj_dir.name,
        "format": "tagged",
        "language": language,
        "duration_seconds": duration_seconds,
        "total_chars": len(tagged),
        "total_chunks": total_chunks,
        "chunk_index": idx,
        "has_more": idx < total_chunks - 1,
        "text": chunks[idx] if chunks else "",
    }


def list_broll_templates() -> Dict[str, Any]:
    """Return all available HTML Motion B-roll templates and sample payloads."""
    from scripts.broll_engine import CATALOG

    templates = list(CATALOG)
    return {"templates": templates, "count": len(templates)}


def list_subtitle_presets() -> Dict[str, Any]:
    """Return built-in subtitle style presets and available font IDs."""
    from webui.backend.core.subtitle_presets import SUBTITLE_PRESETS

    fonts: List[Dict[str, Any]] = []
    try:
        from scripts.subtitle_fonts import FONT_CATALOG

        for font_id, entry in FONT_CATALOG.items():
            fonts.append(
                {
                    "id": font_id,
                    "label": entry.get("label", font_id),
                    "filename": entry.get("filename"),
                }
            )
    except Exception:
        for font_id, label in (
            ("montserrat_extrabold", "Montserrat ExtraBold"),
            ("poppins_extrabold", "Poppins ExtraBold"),
            ("roboto_bold", "Roboto Bold"),
            ("barlow_semibold", "Barlow SemiBold"),
            ("anton_regular", "Anton Regular"),
        ):
            fonts.append({"id": font_id, "label": label})

    return {
        "presets": dict(SUBTITLE_PRESETS),
        "preset_names": list(SUBTITLE_PRESETS.keys()),
        "fonts": fonts,
    }


def _read_prompt_txt() -> str:
    prompt_path = BASE_DIR / "prompt.txt"
    if prompt_path.is_file():
        return prompt_path.read_text(encoding="utf-8")
    return ""


def get_analysis_guide(
    mode: str = "podcast",
    min_duration: int = 15,
    max_duration: int = 90,
    num_segments: int = 3,
) -> Dict[str, Any]:
    """Return ViralCutter analysis rules, JSON schemas, rubric spec, and B-roll catalog."""
    m = str(mode or "podcast").lower().strip()
    if m not in {"podcast", "smart_clipping", "gaming"}:
        raise ValidationError("mode must be one of: podcast, smart_clipping, gaming")

    try:
        from scripts import virality_rubric

        rubric_spec = {
            "weights": dict(virality_rubric.WEIGHTS),
            "dimensions": dict(virality_rubric.DIMENSIONS),
        }
    except Exception:
        rubric_spec = {
            "weights": {
                "hook_strength": 0.25,
                "retention_flow": 0.25,
                "emotional_resonance": 0.20,
                "shareability": 0.15,
                "audio_dynamics": 0.15,
            },
            "dimensions": {
                "hook_strength": "Stop-the-Scroll Impact (0-3s)",
                "retention_flow": "Narrative Flow & Momentum",
                "emotional_resonance": "Emotional Depth & Value",
                "shareability": "Virality & Share Probability",
                "audio_dynamics": "Audio Energy & Delivery Rhythm",
            },
        }

    broll_info = list_broll_templates()

    if m == "podcast":
        rules = [
            "NO GARBAGE STARTS: Never start with filler ('Um', 'Uh', 'So...'). Start with a hook statement, question, or action.",
            "STANDALONE TEST: Clip must make complete sense to a stranger without prior episode context.",
            "NARRATIVE ARC: Hook (0-3s) -> Story/Value -> Satisfying Punchline. Never cut mid-sentence.",
            f"DURATION: Each segment must be between {int(min_duration)}s and {int(max_duration)}s.",
            "HOOK_TITLE: Strictly 3-6 words, ALL CAPS, same language as transcript, zero passive fluff ('Tips untuk...', 'Cara membuat...').",
            "RUBRIC: Score hook_strength, retention_flow, emotional_resonance, shareability (1.0-10.0) + verdict.",
            "B-ROLL: Optional 0-3 items per segment using exact spoken 'trigger_phrase' (2-4 words) for millisecond sync.",
        ]
        output_schema = {
            "segments": [
                {
                    "title": "Short descriptive title (same language as transcript)",
                    "hook_title": "ALL CAPS 3-6 WORD HOOK?!",
                    "start_time": 12.5,
                    "end_time": 58.2,
                    "reasoning": "1-2 sentences explaining viral value",
                    "score": 92,
                    "rubric": {
                        "hook_strength": 9.2,
                        "retention_flow": 9.0,
                        "emotional_resonance": 8.8,
                        "shareability": 9.0,
                        "verdict": "Concise viral verdict",
                    },
                    "broll_items": [
                        {
                            "trigger_phrase": "naik 85 persen",
                            "start_offset": 5.0,
                            "duration": 3.5,
                            "template_id": "sleek_stat_badge",
                            "data": {"target_number": "85", "prefix": "+", "suffix": "%", "label": "Growth"},
                        }
                    ],
                }
            ]
        }
    elif m == "smart_clipping":
        rules = [
            "3-PART NARRATIVE SPLICING: Build each clip from Hook (3-10s opening) + Core (main explanation) + Payoff (climax/punchline).",
            "Can skip boring filler/tangents between Hook, Core, and Payoff using sub-segments or segments_to_splice.",
            f"TOTAL SPLICED DURATION: Between {int(min_duration)}s and {int(max_duration)}s.",
            "HOOK_TITLE: Strictly 3-6 words, ALL CAPS, curiosity-inducing, same language as transcript.",
            "Pass either hook/core/payoff dicts with start_time/end_time/text OR explicit segments_to_splice [[s1, e1], ...].",
            "B-ROLL: Suggest 0-3 items with exact spoken 'trigger_phrase' inside the spliced dialogue.",
        ]
        output_schema = {
            "segments": [
                {
                    "title": "Narrative topic title",
                    "hook_title": "RAHASIA BESAR YANG DISEMBUNYIKAN?!",
                    "reasoning": "Why this spliced arc holds retention",
                    "score": 93,
                    "hook": {"start_time": 10.2, "end_time": 16.4, "text": "Hook dialogue"},
                    "core": {"start_time": 42.0, "end_time": 68.5, "text": "Core story"},
                    "payoff": {"start_time": 95.1, "end_time": 108.0, "text": "Payoff punchline"},
                    "broll_items": [],
                }
            ]
        }
    else:  # gaming
        rules = [
            "OFFLINE MULTIMODAL SIGNALS: First call analyze_gaming_signals(project_name) to inspect audio spikes, shout keywords, and facecam peaks.",
            "REFINEMENT: Review transcript words around each candidate peak to choose the best buildup start and post-reaction end.",
            f"DURATION: Between {int(min_duration)}s and {int(max_duration)}s.",
            "HOOK_TITLE: High-CTR 3-6 word ALL CAPS gaming hook in transcript language (e.g. 'DETIK-DETIK CLUTCH PANIK?!').",
            "RENDERING: Use render_clips(..., pipeline_mode='gaming', orientation='9:16_gaming_split', gaming_layout='split_30_70').",
        ]
        output_schema = {
            "segments": [
                {
                    "title": "INSANE CLUTCH MOMENT?!",
                    "hook_title": "INSANE CLUTCH MOMENT?!",
                    "start_time": 118.4,
                    "end_time": 154.8,
                    "score": 91,
                    "reasoning": "Clutch silence buildup followed by triple-kill audio spike.",
                    "keywords": ["clutch", "no way"],
                }
            ]
        }

    return {
        "mode": m,
        "num_segments": int(num_segments),
        "min_duration": int(min_duration),
        "max_duration": int(max_duration),
        "rules": rules,
        "output_schema": output_schema,
        "rubric_spec": rubric_spec,
        "broll_templates": broll_info["templates"],
        "prompt_template": _read_prompt_txt() if m == "podcast" else None,
    }


def analyze_gaming_signals(
    project_name: str,
    num_segments: int = 5,
    min_duration: float = 20.0,
    max_duration: float = 60.0,
    facecam_crop: str = "auto",
    language: str = "auto",
) -> Dict[str, Any]:
    """Run offline multimodal gaming detectors (audio spikes, shout keywords, facecam) + NMS."""
    proj_dir = resolve_project_dir(project_name, must_exist=True)
    from scripts import gaming_audio_detector, gaming_keyword_detector, gaming_scorer

    words: List[Dict[str, Any]] = []
    detected_lang = "id"
    try:
        _segs, words, raw_lang = load_project_transcript_data(proj_dir)
        if raw_lang and raw_lang != "auto":
            detected_lang = raw_lang
    except FileNotFoundError:
        words = []

    eff_lang = detected_lang if (not language or language == "auto") else language

    video_file = None
    for cand_name in ("input.mp4", "input_video.mp4"):
        cand = proj_dir / cand_name
        if cand.is_file():
            video_file = str(cand)
            break

    audio_file = None
    cached_wav = proj_dir / "audio_16k.wav"
    if cached_wav.is_file() and cached_wav.stat().st_size > 1000:
        audio_file = str(cached_wav)

    warnings_list: List[str] = []
    detected_facecam_box: Optional[str] = None
    rms_values: List[float] = []
    audio_events: List[Dict[str, Any]] = []
    if audio_file or video_file or (proj_dir / "rms_cache.json").is_file():
        try:
            rms_values, _mean, _std = gaming_audio_detector.extract_audio_rms_curve(
                video_file or audio_file or "",
                audio_path=audio_file,
                project_folder=str(proj_dir),
            )
            if rms_values:
                audio_events = gaming_audio_detector.detect_audio_events(rms_values, sample_rate_hz=10.0)
        except Exception as exc:
            warnings_list.append(f"Audio RMS extraction failed: {exc}")
            rms_values = []
            audio_events = []

    keyword_events = gaming_keyword_detector.scan_shout_keywords(words) if words else []

    face_events: List[Dict[str, Any]] = []
    crop_str = str(facecam_crop or "none").strip().lower()
    if crop_str not in {"none", "off", "no", "false"} and video_file:
        try:
            import importlib.util

            if importlib.util.find_spec("cv2") is not None:
                from scripts import gaming_facecam_detector

                valid_events = [
                    ev
                    for ev in (audio_events + keyword_events)
                    if isinstance(ev, dict) and "timestamp" in ev
                ]
                valid_events.sort(key=lambda x: float(x.get("score", 0.0)), reverse=True)
                candidate_ts = [ev["timestamp"] for ev in valid_events[:15]]
                if candidate_ts:
                    box = (
                        gaming_facecam_detector.auto_detect_facecam_box(video_file)
                        if crop_str == "auto"
                        else facecam_crop
                    )
                    if box:
                        detected_facecam_box = str(box)
                        face_events = gaming_facecam_detector.detect_facecam_reactions(
                            video_path=video_file,
                            facecam_box_str=box,
                            candidate_timestamps=candidate_ts,
                        )
        except Exception as exc:
            warnings_list.append(f"Facecam detection failed: {exc}")
            face_events = []

    fused = gaming_scorer.fuse_gaming_scores(
        audio_events=audio_events,
        keyword_events=keyword_events,
        face_events=face_events,
        speech_events=words,
        isolated_audio_penalty=0.6,
        convergence_boost=1.15,
    )
    peaks = gaming_scorer.apply_non_maximum_suppression(fused, radius_sec=45.0)[: max(1, int(num_segments))]

    video_duration = 0.0
    if words:
        video_duration = max((float(w.get("end", 0.0)) for w in words), default=0.0)
    if rms_values:
        video_duration = max(video_duration, len(rms_values) / 10.0)
    if video_duration <= 0.0 and video_file:
        try:
            from scripts import refine_segments

            video_duration = float(refine_segments.get_project_video_duration(str(proj_dir)) or 0.0)
        except Exception:
            video_duration = 0.0

    windows = (
        gaming_scorer.generate_gaming_windows(
            peaks=peaks,
            video_duration=video_duration,
            min_duration=float(min_duration),
            max_duration=float(max_duration),
            language=eff_lang,
            transcript_words=words,
            audio_rms=rms_values or None,
            sample_rate_hz=10.0,
        )
        if peaks and video_duration > 0.0
        else []
    )

    return {
        "project_name": proj_dir.name,
        "language": eff_lang,
        "video_duration": round(video_duration, 2),
        "facecam_box": detected_facecam_box,
        "signals_summary": {
            "audio_events_count": len(audio_events),
            "keyword_events_count": len(keyword_events),
            "face_events_count": len(face_events),
            "fused_candidates_count": len(fused),
        },
        "candidates": peaks,
        "segments": windows,
        "warnings": warnings_list,
    }
