"""Segment normalization, alignment, B-roll snapping, and dual atomic persistence."""

import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from viralcutter_mcp.security import (
    FORBIDDEN_FILENAMES,
    SecurityError,
    ValidationError,
    resolve_project_dir,
)
from viralcutter_mcp.services.transcript import load_project_transcript_data

_FLUFF_PREFIXES = (
    "TIPS UNTUK ",
    "TIPS ",
    "CARA CEPAT UNTUK ",
    "MEMBAHAS TENTANG ",
    "APAKAH ANDA TAHU ",
    "BAGAIMANA CARA ",
    "INILAH CARA ",
)


def parse_time_ref(val: Any) -> float:
    """Parse int/float/string timestamps ('12.5', '(12s)', '01:15', '00:01:15.5') into float seconds."""
    if val is None or isinstance(val, bool):
        return 0.0
    if isinstance(val, (int, float)):
        f_val = float(val)
        if not math.isfinite(f_val):
            raise ValidationError(f"Time value must be finite, got {val!r}")
        return max(0.0, f_val)

    cleaned = str(val).strip("()s \t\r\n")
    if not cleaned:
        return 0.0
    if cleaned.lower() in {"nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}:
        raise ValidationError(f"Time value must be finite, got {val!r}")

    if ":" in cleaned:
        parts = cleaned.split(":")
        try:
            if len(parts) == 3:
                res = float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])
            elif len(parts) == 2:
                res = float(parts[0]) * 60.0 + float(parts[1])
            else:
                res = None
            if res is not None:
                if not math.isfinite(res):
                    raise ValidationError(f"Time value must be finite, got {val!r}")
                return max(0.0, round(res, 3))
        except (TypeError, ValueError):
            pass

    match = re.search(r"(\d+(?:\.\d+)?)", cleaned)
    if match:
        try:
            res = float(match.group(1))
            if not math.isfinite(res):
                raise ValidationError(f"Time value must be finite, got {val!r}")
            return max(0.0, res)
        except (TypeError, ValueError):
            pass
    return 0.0


def _normalize_hook_title(raw_hook: Any, fallback: str = "VIRAL HOOK") -> str:
    try:
        from scripts.create_viral_segments import extract_hook_title_from_response

        return extract_hook_title_from_response(str(raw_hook or ""), fallback=fallback)
    except Exception:
        pass

    title = str(raw_hook or "").strip().upper()
    if not title:
        title = str(fallback or "VIRAL HOOK").strip().upper()
    changed = True
    while changed:
        changed = False
        for prefix in _FLUFF_PREFIXES:
            if title.startswith(prefix):
                title = title[len(prefix) :].strip()
                changed = True
                break
    if not title:
        title = "VIRAL HOOK"
    words = title.split()
    if len(words) > 6:
        title = " ".join(words[:6])
    return title


def _normalize_score_and_rubric(
    raw_score: Any, raw_rubric: Any, reasoning: str
) -> Tuple[int, Dict[str, Any]]:
    try:
        parsed_score = float(raw_score)
        if not math.isfinite(parsed_score):
            raise ValidationError(f"Segment score must be finite, got {raw_score!r}")
        score_int = max(0, min(100, int(round(parsed_score))))
    except (TypeError, ValueError):
        score_int = 85

    try:
        from scripts import virality_rubric

        if isinstance(raw_rubric, dict) and raw_rubric:
            return virality_rubric.compute_composite_score(
                raw_rubric, audio_energy=75.0, user_verdict=reasoning or None
            )
        return score_int, virality_rubric.normalize_rubric_dict(None, score_int)
    except Exception:
        base_dim = max(1.0, min(10.0, round(float(score_int) / 10.0, 1)))
        if isinstance(raw_rubric, dict) and "hook_strength" in raw_rubric:
            rubric = dict(raw_rubric)
            rubric.setdefault("composite_score", score_int)
            rubric.setdefault("verdict", reasoning or "High-retention segment.")
            return int(rubric.get("composite_score", score_int)), rubric
        return score_int, {
            "composite_score": score_int,
            "hook_strength": base_dim,
            "retention_flow": base_dim,
            "emotional_resonance": base_dim,
            "shareability": base_dim,
            "audio_dynamics": base_dim,
            "verdict": reasoning or "High-retention segment.",
        }


def _snap_time_to_words(
    ts: float, words: List[Dict[str, Any]], is_start: bool, window: float = 3.0, margin: float = 0.05
) -> float:
    if not words:
        return max(0.0, float(ts))
    try:
        from scripts.smart_clipping import snap_time_to_word_boundary

        return float(snap_time_to_word_boundary(ts, words, is_start=is_start, window=window, margin=margin))
    except Exception:
        pass

    target = float(ts)
    best_dist = float("inf")
    best_t = None
    for w in words:
        ref = float(w["start"] if is_start else w["end"])
        diff = abs(ref - target)
        if diff <= window and diff < best_dist:
            best_dist = diff
            best_t = ref
    if best_t is None:
        return max(0.0, target)
    return max(0.0, round(best_t - margin if is_start else best_t + margin, 3))


def _map_words_to_splice_timeline(
    slices: List[Tuple[float, float]], words: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    mapped: List[Dict[str, Any]] = []
    offset = 0.0
    for s_start, s_end in slices:
        dur = max(0.0, s_end - s_start)
        for w in words:
            ws = float(w.get("start", 0.0))
            we = float(w.get("end", 0.0))
            if we > s_start and ws < s_end:
                w_copy = dict(w)
                w_copy["start"] = round(offset + max(0.0, ws - s_start), 3)
                w_copy["end"] = round(offset + min(dur, we - s_start), 3)
                mapped.append(w_copy)
        offset += dur
    return mapped


def _snap_broll(
    raw_broll: Any,
    words: List[Dict[str, Any]],
    start_time: float,
    end_time: float,
    slices: Optional[List[Tuple[float, float]]] = None,
) -> List[Dict[str, Any]]:
    if not isinstance(raw_broll, list) or not raw_broll:
        return []
    try:
        from scripts.broll_engine import normalize_broll_items, snap_broll_items_to_transcript

        if words:
            if slices:
                rel_words = _map_words_to_splice_timeline(slices, words)
            else:
                rel_words = _map_words_to_splice_timeline([(start_time, end_time)], words)
            if rel_words:
                return snap_broll_items_to_transcript(raw_broll, {"segments": [{"words": rel_words}]})
        return normalize_broll_items(raw_broll, max_items=3, min_gap=3.0)
    except Exception:
        return []


def _align_raw_ref_segment(
    seg: Dict[str, Any],
    transcript_segments: List[Dict[str, Any]],
    min_duration: float,
    max_duration: float,
) -> Tuple[float, float]:
    ref_val = parse_time_ref(seg.get("start_time_ref", "(0s)"))
    start_text = re.sub(r"[^\w\s]", "", str(seg.get("start_text") or "").lower().strip())
    end_text = re.sub(r"[^\w\s]", "", str(seg.get("end_text") or "").lower().strip())

    start_idx = 0
    min_diff = float("inf")
    for i, ts in enumerate(transcript_segments):
        diff = abs(float(ts["start"]) - ref_val)
        if diff < min_diff:
            min_diff = diff
            start_idx = i
        if float(ts["start"]) > ref_val + 25.0:
            break
    start_idx = max(0, start_idx - 10)

    final_start = -1.0
    match_idx = -1
    for i in range(max(0, start_idx - 50), min(len(transcript_segments), start_idx + 200)):
        cand = re.sub(r"[^\w\s]", "", str(transcript_segments[i]["text"]).lower())
        if start_text and (start_text in cand or cand in start_text):
            final_start = float(transcript_segments[i]["start"])
            match_idx = i
            break
    if final_start < 0 and start_text:
        for i, ts in enumerate(transcript_segments):
            cand = re.sub(r"[^\w\s]", "", str(ts["text"]).lower())
            if start_text in cand or cand in start_text:
                final_start = float(ts["start"])
                match_idx = i
                break
    if final_start < 0:
        final_start = (
            float(transcript_segments[start_idx]["start"])
            if start_idx < len(transcript_segments)
            else ref_val
        )
        match_idx = start_idx

    final_end = -1.0
    if match_idx >= 0:
        for i in range(match_idx, min(len(transcript_segments), match_idx + 200)):
            cand = re.sub(r"[^\w\s]", "", str(transcript_segments[i]["text"]).lower())
            if end_text and (end_text in cand or cand in end_text):
                final_end = float(transcript_segments[i]["end"])
                break

    if final_end <= final_start:
        final_end = final_start + float(min_duration)

    dur = final_end - final_start
    if dur < min_duration:
        final_end = final_start + float(min_duration)
    elif dur > max_duration:
        final_end = final_start + float(max_duration)
    return round(final_start, 3), round(final_end, 3)


def _sanitize_broll_items(raw_broll: Any, proj_dir: Path) -> Any:
    if not isinstance(raw_broll, list):
        return raw_broll
    broll_cache = (proj_dir / "broll_cache").resolve()
    sanitized: List[Any] = []
    for item in raw_broll:
        if not isinstance(item, dict):
            sanitized.append(item)
            continue
        item_copy = dict(item)
        vp = item_copy.get("video_path")
        if vp is not None:
            if not isinstance(vp, str) or "\0" in vp:
                raise ValidationError("Invalid broll_items[*].video_path")
            vp_str = vp.strip()
            if not vp_str:
                item_copy.pop("video_path", None)
            else:
                cand = Path(vp_str)
                try:
                    resolved = (broll_cache / cand).resolve() if not cand.is_absolute() else cand.resolve()
                except OSError as exc:
                    raise ValidationError(f"Invalid broll_items[*].video_path: {exc}") from exc
                if broll_cache not in resolved.parents or resolved.name.lower() in FORBIDDEN_FILENAMES:
                    raise SecurityError(
                        "broll_items[*].video_path must reside inside the project's broll_cache/ directory"
                    )
                item_copy["video_path"] = str(resolved)
        sanitized.append(item_copy)
    return sanitized


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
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
            json.dump(data, f, ensure_ascii=False, indent=4)
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def save_viral_segments(
    project_name: str,
    segments: List[Dict[str, Any]],
    mode: str = "podcast",
    min_duration: float = 15.0,
    max_duration: float = 90.0,
) -> Dict[str, Any]:
    """Validate, coerce to float, normalize rubric/hook/B-roll, and write viral_segments.txt + .json."""
    proj_dir = resolve_project_dir(project_name, must_exist=True)
    if not isinstance(segments, list) or len(segments) == 0:
        raise ValidationError("'segments' must be a non-empty list of segment objects")

    try:
        min_dur_f = float(min_duration)
        max_dur_f = float(max_duration)
    except (TypeError, ValueError) as exc:
        raise ValidationError("min_duration and max_duration must be numeric") from exc
    if not (math.isfinite(min_dur_f) and math.isfinite(max_dur_f)):
        raise ValidationError("min_duration and max_duration must be finite numbers")
    if min_dur_f <= 0 or max_dur_f <= 0 or min_dur_f > max_dur_f:
        raise ValidationError(
            f"Invalid duration bounds: min_duration ({min_dur_f}) must be > 0 and <= max_duration ({max_dur_f})"
        )

    transcript_segments: List[Dict[str, Any]] = []
    words: List[Dict[str, Any]] = []
    try:
        transcript_segments, words, _lang = load_project_transcript_data(proj_dir)
    except FileNotFoundError:
        pass

    normalized: List[Dict[str, Any]] = []

    for idx, raw_seg in enumerate(segments):
        if not isinstance(raw_seg, dict):
            raise ValidationError(f"Segment at index {idx} must be an object")

        seg = dict(raw_seg)
        title = str(seg.get("title") or seg.get("hook_title") or seg.get("ai_hook_title") or f"Segment_{idx + 1}").strip()
        raw_hook = seg.get("hook_title") or seg.get("ai_hook_title") or title
        hook_title = _normalize_hook_title(raw_hook, fallback=title)
        reasoning = str(
            seg.get("reasoning")
            or seg.get("explanation")
            or seg.get("virality_explanation")
            or seg.get("rationale")
            or seg.get("description")
            or ""
        ).strip()

        if "score" in seg and seg["score"] is not None:
            raw_score = seg["score"]
        elif "virality_score" in seg and seg["virality_score"] is not None:
            raw_score = seg["virality_score"]
        else:
            raw_score = 85
        score_val, rubric_dict = _normalize_score_and_rubric(raw_score, seg.get("rubric"), reasoning)

        # Detect smart-clipping narrative structure or explicit splice list
        sub_container = seg.get("segments") if isinstance(seg.get("segments"), dict) else seg
        has_narrative_parts = any(
            isinstance(sub_container.get(k), dict) for k in ("hook", "core", "payoff")
        )
        explicit_splice = seg.get("segments_to_splice") or seg.get("sub_segments")

        slices: Optional[List[Tuple[float, float]]] = None
        hook_part = None
        core_part = None
        payoff_part = None

        if isinstance(explicit_splice, list) and len(explicit_splice) > 0:
            parsed_slices: List[Tuple[float, float]] = []
            for pair in explicit_splice:
                if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                    raise ValidationError(f"Invalid splice pair in segment {idx}: {pair}")
                s_v = float(round(parse_time_ref(pair[0]), 3))
                e_v = float(round(parse_time_ref(pair[1]), 3))
                if e_v <= s_v:
                    raise ValidationError(f"Splice slice end must exceed start in segment {idx}: {pair}")
                parsed_slices.append((s_v, e_v))
            slices = parsed_slices
            start_f = float(round(min(s for s, _ in slices), 3))
            end_f = float(round(max(e for _, e in slices), 3))
            dur_f = float(round(sum(e - s for s, e in slices), 3))
        elif has_narrative_parts:
            parsed_slices = []
            for part_name in ("hook", "core", "payoff"):
                part = sub_container.get(part_name)
                if isinstance(part, dict):
                    raw_s = parse_time_ref(part.get("start_time") if "start_time" in part else part.get("start"))
                    raw_e = parse_time_ref(part.get("end_time") if "end_time" in part else part.get("end"))
                    s_v = float(round(_snap_time_to_words(raw_s, words, is_start=True), 3))
                    e_v = float(round(_snap_time_to_words(raw_e, words, is_start=False), 3))
                    if e_v <= s_v:
                        s_v = float(round(raw_s, 3))
                        e_v = float(round(raw_e, 3))
                    if e_v > s_v:
                        parsed_slices.append((s_v, e_v))
                        norm_part = {
                            "start_time": float(s_v),
                            "end_time": float(e_v),
                            "text": str(part.get("text") or "").strip(),
                        }
                        if part_name == "hook":
                            hook_part = norm_part
                        elif part_name == "core":
                            core_part = norm_part
                        else:
                            payoff_part = norm_part
            if not parsed_slices:
                raise ValidationError(f"Smart-clipping segment {idx} has no valid hook/core/payoff ranges")
            slices = parsed_slices
            start_f = float(round(min(s for s, _ in slices), 3))
            end_f = float(round(max(e for _, e in slices), 3))
            dur_f = float(round(sum(e - s for s, e in slices), 3))
        else:
            raw_start = seg.get("start_time") if "start_time" in seg else seg.get("start")
            raw_end = seg.get("end_time") if "end_time" in seg else seg.get("end")

            if raw_start is None and (seg.get("start_time_ref") is not None or seg.get("start_text")):
                if not transcript_segments:
                    raise ValidationError(
                        f"Segment {idx} uses raw transcript references without an available project transcript"
                    )
                start_f, end_f = _align_raw_ref_segment(
                    seg, transcript_segments, float(min_duration), float(max_duration)
                )
            else:
                if raw_start is None:
                    raise ValidationError(f"Segment {idx} is missing start_time / start")
                start_f = float(round(parse_time_ref(raw_start), 3))
                if raw_end is not None:
                    end_f = float(round(parse_time_ref(raw_end), 3))
                elif seg.get("duration") is not None:
                    end_f = float(round(start_f + parse_time_ref(seg["duration"]), 3))
                else:
                    raise ValidationError(f"Segment {idx} is missing end_time / end / duration")

            if end_f <= start_f:
                raise ValidationError(
                    f"Segment {idx} end_time ({end_f}) must be greater than start_time ({start_f})"
                )
            dur_f = float(round(end_f - start_f, 3))

        sanitized_broll = _sanitize_broll_items(seg.get("broll_items"), proj_dir)
        broll_items = _snap_broll(sanitized_broll, words, start_f, end_f, slices=slices)

        out_seg: Dict[str, Any] = {
            "order": idx + 1,
            "title": title,
            "hook_title": hook_title,
            "start_time": float(start_f),
            "end_time": float(end_f),
            "duration": float(dur_f),
            "score": int(score_val),
            "rubric": rubric_dict,
            "reasoning": reasoning,
            "hook": hook_part if hook_part is not None else (seg.get("hook") or title),
            "pre_refined": True,
        }
        if reasoning:
            out_seg["virality_explanation"] = reasoning
        if core_part is not None:
            out_seg["core"] = core_part
        if payoff_part is not None:
            out_seg["payoff"] = payoff_part
        if slices is not None:
            out_seg["segments_to_splice"] = [[float(s), float(e)] for s, e in slices]
        if broll_items:
            out_seg["broll_items"] = broll_items
        if isinstance(seg.get("keywords"), list):
            out_seg["keywords"] = list(seg["keywords"])
        if seg.get("text"):
            out_seg["text"] = str(seg["text"])

        normalized.append(out_seg)

    payload = {"segments": normalized}
    txt_path = proj_dir / "viral_segments.txt"
    json_path = proj_dir / "viral_segments.json"
    _atomic_write_json(txt_path, payload)
    _atomic_write_json(json_path, payload)

    return {
        "status": "saved",
        "project_name": proj_dir.name,
        "mode": mode,
        "count": len(normalized),
        "files": [str(txt_path.resolve()), str(json_path.resolve())],
        "segments": normalized,
    }
