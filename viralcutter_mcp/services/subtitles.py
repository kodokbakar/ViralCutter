"""Clip subtitle reading and editing services (100% pure stdlib)."""

import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from viralcutter_mcp.security import (
    ALLOWED_SUBTITLE_EXTENSIONS,
    SecurityError,
    ValidationError,
    resolve_project_dir,
    sanitize_filename,
)


def _timestamp_to_seconds(ts_str: str) -> float:
    ts = ts_str.strip().replace(",", ".")
    parts = ts.split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    return float(ts or 0.0)


def _seconds_to_srt_ts(seconds: float) -> str:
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


def _seconds_to_vtt_ts(seconds: float) -> str:
    return _seconds_to_srt_ts(seconds).replace(",", ".")


def _seconds_to_ass_ts(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    if cs >= 100:
        s += 1
        cs = 0
    if s >= 60:
        m += 1
        s = 0
    if m >= 60:
        h += 1
        m = 0
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


def _parse_srt_or_vtt(content: str) -> List[Dict[str, Any]]:
    text = content.strip().lstrip("\ufeff").replace("\r\n", "\n")
    if text.startswith("WEBVTT"):
        lines = text.split("\n")
        body = []
        in_hdr = True
        for line in lines:
            if in_hdr:
                if not line.strip() or line.strip() == "WEBVTT":
                    in_hdr = False
                continue
            body.append(line)
        text = "\n".join(body)

    if not text.strip():
        return []

    cues: List[Dict[str, Any]] = []
    blocks = re.split(r"\n\s*\n", text.strip())
    idx = 1
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        arrow_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), -1)
        if arrow_idx == -1:
            continue
        start_s, end_s = lines[arrow_idx].split("-->", 1)
        end_s = end_s.strip().split()[0]
        cues.append(
            {
                "index": idx,
                "start": round(_timestamp_to_seconds(start_s), 3),
                "end": round(_timestamp_to_seconds(end_s), 3),
                "text": "\n".join(lines[arrow_idx + 1 :]),
            }
        )
        idx += 1
    return cues


def _parse_ass(content: str) -> List[Dict[str, Any]]:
    cues: List[Dict[str, Any]] = []
    idx = 1
    for line in content.splitlines():
        if line.startswith("Dialogue:"):
            parts = line[len("Dialogue:") :].split(",", 9)
            if len(parts) >= 10:
                start_s = _timestamp_to_seconds(parts[1].strip())
                end_s = _timestamp_to_seconds(parts[2].strip())
                raw_text = re.sub(r"\{[^}]*\}", "", parts[9]).replace("\\N", "\n").strip()
                cues.append(
                    {
                        "index": idx,
                        "start": round(start_s, 3),
                        "end": round(end_s, 3),
                        "text": raw_text,
                    }
                )
                idx += 1
    return cues


def _render_srt(cues: List[Dict[str, Any]]) -> str:
    out: List[str] = []
    for idx, cue in enumerate(cues, start=1):
        out.append(str(idx))
        out.append(f"{_seconds_to_srt_ts(cue['start'])} --> {_seconds_to_srt_ts(cue['end'])}")
        out.append(str(cue.get("text") or ""))
        out.append("")
    return "\n".join(out)


def _render_vtt(cues: List[Dict[str, Any]]) -> str:
    out = ["WEBVTT", ""]
    for idx, cue in enumerate(cues, start=1):
        out.append(str(idx))
        out.append(f"{_seconds_to_vtt_ts(cue['start'])} --> {_seconds_to_vtt_ts(cue['end'])}")
        out.append(str(cue.get("text") or ""))
        out.append("")
    return "\n".join(out)


def _render_ass(cues: List[Dict[str, Any]]) -> str:
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1080\n"
        "PlayResY: 1920\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Montserrat-ExtraBold,36,&H00FFFFFF,&H0000FFFF,&H00000000,&H00000000,-1,0,0,0,"
        "100,100,0,0,1,3,2,2,10,10,200,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    dialogues = []
    for cue in cues:
        st = _seconds_to_ass_ts(cue["start"])
        et = _seconds_to_ass_ts(cue["end"])
        txt = str(cue.get("text") or "").replace("\r\n", "\n").replace("\r", "").replace("\n", "\\N")
        dialogues.append(f"Dialogue: 0,{st},{et},Default,,0,0,0,,{txt}")
    return header + "\n".join(dialogues) + "\n"


def _resolve_sub_file(proj_dir: Path, filename: str) -> Path:
    clean_name = sanitize_filename(filename)
    ext = Path(clean_name).suffix.lower()
    if ext not in ALLOWED_SUBTITLE_EXTENSIONS:
        raise ValidationError(
            f"Unsupported subtitle extension '{ext}'. Allowed: {sorted(ALLOWED_SUBTITLE_EXTENSIONS)}"
        )
    subs_dir = (proj_dir / "subs").resolve()
    target = (subs_dir / clean_name).resolve()
    if target != subs_dir and subs_dir not in target.parents:
        raise SecurityError("Subtitle path escapes project subs/ directory")
    return target


def read_clip_subtitles(project_name: str, filename: Optional[str] = None) -> Dict[str, Any]:
    """List subtitle files in subs/ or read cues/segments from a specific subtitle file."""
    proj_dir = resolve_project_dir(project_name, must_exist=True)
    subs_dir = (proj_dir / "subs").resolve()

    if not filename:
        files = []
        if subs_dir.is_dir():
            for p in sorted(subs_dir.iterdir(), key=lambda x: x.name):
                if p.is_file() and p.suffix.lower() in ALLOWED_SUBTITLE_EXTENSIONS:
                    files.append(
                        {
                            "name": p.name,
                            "format": p.suffix.lstrip(".").lower(),
                            "size": p.stat().st_size,
                            "modified_at": p.stat().st_mtime,
                        }
                    )
        return {"project_name": proj_dir.name, "files": files, "count": len(files)}

    target = _resolve_sub_file(proj_dir, filename)
    if not target.is_file():
        raise FileNotFoundError(f"Subtitle file not found: {target.name}")

    ext = target.suffix.lstrip(".").lower()
    raw = target.read_text(encoding="utf-8-sig")

    if ext == "json":
        data = json.loads(raw)
        segs = data.get("segments", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        cues = [
            {
                "index": idx + 1,
                "start": float(s.get("start", 0.0)),
                "end": float(s.get("end", 0.0)),
                "text": str(s.get("text") or "").strip(),
            }
            for idx, s in enumerate(segs)
            if isinstance(s, dict)
        ]
        return {
            "project_name": proj_dir.name,
            "filename": target.name,
            "format": "json",
            "cues": cues,
            "count": len(cues),
            "data": data,
        }

    if ext == "ass":
        cues = _parse_ass(raw)
    else:
        cues = _parse_srt_or_vtt(raw)

    return {
        "project_name": proj_dir.name,
        "filename": target.name,
        "format": ext,
        "cues": cues,
        "count": len(cues),
    }


def _atomic_write_text(path: Path, text: str) -> None:
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.tmp.",
            delete=False,
        ) as f:
            tmp_path = Path(f.name)
            f.write(text)
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _parse_cue_bounds(item: Dict[str, Any], idx: int) -> Tuple[float, float]:
    if "start" not in item or "end" not in item:
        raise ValidationError(f"Cue at index {idx} must include 'start' and 'end'")
    raw_s = item["start"]
    raw_e = item["end"]
    if isinstance(raw_s, bool) or isinstance(raw_e, bool):
        raise ValidationError(f"Cue at index {idx} start/end must be numbers, not booleans")
    try:
        start_v = float(raw_s)
        end_v = float(raw_e)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"Cue at index {idx} has invalid numeric start/end: {exc}") from exc
    if not (math.isfinite(start_v) and math.isfinite(end_v)):
        raise ValidationError(f"Cue at index {idx} start/end must be finite numbers")
    if start_v < 0.0:
        raise ValidationError(f"Cue at index {idx} start ({start_v}) must be >= 0")
    if end_v < start_v:
        raise ValidationError(f"Cue at index {idx} end ({end_v}) must be >= start ({start_v})")
    return start_v, end_v


def _even_words(text_v: str, start_v: float, end_v: float) -> List[Dict[str, Any]]:
    tokens = text_v.split()
    if not tokens:
        return []
    if end_v <= start_v:
        return [
            {"word": tok, "start": round(start_v, 3), "end": round(start_v, 3)}
            for tok in tokens
        ]
    step = (end_v - start_v) / len(tokens)
    return [
        {
            "word": tok,
            "start": round(start_v + wi * step, 3),
            "end": round(start_v + (wi + 1) * step, 3),
        }
        for wi, tok in enumerate(tokens)
    ]


def _rescale_words(
    raw_words: List[Any],
    old_start: Optional[float],
    old_end: Optional[float],
    new_start: float,
    new_end: float,
    text_v: str,
) -> List[Dict[str, Any]]:
    if (
        old_start is not None
        and old_end is not None
        and math.isfinite(old_start)
        and math.isfinite(old_end)
        and abs(new_start - old_start) <= 1e-6
        and abs(new_end - old_end) <= 1e-6
    ):
        return [dict(w) if isinstance(w, dict) else w for w in raw_words]

    if (
        old_start is None
        or old_end is None
        or not math.isfinite(old_start)
        or not math.isfinite(old_end)
        or old_end <= old_start
    ):
        return _even_words(text_v, new_start, new_end)

    scale = (new_end - new_start) / (old_end - old_start)
    rescaled: List[Dict[str, Any]] = []
    for w in raw_words:
        if not isinstance(w, dict):
            continue
        w_copy = dict(w)
        ws_raw = w_copy.get("start")
        we_raw = w_copy.get("end")
        if ws_raw is not None and we_raw is not None:
            try:
                ws = float(ws_raw)
                we = float(we_raw)
            except (TypeError, ValueError):
                ws, we = old_start, old_start
            if math.isfinite(ws) and math.isfinite(we):
                new_ws = round(new_start + (ws - old_start) * scale, 3)
                new_we = round(new_start + (we - old_start) * scale, 3)
                new_ws = max(new_start, min(new_end, new_ws))
                new_we = max(new_ws, min(new_end, new_we))
                w_copy["start"] = new_ws
                w_copy["end"] = new_we
        rescaled.append(w_copy)
    return rescaled


def update_clip_subtitles(
    project_name: str,
    filename: str,
    cues: Optional[List[Dict[str, Any]]] = None,
    segments: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Update a clip subtitle file safely inside proj_dir/subs/."""
    proj_dir = resolve_project_dir(project_name, must_exist=True)
    target = _resolve_sub_file(proj_dir, filename)
    target.parent.mkdir(parents=True, exist_ok=True)
    ext = target.suffix.lstrip(".").lower()

    if ext == "json":
        existing: Dict[str, Any] = {}
        if target.is_file():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8-sig"))
            except json.JSONDecodeError as exc:
                raise ValidationError(
                    f"Existing subtitle file '{target.name}' contains malformed JSON: {exc}"
                ) from exc
            if isinstance(loaded, dict):
                existing = loaded
            elif isinstance(loaded, list):
                existing = {"segments": loaded}
            else:
                raise ValidationError(
                    f"Existing subtitle file '{target.name}' must contain a JSON object or array"
                )

        if segments is not None:
            if not isinstance(segments, list):
                raise ValidationError("'segments' must be a list")
            for idx, seg_item in enumerate(segments):
                if not isinstance(seg_item, dict):
                    raise ValidationError(f"Segment at index {idx} must be an object")
                if "start" in seg_item or "end" in seg_item:
                    _parse_cue_bounds(seg_item, idx)
            existing["segments"] = segments
            written_count = len(segments)
        elif cues is not None:
            if not isinstance(cues, list):
                raise ValidationError("'cues' must be a list")
            old_segs = existing.get("segments", []) if isinstance(existing.get("segments"), list) else []
            new_segs: List[Dict[str, Any]] = []
            for idx, cue in enumerate(cues):
                if not isinstance(cue, dict):
                    raise ValidationError(f"Cue at index {idx} must be an object")
                start_v, end_v = _parse_cue_bounds(cue, idx)
                text_v = str(cue.get("text") or "").strip()
                old_seg = old_segs[idx] if idx < len(old_segs) and isinstance(old_segs[idx], dict) else {}
                base_seg = dict(old_seg)
                old_text = str(old_seg.get("text") or "").strip() if old_seg else ""
                try:
                    old_start = float(old_seg["start"]) if "start" in old_seg and old_seg["start"] is not None else None
                    old_end = float(old_seg["end"]) if "end" in old_seg and old_seg["end"] is not None else None
                except (TypeError, ValueError):
                    old_start, old_end = None, None

                base_seg["start"] = start_v
                base_seg["end"] = end_v
                base_seg["text"] = text_v
                # Regenerate word timing if words missing or text changed; rescale proportionally if only timing changed
                if not base_seg.get("words") or idx >= len(old_segs) or old_text != text_v:
                    base_seg["words"] = _even_words(text_v, start_v, end_v)
                else:
                    base_seg["words"] = _rescale_words(
                        base_seg["words"],
                        old_start=old_start,
                        old_end=old_end,
                        new_start=start_v,
                        new_end=end_v,
                        text_v=text_v,
                    )
                new_segs.append(base_seg)
            existing["segments"] = new_segs
            written_count = len(new_segs)
        else:
            raise ValidationError("Either 'cues' or 'segments' must be provided")

        _atomic_write_text(target, json.dumps(existing, ensure_ascii=False, indent=2))
        return {
            "status": "updated",
            "project_name": proj_dir.name,
            "filename": target.name,
            "file_path": str(target.resolve()),
            "format": "json",
            "count": written_count,
        }

    # SRT / VTT / ASS
    cue_list = cues if cues is not None else segments
    if not isinstance(cue_list, list):
        raise ValidationError("Either 'cues' or 'segments' must be provided as a list")

    norm_cues: List[Dict[str, Any]] = []
    for idx, item in enumerate(cue_list):
        if not isinstance(item, dict):
            raise ValidationError(f"Cue at index {idx} must be an object")
        start_v, end_v = _parse_cue_bounds(item, idx)
        norm_cues.append(
            {
                "index": idx + 1,
                "start": start_v,
                "end": end_v,
                "text": str(item.get("text") or ""),
            }
        )

    if ext == "vtt":
        rendered = _render_vtt(norm_cues)
    elif ext == "ass":
        rendered = _render_ass(norm_cues)
    else:
        rendered = _render_srt(norm_cues)

    _atomic_write_text(target, rendered)
    return {
        "status": "updated",
        "project_name": proj_dir.name,
        "filename": target.name,
        "file_path": str(target.resolve()),
        "format": ext,
        "count": len(norm_cues),
    }
