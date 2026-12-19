import os
import re
import json
import math
import shutil
import statistics
import tempfile
import subprocess
import concurrent.futures
from typing import List, Dict, Tuple, Optional, Any
try:
    from scripts import virality_rubric
except ImportError:
    try:
        import virality_rubric
    except ImportError:
        virality_rubric = None

MAX_CORE_SLICES = 5

_SENTENCE_END_RE = re.compile(r'[.!?…]+["\'\)\]]*$')
_CLAUSE_END_RE = re.compile(r'[,;:]+["\'\)\]]*$')
_FILLER_START_WORDS = {"um", "uh", "er", "eh", "hmm", "anu"}
_DANGLING_PRONOUNS = {
    "it", "this", "that", "these", "those", "he", "she", "they", "them",
    "itu", "ini", "dia", "mereka", "tersebut",
}
_DANGLING_PHRASES = ("hal tersebut",)


def extract_words_from_transcript(transcript_data: Any) -> List[Dict[str, Any]]:
    """
    Extracts flat word list with start, end, word from transcript data dict or list.
    """
    words = []
    if isinstance(transcript_data, dict):
        segments = transcript_data.get("segments", [])
    elif isinstance(transcript_data, list):
        segments = transcript_data
    else:
        return words

    for seg in segments:
        seg_words = seg.get("words")
        if seg_words and isinstance(seg_words, list):
            for w in seg_words:
                text = str(w.get("word") or "").strip()
                start = w.get("start")
                end = w.get("end")
                if text and start is not None and end is not None:
                    words.append({
                        "word": text,
                        "start": float(start),
                        "end": float(end),
                        "score": float(w.get("score", 1.0) or 1.0)
                    })
        else:
            # Fallback if words not present in segment
            text = str(seg.get("text") or "").strip()
            start = seg.get("start")
            end = seg.get("end")
            if text and start is not None and end is not None:
                words.append({
                    "word": text,
                    "start": float(start),
                    "end": float(end),
                    "score": 1.0
                })
    return words

def _is_sentence_end(text: str) -> bool:
    return bool(_SENTENCE_END_RE.search(str(text or "").strip()))


def _is_clause_end(text: str) -> bool:
    return bool(_CLAUSE_END_RE.search(str(text or "").strip()))


def _word_snap_tier(
    ordered_words: List[Dict[str, Any]],
    idx: int,
    is_start: bool,
    pause_threshold: float,
    sentence_pause_threshold: float,
) -> int:
    """
    Assigns boundary preference tier (lower is better):
      0 = sentence boundary or major pause (>= sentence_pause_threshold)
      1 = clause boundary or natural pause (>= pause_threshold)
      2 = fallback plain word boundary
    """
    w = ordered_words[idx]
    if is_start:
        if idx == 0:
            return 0
        prev_w = ordered_words[idx - 1]
        gap = float(w["start"]) - float(prev_w["end"])
        prev_text = str(prev_w.get("word") or "")
        if _is_sentence_end(prev_text) or gap >= sentence_pause_threshold:
            return 0
        if _is_clause_end(prev_text) or gap >= pause_threshold:
            return 1
        return 2
    else:
        if idx == len(ordered_words) - 1:
            return 0
        next_w = ordered_words[idx + 1]
        gap = float(next_w["start"]) - float(w["end"])
        curr_text = str(w.get("word") or "")
        if _is_sentence_end(curr_text) or gap >= sentence_pause_threshold:
            return 0
        if _is_clause_end(curr_text) or gap >= pause_threshold:
            return 1
        return 2


def snap_time_to_word_boundary(
    timestamp: float,
    words: List[Dict[str, Any]],
    is_start: bool,
    window: float = 3.0,
    margin: float = 0.05,
    pause_threshold: float = 0.35,
    sentence_pause_threshold: float = 0.7,
    prefer_sentence_boundary: bool = True,
) -> float:
    """
    Snaps timestamp to a word boundary within a search window.
    When prefer_sentence_boundary is True, prioritizes sentence/major-pause
    boundaries (tier 0), then clause/natural-pause boundaries (tier 1), before
    falling back to the nearest word (tier 2).
    For start: snaps to word start minus safety margin.
    For end: snaps to word end plus safety margin.
    """
    if not words:
        return max(0.0, float(timestamp))

    ordered = sorted(
        (w for w in words if w.get("start") is not None and w.get("end") is not None),
        key=lambda w: (float(w["start"]), float(w["end"])),
    )
    if not ordered:
        return max(0.0, float(timestamp))

    target = float(timestamp)
    candidates = []
    for idx, w in enumerate(ordered):
        ref_time = float(w["start"]) if is_start else float(w["end"])
        diff = abs(ref_time - target)
        if diff <= window:
            tier = (
                _word_snap_tier(ordered, idx, is_start, pause_threshold, sentence_pause_threshold)
                if prefer_sentence_boundary
                else 0
            )
            candidates.append((tier, diff, ref_time))

    if not candidates:
        return max(0.0, target)

    candidates.sort(key=lambda x: (x[0], x[1]))
    best_time = candidates[0][2]

    if is_start:
        return max(0.0, round(best_time - margin, 3))
    else:
        return max(0.0, round(best_time + margin, 3))


def snap_segment_boundaries(
    start_time: float,
    end_time: float,
    words: List[Dict[str, Any]],
    margin: float = 0.05,
    min_duration: float = 1.0,
    window: float = 3.0,
    pause_threshold: float = 0.35,
    sentence_pause_threshold: float = 0.7,
    prefer_sentence_boundary: bool = True,
) -> Tuple[float, float]:
    """
    Snaps both start and end times to word boundaries (preferring sentence/clause
    boundaries when enabled) while preserving minimum duration.
    """
    snapped_start = snap_time_to_word_boundary(
        start_time,
        words,
        is_start=True,
        window=window,
        margin=margin,
        pause_threshold=pause_threshold,
        sentence_pause_threshold=sentence_pause_threshold,
        prefer_sentence_boundary=prefer_sentence_boundary,
    )
    snapped_end = snap_time_to_word_boundary(
        end_time,
        words,
        is_start=False,
        window=window,
        margin=margin,
        pause_threshold=pause_threshold,
        sentence_pause_threshold=sentence_pause_threshold,
        prefer_sentence_boundary=prefer_sentence_boundary,
    )

    if snapped_end < snapped_start + min_duration or snapped_end <= snapped_start:
        ordered = sorted(
            (w for w in (words or []) if w.get("start") is not None and w.get("end") is not None),
            key=lambda w: (float(w["start"]), float(w["end"])),
        )
        valid_end_candidates = []
        target_end = float(end_time)
        for idx, w in enumerate(ordered):
            ref_time = float(w["end"])
            diff = abs(ref_time - target_end)
            cand_end = max(0.0, round(ref_time + margin, 3))
            if diff <= window and cand_end >= snapped_start + min_duration and cand_end > snapped_start:
                tier = (
                    _word_snap_tier(ordered, idx, False, pause_threshold, sentence_pause_threshold)
                    if prefer_sentence_boundary
                    else 0
                )
                valid_end_candidates.append((tier, diff, cand_end))

        if valid_end_candidates:
            valid_end_candidates.sort(key=lambda x: (x[0], x[1]))
            snapped_end = valid_end_candidates[0][2]
        else:
            snapped_end = max(snapped_start + min_duration, target_end)

    return snapped_start, snapped_end


def _subtract_occupied_ranges(
    start: float,
    end: float,
    occupied: List[Tuple[float, float]],
) -> List[Tuple[float, float]]:
    """Subtracts sorted disjoint occupied intervals from [start, end]."""
    remaining = [(start, end)]
    for occ_s, occ_e in occupied:
        next_remaining = []
        for r_s, r_e in remaining:
            if occ_e <= r_s or occ_s >= r_e:
                next_remaining.append((r_s, r_e))
            else:
                if occ_s > r_s:
                    next_remaining.append((r_s, occ_s))
                if occ_e < r_e:
                    next_remaining.append((occ_e, r_e))
        remaining = next_remaining
        if not remaining:
            break
    return remaining


def _add_occupied_range(
    occupied: List[Tuple[float, float]],
    start: float,
    end: float,
) -> List[Tuple[float, float]]:
    """Inserts [start, end] into sorted disjoint occupied intervals."""
    merged: List[Tuple[float, float]] = []
    inserted = False
    for occ_s, occ_e in occupied:
        if not inserted and end < occ_s - 1e-6:
            merged.append((start, end))
            inserted = True
        if occ_e < start - 1e-6 or (inserted and occ_s > merged[-1][1] + 1e-6):
            merged.append((occ_s, occ_e))
        else:
            if not inserted:
                start = min(start, occ_s)
                end = max(end, occ_e)
            else:
                merged[-1] = (min(merged[-1][0], occ_s), max(merged[-1][1], occ_e))
    if not inserted:
        merged.append((start, end))
    return merged


def _snap_trimmed_end_inward(
    slice_start: float,
    target_end: float,
    words: List[Dict[str, Any]],
    window: float,
    min_end: float,
    margin: float = 0.05,
) -> Optional[float]:
    ordered = sorted(
        (w for w in words if w.get("start") is not None and w.get("end") is not None),
        key=lambda w: (float(w["start"]), float(w["end"])),
    )
    candidates = []
    for idx, w in enumerate(ordered):
        cand_end = max(0.0, round(float(w["end"]) + margin, 3))
        if min_end <= cand_end <= target_end and (target_end - cand_end) <= window and cand_end > slice_start:
            tier = _word_snap_tier(ordered, idx, False, 0.35, 0.7)
            candidates.append((tier, target_end - cand_end, cand_end))
    if not candidates:
        return None
    candidates.sort(key=lambda x: (x[0], x[1]))
    return candidates[0][2]


def normalize_splice_intervals(
    intervals: List[Tuple[float, float]],
    min_duration: float = 15.0,
    max_duration: float = 90.0,
    merge_gap: float = 0.02,
    min_slice_duration: float = 0.3,
    max_media_end: Optional[float] = None,
    words: Optional[List[Dict[str, Any]]] = None,
) -> List[Tuple[float, float]]:
    """
    Normalizes splice intervals in narrative beat order:
    - Clamps bounds to [0.0, max_media_end] and drops invalid intervals.
    - Merges adjacent/touching/snap_margin overlaps against the previous slice.
    - Subtracts already-covered ranges on non-adjacent overlaps (e.g. cold-open hooks)
      so no audio/video frame is duplicated.
    - Enforces total spliced duration within [min_duration, max_duration].
    """
    if not intervals:
        return []

    clamped: List[Tuple[float, float]] = []
    for item in intervals:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        raw_s, raw_e = item
        if isinstance(raw_s, bool) or isinstance(raw_e, bool):
            continue
        try:
            s_val = float(raw_s)
            e_val = float(raw_e)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(s_val) and math.isfinite(e_val)):
            continue
        s = max(0.0, s_val)
        e = e_val
        if max_media_end is not None and math.isfinite(float(max_media_end)):
            e = min(float(max_media_end), e)
        if e > s:
            clamped.append((round(s, 3), round(e, 3)))

    if not clamped:
        return []

    result: List[Tuple[float, float]] = []
    occupied: List[Tuple[float, float]] = []

    for s, e in clamped:
        if result and result[-1][0] <= s <= result[-1][1] + merge_gap:
            prev_s, prev_e = result[-1]
            if e <= prev_e:
                continue
            remainders = _subtract_occupied_ranges(prev_e, e, occupied)
            for r_s, r_e in remainders:
                if result[-1][0] <= r_s <= result[-1][1] + merge_gap:
                    result[-1] = (result[-1][0], round(max(result[-1][1], r_e), 3))
                    occupied = _add_occupied_range(occupied, prev_e, r_e)
                elif (r_e - r_s) >= min_slice_duration:
                    result.append((round(r_s, 3), round(r_e, 3)))
                    occupied = _add_occupied_range(occupied, r_s, r_e)
        else:
            remainders = _subtract_occupied_ranges(s, e, occupied)
            for r_s, r_e in remainders:
                is_unclipped_first = (not result) and abs(r_s - s) < 1e-6 and abs(r_e - e) < 1e-6
                if (r_e - r_s) >= min_slice_duration or is_unclipped_first:
                    result.append((round(r_s, 3), round(r_e, 3)))
                    occupied = _add_occupied_range(occupied, r_s, r_e)

    if not result:
        return []

    if max_duration is not None and max_duration > 0:
        while result:
            total = sum(e - s for s, e in result)
            if total <= max_duration + 1e-6:
                break
            excess = total - float(max_duration)
            last_s, last_e = result[-1]
            last_dur = last_e - last_s
            remaining_dur = last_dur - excess
            if remaining_dur < min_slice_duration and len(result) > 1:
                result.pop()
                continue
            target_end = round(last_s + max(0.0, remaining_dur), 3)
            if target_end <= last_s:
                if len(result) > 1:
                    result.pop()
                    continue
                target_end = round(last_s + float(max_duration), 3)
            if words:
                snap_win = min(2.0, max(0.0, (target_end - last_s) - min_slice_duration))
                if snap_win > 0.05:
                    snapped_end = _snap_trimmed_end_inward(
                        last_s,
                        target_end,
                        words,
                        window=snap_win,
                        min_end=last_s + min_slice_duration,
                    )
                    if snapped_end is not None:
                        target_end = snapped_end
            result[-1] = (round(last_s, 3), round(target_end, 3))
            break

    total = sum(e - s for s, e in result)
    if min_duration is not None and min_duration > 0 and 0 < total < min_duration:
        deficit = float(min_duration) - total
        last_s, last_e = result[-1]
        upper_bound = float(max_media_end) if max_media_end is not None else None
        next_starts = [s for s, _ in result[:-1] if s >= last_e - 1e-6]
        if next_starts:
            next_limit = min(next_starts)
            upper_bound = next_limit if upper_bound is None else min(upper_bound, next_limit)

        new_end = last_e + deficit
        if upper_bound is not None:
            new_end = min(new_end, upper_bound)
        if new_end > last_e:
            result[-1] = (round(last_s, 3), round(new_end, 3))
            deficit -= (new_end - last_e)

        if deficit > 1e-3 and result[0][0] > 0.0:
            first_s, first_e = result[0]
            lower_bound = 0.0
            prev_ends = [e for _, e in result[1:] if e <= first_s + 1e-6]
            if prev_ends:
                lower_bound = max(lower_bound, max(prev_ends))
            new_start = max(lower_bound, first_s - deficit)
            if new_start < first_s:
                result[0] = (round(new_start, 3), round(first_e, 3))

    return [(round(s, 3), round(e, 3)) for s, e in result if e > s]

def _resolve_rms_curve_for_guard(
    audio_path: Optional[str],
    rms_curve: Optional[Tuple[List[float], float]],
) -> Tuple[List[float], float]:
    if rms_curve is not None:
        vals, csec = rms_curve
        return list(vals or []), float(csec or 0.1)
    if not audio_path or not os.path.exists(audio_path):
        return [], 0.1
    try:
        if os.path.getsize(audio_path) <= 1000:
            return [], 0.1
    except OSError:
        return [], 0.1
    try:
        from scripts import gaming_audio_detector
        wav_arg = audio_path if str(audio_path).lower().endswith(".wav") else None
        rms_vals, _, _ = gaming_audio_detector.extract_audio_rms_curve(
            video_path=audio_path,
            chunk_sec=0.1,
            audio_path=wav_arg,
            use_cache=False,
        )
        return list(rms_vals or []), 0.1
    except Exception:
        return [], 0.1


def _gap_has_audible_energy(
    rms_values: List[float],
    chunk_sec: float,
    cut_start: float,
    cut_end: float,
    speech_ref_rms: float,
    energy_ratio_threshold: float,
    min_abs_rms: float,
    min_burst_frames: int,
) -> bool:
    if not rms_values or chunk_sec <= 0.0 or cut_end <= cut_start:
        return False
    g0 = max(0, int(cut_start / chunk_sec))
    g1 = min(len(rms_values), int(math.ceil(cut_end / chunk_sec)))
    gap_frames = rms_values[g0:g1]
    if not gap_frames:
        return False
    thresh = max(float(min_abs_rms), float(speech_ref_rms) * float(energy_ratio_threshold))
    needed = min(max(1, int(min_burst_frames)), len(gap_frames))
    burst_count = sum(1 for v in gap_frames if float(v) >= thresh)
    return burst_count >= needed


def remove_dead_air_from_segment(
    start_time: float,
    end_time: float,
    words: List[Dict[str, Any]],
    silence_threshold: float = 0.6,
    pad: float = 0.08,
    min_slice_duration: float = 0.3,
    target_pause: float = 0.18,
    audio_path: Optional[str] = None,
    rms_curve: Optional[Tuple[List[float], float]] = None,
    energy_ratio_threshold: float = 0.18,
    min_abs_rms: float = 150.0,
    min_burst_frames: int = 2,
) -> List[Tuple[float, float]]:
    """
    Detects awkward speech pauses (> silence_threshold seconds) between consecutive words
    and compresses them to a natural target_pause (default 0.18s), optionally preserving
    gaps with audible non-speech energy (laughter, sighs, music) via RMS curve guard.
    """
    if not words or end_time <= start_time:
        return [(round(float(start_time), 3), round(float(end_time), 3))]

    seg_words = [
        w for w in words
        if float(w.get("end", 0)) >= start_time and float(w.get("start", 0)) <= end_time
    ]
    seg_words.sort(key=lambda x: x["start"])

    if len(seg_words) < 2:
        return [(round(float(start_time), 3), round(float(end_time), 3))]

    if abs(float(pad) - 0.08) > 1e-9 and abs(float(target_pause) - 0.18) <= 1e-9:
        half_pause = max(0.0, float(pad))
    else:
        half_pause = max(0.0, float(target_pause) / 2.0)

    min_split_gap = max(float(silence_threshold), 2.0 * half_pause)

    rms_values, chunk_sec = _resolve_rms_curve_for_guard(audio_path, rms_curve)
    speech_ref_rms = 0.0
    if rms_values and chunk_sec > 0.0:
        speech_frames: List[float] = []
        for w in seg_words:
            w0 = max(0, int(float(w["start"]) / chunk_sec))
            w1 = min(len(rms_values), int(math.ceil(float(w["end"]) / chunk_sec)))
            if w1 > w0:
                speech_frames.extend(float(v) for v in rms_values[w0:w1])
        if speech_frames:
            speech_ref_rms = float(statistics.median(speech_frames))
        else:
            speech_ref_rms = sum(float(v) for v in rms_values) / len(rms_values)

    slices = []
    current_slice_start = float(start_time)

    for i in range(len(seg_words) - 1):
        w_curr = seg_words[i]
        w_next = seg_words[i + 1]

        curr_end = float(w_curr["end"])
        next_start = float(w_next["start"])
        gap = next_start - curr_end

        if gap > min_split_gap:
            cut_start = round(curr_end + half_pause, 3)
            cut_end = round(next_start - half_pause, 3)
            if rms_values and _gap_has_audible_energy(
                rms_values=rms_values,
                chunk_sec=chunk_sec,
                cut_start=cut_start,
                cut_end=cut_end,
                speech_ref_rms=speech_ref_rms,
                energy_ratio_threshold=energy_ratio_threshold,
                min_abs_rms=min_abs_rms,
                min_burst_frames=min_burst_frames,
            ):
                continue

            slice_end = min(float(end_time), cut_start)
            if slice_end > current_slice_start + min_slice_duration:
                slices.append((current_slice_start, slice_end))
            current_slice_start = max(float(start_time), cut_end)

    final_end = float(end_time)
    if final_end > current_slice_start + min_slice_duration:
        slices.append((current_slice_start, final_end))
    elif not slices:
        slices.append((float(start_time), float(end_time)))

    return slices

def map_words_to_spliced_timeline(
    segments_to_splice: List[Tuple[float, float]],
    words: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Maps original word timestamps into the compressed/spliced clip timeline.
    """
    spliced_words = []
    current_offset = 0.0
    for s_start, s_end in segments_to_splice:
        slice_dur = s_end - s_start
        for w in words:
            w_s = float(w.get("start", 0.0))
            w_e = float(w.get("end", 0.0))
            if w_e > s_start and w_s < s_end:
                rel_s = max(0.0, w_s - s_start)
                rel_e = min(slice_dur, w_e - s_start)
                w_copy = dict(w)
                w_copy["start"] = round(current_offset + rel_s, 3)
                w_copy["end"] = round(current_offset + rel_e, 3)
                spliced_words.append(w_copy)
        current_offset += slice_dur
    return spliced_words

def _build_topics_json_example(include_rubric: bool = True) -> str:
    rubric_block = ""
    if include_rubric:
        rubric_block = """      "rubric": {
        "hook_strength": 9.2,
        "retention_flow": 8.8,
        "emotional_resonance": 8.5,
        "shareability": 9.0,
        "verdict": "Strong opening hook with clear payoff."
      },
"""
    return f"""{{
  "topics": [
    {{
      "title": "Short punchy title",
      "hook_title": "High-converting hook headline in ALL CAPS (strictly 3 to 6 words, e.g. 'RAHASIA BESAR INI!')",
      "rationale": "Why this story holds retention",
      "target_duration": 45.0,
      "score": 92,
{rubric_block}      "segments": {{
        "hook": {{
          "start_time": 0.0,
          "end_time": 5.0,
          "text": "Exact text of the hook"
        }},
        "core": [
          {{
            "start_time": 12.0,
            "end_time": 24.0,
            "text": "Exact text of core slice 1"
          }},
          {{
            "start_time": 30.0,
            "end_time": 42.0,
            "text": "Exact text of core slice 2 (optional chronological beat)"
          }}
        ],
        "payoff": {{
          "start_time": 50.0,
          "end_time": 60.0,
          "text": "Exact text of the payoff"
        }}
      }},
      "broll_items": [
        {{
          "trigger_phrase": "naik 85 persen",
          "start_offset": 5.0,
          "duration": 3.5,
          "template_id": "sleek_stat_badge",
          "data": {{
            "target_number": "85",
            "suffix": "%",
            "label": "Lonjakan Bisnis"
          }}
        }}
      ]
    }}
  ]
}}"""


def _is_default_prompt_template(custom_text: str) -> bool:
    """Detects whether custom_text matches the repo's default prompt.txt boilerplate."""
    default_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "prompt.txt",
    )
    if not os.path.exists(default_path):
        return False
    try:
        with open(default_path, "r", encoding="utf-8") as f:
            default_text = f.read()
    except Exception:
        return False
    return " ".join(custom_text.split()) == " ".join(default_text.split())


def _apply_prompt_placeholders(
    template: str,
    transcript_text: str,
    target_min: float,
    target_max: float,
    num_topics: int,
    themes: Optional[str],
    json_template: str,
) -> str:
    clean_themes = str(themes).strip() if themes and str(themes).strip() else ""
    if clean_themes:
        virality_instruction = (
            f"analyze the segment for potential virality and identify {num_topics} "
            f"the best narrative topics matching the themes: {clean_themes}."
        )
        context_instruction = f"Theme Focus: {clean_themes}. "
    else:
        virality_instruction = (
            f"analyze the segment for potential virality and identify {num_topics} "
            f"most viral narrative topics from the transcript"
        )
        context_instruction = ""

    replacements = {
        "{json_template}": json_template,
        "{transcript_chunk}": transcript_text,
        "{transcript_text}": transcript_text,
        "{min_duration}": str(int(target_min)),
        "{target_min}": str(int(target_min)),
        "{max_duration}": str(int(target_max)),
        "{target_max}": str(int(target_max)),
        "{amount}": str(int(num_topics)),
        "{num_topics}": str(int(num_topics)),
        "{virality_instruction}": virality_instruction,
        "{themes}": clean_themes,
        "{context_instruction}": context_instruction,
    }
    rendered = template
    for key, val in replacements.items():
        rendered = rendered.replace(key, val)
    return rendered


def build_narrative_prompt(
    transcript_text: str,
    target_min: float = 20.0,
    target_max: float = 90.0,
    num_topics: int = 3,
    prompt_file: Optional[str] = None,
    themes: Optional[str] = None,
    include_rubric: bool = True,
) -> str:
    json_example = _build_topics_json_example(include_rubric=include_rubric)
    clean_themes = str(themes).strip() if themes and str(themes).strip() else ""
    theme_block = (
        f"\nTHEME FOCUS: Prioritize standalone topics specifically matching these themes/keywords: {clean_themes}.\n"
        if clean_themes
        else ""
    )
    custom_editorial_block = ""

    if prompt_file and os.path.exists(prompt_file):
        try:
            with open(prompt_file, "r", encoding="utf-8") as f:
                custom_text = f.read().strip()
        except Exception:
            custom_text = ""

        if custom_text and not _is_default_prompt_template(custom_text):
            has_legacy_placeholders = "{json_template}" in custom_text or "{transcript_chunk}" in custom_text
            has_narrative_placeholder = "{transcript_text}" in custom_text
            if has_legacy_placeholders or has_narrative_placeholder:
                rendered = _apply_prompt_placeholders(
                    custom_text,
                    transcript_text=transcript_text,
                    target_min=target_min,
                    target_max=target_max,
                    num_topics=num_topics,
                    themes=clean_themes,
                    json_template=json_example,
                )
                if clean_themes and "{themes}" not in custom_text and "{virality_instruction}" not in custom_text:
                    rendered = f"{rendered}\n\nTHEME FOCUS: {clean_themes}"
                return rendered
            else:
                custom_editorial_block = f"\nCUSTOM EDITORIAL INSTRUCTIONS:\n{custom_text}\n"

    rubric_instruction = (
        "Score criteria to evaluate in both 'score' and 'rubric' "
        "(hook_strength, retention_flow, emotional_resonance, shareability, and verdict).\n"
        if include_rubric
        else "Provide an overall 'score' (1-100) for each topic.\n"
    )

    return f"""You are an elite short-form video editor specializing in narrative retention.
Analyze the following transcript with timestamps and extract {num_topics} standalone, high-impact topics.

Each topic MUST have a strict 3-part storytelling structure:
1. Hook (Pemantik): The opening question, bold statement, or intriguing premise that stops the scroll (approx 3-10s).
2. Core (Pembahasan Inti): An ordered list of 1 to {MAX_CORE_SLICES} chronological beat objects containing the essential explanation, story body, or argument (skipping tangents/filler while preserving chronological order).
3. Payoff (Klimaks / Penutup): The key conclusion, unexpected twist, practical takeaway, or satisfying punchline.

Target duration for the total spliced topic is between {int(target_min)}s and {int(target_max)}s.
The sub-segments may be continuous or skip boring filler/tangents.
{rubric_instruction}
STANDALONE CONTEXT & COHERENCE RULES (CRITICAL):
- NO FILLER OR FRAGMENT STARTS: Never open hook, any core slice, or payoff with filler words ("Um", "Uh", "So...", "Jadi...") or mid-sentence fragments.
- JUMP-BOUNDARY PRONOUN RESOLUTION: Never start a slice after a jump cut with an unresolved dangling pronoun or referent ("it", "this", "that", "he", "she", "they", "itu", "ini", "dia", "mereka", "hal tersebut") whose antecedent was cut; include the antecedent sentence or start at the named subject.
- COMPLETE BOUNDARIES: Every slice must start and end at complete sentence or clause boundaries.
{theme_block}{custom_editorial_block}
TRANSCRIPT:
{transcript_text}

OUTPUT FORMAT: Return VALID JSON ONLY matching this structure:
{json_example}

MOTION B-ROLL RULES (SLEEK MINIMALIST GLASS OVERLAYS):
Suggest 2 to 3 contextual sleek motion graphic overlays ("broll_items") per topic matching what is spoken (minimum 0 if no relevant moments, max 3 per topic):
- TRANSCRIPT-FIRST TIMING (CRITICAL): Always provide "trigger_phrase" containing the EXACT 2 to 4 consecutive words as spoken in the transcript where this B-roll should trigger (e.g. "naik 85 persen", "kunci sukses pertama"). This ensures millisecond-accurate audio sync!
- Duration: 3.0 to 4.0 seconds per item.
- Template Catalog:
  1. "sleek_stat_badge" (or "stat_counter") -> For numbers, percentages, financial amounts, metrics (data: {{"target_number": "85", "prefix": "+", "suffix": "%", "label": "Lonjakan Bisnis"}}).
  2. "sleek_quote_card" (or "quote_card") -> For memorable punchlines or quoted wisdom (data: {{"quote": "...", "author": "...", "title": "..."}}).
  3. "sleek_step_list" (or "point_highlight") -> For 2-3 key takeaways or steps (data: {{"headline": "...", "points": ["...", "..."]}}).
  4. "sleek_keyword_pill" (or "vox_headline_punch") -> For key insights, urgent warnings, key hooks (data: {{"tag": "KEY INSIGHT", "line_1": "...", "line_2": "...", "line_3": "...", "subtext": "..."}}).
  5. "vox_versus_split" -> Full-screen comparison of two concepts ("dulu vs sekarang", "A vs B") (data: {{"tag_a": "DULU", "title_a": "...", "desc_a": "...", "tag_b": "SEKARANG", "title_b": "...", "desc_b": "..."}}).
  6. "vox_explainer_def" -> For defining a technical term or jargon (data: {{"term": "...", "phonetic": "...", "pos": "noun", "definition": "...", "context_note": "..."}}).
  7. "vox_bar_chart" -> For comparing 2-3 quantities or data points (data: {{"chart_title": "...", "source": "...", "bars": [{{"label": "A", "value": "20%", "height": 30, "accent": false}}, {{"label": "B", "value": "80%", "height": 85, "accent": true}}]}}).
All text in data MUST be in the SAME LANGUAGE as the transcript.
"""
def chunk_transcript_text(
    transcript_text: str,
    chunk_size: int = 20000,
    overlap_size: int = 2000
) -> List[str]:
    """
    Splits long transcript text into overlapping chunks respecting word boundaries.
    """
    if not transcript_text:
        return []
    if len(transcript_text) <= chunk_size:
        return [transcript_text]

    chunks = []
    start = 0
    content_len = len(transcript_text)
    overlap = max(500, min(overlap_size, int(chunk_size * 0.1)))

    while start < content_len:
        end = min(start + chunk_size, content_len)
        if end < content_len:
            last_space = transcript_text.rfind(' ', start, end)
            if last_space != -1 and last_space > start:
                end = last_space
        chunk = transcript_text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= content_len:
            break
        next_start = max(start + 1, end - overlap)
        safe_space = transcript_text.rfind(' ', start, next_start)
        if safe_space != -1:
            start = safe_space + 1
        else:
            start = next_start
    return chunks

def query_ai_backend(
    prompt: str,
    ai_backend: str,
    api_key: Optional[str] = None,
    ai_model_name: Optional[str] = None,
    base_url: Optional[str] = None,
    timeout: Optional[float] = None,
    max_tokens: Optional[int] = None,
    max_retries: Optional[int] = None,
    response_mime_type: Optional[str] = None,
) -> str:
    """
    Safely queries chosen AI backend with exception handling and timeout guard.
    """
    from scripts import create_viral_segments
    try:
        if ai_backend == "gemini":
            kwargs = {
                "api_key": api_key,
                "model_name": ai_model_name or "gemini-2.5-flash-lite-preview-09-2025",
            }
            if timeout is not None:
                kwargs["timeout"] = timeout
            if max_tokens is not None:
                kwargs["max_tokens"] = max_tokens
            if max_retries is not None:
                kwargs["max_retries"] = max_retries
            if response_mime_type is not None:
                kwargs["response_mime_type"] = response_mime_type
            return create_viral_segments.call_gemini(prompt, **kwargs)
        elif ai_backend == "g4f":
            kwargs = {
                "model_name": ai_model_name or "gpt-4o-mini",
            }
            if timeout is not None:
                kwargs["timeout"] = timeout
            if max_retries is not None:
                kwargs["max_retries"] = max_retries
            return create_viral_segments.call_g4f(prompt, **kwargs)
        elif ai_backend == "local":
            return create_viral_segments.call_local_llm(
                prompt,
                model_name=ai_model_name
            )
        elif ai_backend == "custom":
            kwargs = {
                "base_url": base_url or "http://localhost:11434/v1",
                "api_key": api_key or "",
                "model_name": ai_model_name or "gpt-4o-mini",
                "max_tokens": max_tokens if max_tokens is not None else create_viral_segments.DEFAULT_CUSTOM_API_MAX_TOKENS,
            }
            if timeout is not None:
                kwargs["timeout"] = timeout
            if max_retries is not None:
                kwargs["max_retries"] = max_retries
            if response_mime_type is not None:
                kwargs["response_mime_type"] = response_mime_type
            return create_viral_segments.call_custom_api(prompt, **kwargs)
        else:
            print(f"[SMART-CLIPPING] Unrecognized AI backend: {ai_backend}")
            return ""
    except Exception as e:
        print(f"[SMART-CLIPPING] Error querying {ai_backend.upper()}: {e}")
        return ""

def _normalize_beat_dict(part: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(part, dict):
        return None
    try:
        start_time = max(0.0, float(part.get("start_time", 0.0)))
        end_time = float(part.get("end_time", 0.0))
    except (TypeError, ValueError):
        return None
    if end_time <= start_time:
        return None
    return {
        "start_time": start_time,
        "end_time": end_time,
        "text": str(part.get("text", "")).strip(),
    }


def _iter_core_beats(core_val: Any) -> List[Dict[str, Any]]:
    if isinstance(core_val, list):
        return [c for c in core_val if isinstance(c, dict)]
    if isinstance(core_val, dict):
        return [core_val]
    return []


def _clamp_rubric_dim(val: Any, default: float = 7.5) -> float:
    try:
        if val is None:
            return default
        return max(1.0, min(10.0, round(float(val), 1)))
    except (TypeError, ValueError):
        return default


def _normalize_parsed_rubric(raw_rubric: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw_rubric, dict):
        return None
    normalized = {
        "hook_strength": _clamp_rubric_dim(
            raw_rubric.get("hook_strength") if raw_rubric.get("hook_strength") is not None else raw_rubric.get("hook"),
            8.0,
        ),
        "retention_flow": _clamp_rubric_dim(
            raw_rubric.get("retention_flow") if raw_rubric.get("retention_flow") is not None else raw_rubric.get("retention"),
            8.0,
        ),
        "emotional_resonance": _clamp_rubric_dim(
            raw_rubric.get("emotional_resonance") if raw_rubric.get("emotional_resonance") is not None else raw_rubric.get("emotion"),
            7.5,
        ),
        "shareability": _clamp_rubric_dim(
            raw_rubric.get("shareability") if raw_rubric.get("shareability") is not None else raw_rubric.get("share"),
            7.5,
        ),
    }
    if raw_rubric.get("audio_dynamics") is not None:
        normalized["audio_dynamics"] = _clamp_rubric_dim(raw_rubric.get("audio_dynamics"), 7.5)
    verdict = str(raw_rubric.get("verdict") or "").strip()
    if verdict:
        normalized["verdict"] = verdict
    return normalized


def parse_narrative_topics(llm_response: str) -> List[Dict[str, Any]]:
    """
    Parses LLM response into normalized list of topic dictionaries.
    """
    cleaned = re.sub(r'<think>.*?</think>', '', str(llm_response), flags=re.DOTALL)
    cleaned = re.sub(r'```(?:json)?', '', cleaned)
    cleaned = cleaned.strip()

    data = None
    try:
        data = json.loads(cleaned)
    except Exception:
        match = re.search(r'\{.*"topics"\s*:\s*\[.*\]\s*\}', cleaned, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group(0))
            except Exception:
                return []
        else:
            return []

    raw_topics = data.get("topics", []) if isinstance(data, dict) else []
    valid_topics = []
    for t in raw_topics:
        if not isinstance(t, dict):
            continue
        segs = t.get("segments", {})
        if not isinstance(segs, dict):
            continue

        normalized_segs: Dict[str, Any] = {}
        for key in ["hook", "payoff"]:
            norm_part = _normalize_beat_dict(segs.get(key))
            if norm_part is not None:
                normalized_segs[key] = norm_part

        raw_core = segs.get("core")
        if isinstance(raw_core, list):
            core_list = [
                norm_c for norm_c in (_normalize_beat_dict(item) for item in raw_core)
                if norm_c is not None
            ]
            core_list.sort(key=lambda b: (b["start_time"], b["end_time"]))
            if len(core_list) > MAX_CORE_SLICES:
                core_list.sort(key=lambda b: (-(b["end_time"] - b["start_time"]), b["start_time"]))
                core_list = core_list[:MAX_CORE_SLICES]
                core_list.sort(key=lambda b: (b["start_time"], b["end_time"]))
            if core_list:
                normalized_segs["core"] = core_list
        elif isinstance(raw_core, dict):
            norm_core = _normalize_beat_dict(raw_core)
            if norm_core is not None:
                normalized_segs["core"] = norm_core

        raw_score = t.get("score") or t.get("virality_score")
        try:
            score = int(raw_score)
        except (TypeError, ValueError):
            score = 85

        raw_broll = t.get("broll_items", [])
        try:
            from scripts.broll_engine import normalize_broll_items
            normalized_broll = normalize_broll_items(raw_broll, max_items=3, min_gap=3.0)
        except Exception:
            normalized_broll = []

        if normalized_segs:
            valid_topics.append({
                "title": str(t.get("title", "Untitled Topic")),
                "hook_title": str(t.get("hook_title", "")).strip().upper() if t.get("hook_title") else None,
                "rationale": str(t.get("rationale", "")),
                "target_duration": float(t.get("target_duration", 0.0)),
                "score": score,
                "rubric": _normalize_parsed_rubric(t.get("rubric")),
                "segments": normalized_segs,
                "broll_items": normalized_broll
            })
    return valid_topics

parse_llm_topics = parse_narrative_topics

def snap_narrative_topic_segments(
    topic: Dict[str, Any],
    words: List[Dict[str, Any]],
    margin: float = 0.05
) -> Dict[str, Any]:
    """
    Snaps all sub-segments of a topic (hook, core, payoff) to word boundaries.
    Supports both single-dict and ordered list representations for 'core'.
    """
    updated_topic = json.loads(json.dumps(topic))
    segs = updated_topic.get("segments", {})

    def _snap_beat(seg: Dict[str, Any]) -> None:
        s = seg.get("start_time", 0.0)
        e = seg.get("end_time", 0.0)
        snapped_s, snapped_e = snap_segment_boundaries(s, e, words, margin=margin)
        seg["snapped_start"] = snapped_s
        seg["snapped_end"] = snapped_e
        seg["duration"] = round(snapped_e - snapped_s, 3)

    for key, val in segs.items():
        if isinstance(val, list):
            for item in val:
                if isinstance(item, dict):
                    _snap_beat(item)
        elif isinstance(val, dict):
            _snap_beat(val)

    return updated_topic


def check_splice_coherence(
    segments: Dict[str, Any],
    spliced_intervals: Optional[List[Tuple[float, float]]] = None,
    words: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """
    Lightweight coherence checker that emits warning strings for filler openings
    or dangling pronouns/referents at jump-cut boundaries without discarding clips.
    """
    warnings: List[str] = []
    if not isinstance(segments, dict):
        return warnings

    ordered_beats: List[Tuple[str, Dict[str, Any]]] = []
    if isinstance(segments.get("hook"), dict):
        ordered_beats.append(("hook", segments["hook"]))
    core_beats = sorted(
        _iter_core_beats(segments.get("core")),
        key=lambda b: (
            float(b.get("snapped_start", b.get("start_time", 0.0))),
            float(b.get("snapped_end", b.get("end_time", 0.0))),
        ),
    )
    for idx, cb in enumerate(core_beats):
        label = f"core[{idx}]" if isinstance(segments.get("core"), list) else "core"
        ordered_beats.append((label, cb))
    if isinstance(segments.get("payoff"), dict):
        ordered_beats.append(("payoff", segments["payoff"]))

    prev_end: Optional[float] = None
    prev_start: Optional[float] = None
    for idx, (label, beat) in enumerate(ordered_beats):
        b_start = float(beat.get("snapped_start", beat.get("start_time", 0.0)))
        b_end = float(beat.get("snapped_end", beat.get("end_time", 0.0)))
        text = str(beat.get("text") or "").strip()
        if not text and words:
            slice_words = [
                str(w.get("word") or "").strip()
                for w in words
                if w.get("start") is not None
                and w.get("end") is not None
                and float(w["end"]) > b_start
                and float(w["start"]) < b_end
            ]
            text = " ".join(slice_words).strip()

        tokens = [tok.strip(".,!?;:\"'()[]{}").lower() for tok in text.split() if tok.strip()]
        if tokens:
            if tokens[0] in _FILLER_START_WORDS:
                warnings.append(f"Beat '{label}' starts with filler word '{tokens[0]}'")
            is_jump = idx > 0 and prev_end is not None and (b_start > prev_end + 0.05 or (prev_start is not None and b_end <= prev_start))
            if is_jump:
                first_two = " ".join(tokens[:2])
                if first_two in _DANGLING_PHRASES:
                    warnings.append(f"Jump boundary at '{label}' starts with unresolved referent '{first_two}'")
                elif tokens[0] in _DANGLING_PRONOUNS:
                    warnings.append(f"Jump boundary at '{label}' starts with dangling pronoun '{tokens[0]}'")

        prev_start = b_start
        prev_end = b_end

    return warnings

def parse_volumedetect_output(stderr_text: str) -> Tuple[float, float]:
    """
    Parses FFmpeg volumedetect filter output for mean_volume and max_volume.
    Returns (mean_volume_db, max_volume_db).
    """
    import re
    mean_match = re.search(r'mean_volume:\s*(-?[\d.]+)\s*dB', stderr_text)
    max_match = re.search(r'max_volume:\s*(-?[\d.]+)\s*dB', stderr_text)

    mean_vol = float(mean_match.group(1)) if mean_match else -30.0
    max_vol = float(max_match.group(1)) if max_match else 0.0
    return mean_vol, max_vol

def compute_audio_energy_score(video_path: str, start: float, end: float) -> float:
    """
    Measures audio loudness and dynamic contrast of a segment via FFmpeg volumedetect.
    Returns a normalized energy score between 40.0 and 100.0.
    """
    if not os.path.exists(video_path) or end <= start:
        return 75.0

    cmd = [
        "ffmpeg", "-hide_banner",
        "-ss", f"{float(start):.3f}",
        "-to", f"{float(end):.3f}",
        "-i", video_path,
        "-vn",
        "-af", "volumedetect",
        "-f", "null",
        "-"
    ]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
        mean_vol, max_vol = parse_volumedetect_output(proc.stderr)
    except Exception:
        return 75.0

    dyn_range = max(0.0, max_vol - mean_vol)
    loudness_factor = max(0.0, min(1.0, (mean_vol + 35.0) / 20.0))
    dynamic_factor = max(0.0, min(1.0, (dyn_range - 5.0) / 15.0))

    raw_energy = (0.5 * loudness_factor + 0.5 * dynamic_factor)
    energy_score = 40.0 + (raw_energy * 60.0)
    return round(energy_score, 1)

def compute_hybrid_virality_score(
    text_score: int,
    audio_energy_score: float,
    weight_text: float = 0.7,
    weight_audio: float = 0.3
) -> int:
    """
    Combines LLM narrative score with audio energy/dynamics score.
    """
    combined = (float(text_score) * weight_text) + (float(audio_energy_score) * weight_audio)
    return max(1, min(100, int(round(combined))))

def extract_audio_for_transcription(video_path: str, output_wav: str) -> str:
    """
    Extracts 16kHz 16-bit mono PCM audio from video for fast, accurate speech transcription.
    """
    if os.path.exists(output_wav) and os.path.getsize(output_wav) > 1000:
        return output_wav

    out_dir = os.path.dirname(os.path.abspath(output_wav))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    cmd = [
        "ffmpeg", "-y",
        "-i", video_path,
        "-vn",
        "-acodec", "pcm_s16le",
        "-ar", "16000",
        "-ac", "1",
        output_wav
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return output_wav

def _build_video_codec_args(
    video_codec: Optional[str] = None,
    preset: Optional[str] = None,
    include_pix_fmt: bool = False,
) -> List[str]:
    if video_codec == "h264_nvenc":
        args = [
            "-c:v", "h264_nvenc",
            "-preset", preset or "p1",
            "-b:v", "5M",
        ]
    else:
        args = [
            "-c:v", video_codec or "libx264",
            "-preset", preset or "fast",
            "-crf", "18",
        ]
    if include_pix_fmt:
        args.extend(["-pix_fmt", "yuv420p"])
    return args


def probe_media_stream_info(video_path: str) -> Dict[str, Any]:
    """
    Probes stream metadata (has_audio, width, height, sar) using ffprobe.
    Falls back safely to has_audio=True when file is missing/dummy or ffprobe is mocked.
    """
    info: Dict[str, Any] = {
        "has_audio": True,
        "width": None,
        "height": None,
        "sar": None,
    }
    if not video_path or not os.path.exists(video_path):
        return info
    try:
        if os.path.getsize(video_path) <= 0:
            return info
    except OSError:
        return info

    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "stream=codec_type,width,height,sample_aspect_ratio",
        "-of", "json",
        video_path,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except Exception:
        return info

    if getattr(proc, "returncode", None) != 0:
        return info

    stdout = getattr(proc, "stdout", None)
    if not isinstance(stdout, str) or not stdout.strip():
        return info

    try:
        data = json.loads(stdout)
    except Exception:
        return info

    streams = data.get("streams") if isinstance(data, dict) else None
    if not isinstance(streams, list) or not streams:
        return info

    info["has_audio"] = any(
        isinstance(s, dict) and s.get("codec_type") == "audio"
        for s in streams
    )
    for s in streams:
        if not isinstance(s, dict) or s.get("codec_type") != "video":
            continue
        w = s.get("width")
        h = s.get("height")
        sar = s.get("sample_aspect_ratio")
        if isinstance(w, int) and w > 0:
            info["width"] = w
        if isinstance(h, int) and h > 0:
            info["height"] = h
        if isinstance(sar, str) and sar.strip() and sar not in ("0:1", "N/A"):
            info["sar"] = sar.strip()
        break

    return info


def build_ffmpeg_cut_command(
    video_path: str,
    start: float,
    end: float,
    output_path: str,
    video_codec: Optional[str] = None,
    preset: Optional[str] = None,
    has_audio: bool = True,
) -> List[str]:
    """
    Builds FFmpeg command to cut a segment accurately with re-encoding to avoid keyframe offset.
    """
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{float(start):.3f}",
        "-to", f"{float(end):.3f}",
        "-i", video_path,
    ]
    cmd.extend(_build_video_codec_args(video_codec=video_codec, preset=preset, include_pix_fmt=False))
    if has_audio:
        cmd.extend([
            "-c:a", "aac",
            "-b:a", "192k",
        ])
    else:
        cmd.append("-an")
    cmd.extend([
        "-avoid_negative_ts", "make_zero",
        output_path,
    ])
    return cmd


def _compute_jl_offsets(
    valid_segs: List[Tuple[float, float]],
    has_audio: bool,
    j_cut_sec: float,
    l_cut_sec: float,
    media_duration: Optional[float],
) -> Tuple[List[float], List[float]]:
    n = len(valid_segs)
    eff_js = [0.0] * n
    eff_ls = [0.0] * n
    if not has_audio or n <= 1:
        return eff_js, eff_ls

    j_req = max(0.0, float(j_cut_sec or 0.0))
    l_req = max(0.0, float(l_cut_sec or 0.0))
    durations = [e - s for s, e in valid_segs]

    for i, (s_i, e_i) in enumerate(valid_segs):
        l_i = durations[i]
        if j_req > 0.0 and i > 0:
            _, prev_e = valid_segs[i - 1]
            l_prev = durations[i - 1]
            max_j = min(j_req, s_i, l_i * 0.25, l_prev * 0.25)
            if s_i >= prev_e:
                max_j = min(max_j, s_i - prev_e)
            eff_j = round(max(0.0, max_j), 3)
            if eff_j >= 0.02:
                eff_js[i] = eff_j

        if l_req > 0.0 and i < n - 1:
            next_s, _ = valid_segs[i + 1]
            l_next = durations[i + 1]
            max_l = min(l_req, l_i * 0.25, l_next * 0.25)
            if next_s >= e_i:
                max_l = min(max_l, next_s - e_i)
            if media_duration is not None and media_duration > 0:
                max_l = min(max_l, max(0.0, float(media_duration) - e_i))
            eff_l = round(max(0.0, max_l), 3)
            if eff_l >= 0.02:
                eff_ls[i] = eff_l

    return eff_js, eff_ls


def build_ffmpeg_splice_command(
    video_path: str,
    segments: List[Tuple[float, float]],
    output_path: str,
    video_codec: Optional[str] = None,
    preset: Optional[str] = None,
    has_audio: bool = True,
    audio_fade_ms: float = 20.0,
    punch_in_zoom: bool = False,
    punch_in_scale: float = 1.08,
    j_cut_sec: float = 0.0,
    l_cut_sec: float = 0.0,
    video_width: Optional[int] = None,
    video_height: Optional[int] = None,
    video_sar: Optional[str] = None,
    slice_index_offset: int = 0,
    filter_script_path: Optional[str] = None,
    media_duration: Optional[float] = None,
) -> List[str]:
    """
    Builds a single-pass FFmpeg filter_complex command to splice multiple segments
    with optional micro audio fades, alternating punch-in zoom, and J/L audio cuts
    while preserving exact sum(e - s) output duration.
    """
    valid_segs = [(float(s), float(e)) for s, e in segments if float(e) > float(s)]
    if not valid_segs:
        raise ValueError("All segments have zero or invalid duration.")

    n = len(valid_segs)
    durations = [e - s for s, e in valid_segs]
    total_dur = sum(durations)

    t_starts: List[float] = []
    acc = 0.0
    for d in durations:
        t_starts.append(acc)
        acc += d

    eff_js, eff_ls = _compute_jl_offsets(valid_segs, has_audio, j_cut_sec, l_cut_sec, media_duration)
    use_jl_mix = has_audio and any(ej > 0.0 or el > 0.0 for ej, el in zip(eff_js, eff_ls))

    fade_ms = max(0.0, float(audio_fade_ms or 0.0))
    z = max(1.0, min(1.35, float(punch_in_scale or 1.08)))
    sar_expr = (video_sar or "1:1").replace(":", "/")
    has_dims = bool(video_width and video_height and int(video_width) > 0 and int(video_height) > 0)

    cmd: List[str] = ["ffmpeg", "-y"]
    filter_parts: List[str] = []

    for i, (s_i, e_i) in enumerate(valid_segs):
        l_i = durations[i]
        eff_j = eff_js[i]
        eff_l = eff_ls[i]

        in_start = round(max(0.0, s_i - eff_j), 3)
        in_end = round(e_i + eff_l, 3)
        in_dur = round(max(0.001, in_end - in_start), 3)

        cmd.extend(["-ss", f"{in_start:.3f}", "-t", f"{in_dur:.3f}", "-i", video_path])

        v_start = round(max(0.0, s_i - in_start), 3)
        if v_start > 0.0:
            v_chain = f"[{i}:v]trim=start={v_start:.3f}:duration={l_i:.3f},setpts=PTS-STARTPTS"
        else:
            v_chain = f"[{i}:v]trim=duration={l_i:.3f},setpts=PTS-STARTPTS"

        if punch_in_zoom:
            is_odd = ((slice_index_offset + i) % 2) == 1
            if is_odd and z > 1.001 and has_dims:
                v_chain += (
                    f",crop=w='trunc(iw/{z:.4f}/2)*2':h='trunc(ih/{z:.4f}/2)*2'"
                    f":x='(iw-ow)/2':y='(ih-oh)/2'"
                    f",scale={int(video_width)}:{int(video_height)}:flags=lanczos"
                )
            v_chain += f",setsar={sar_expr}"

        filter_parts.append(f"{v_chain}[v{i}]")

        if has_audio:
            a_dur = in_dur
            a_chain = f"[{i}:a]atrim=duration={a_dur:.3f},asetpts=PTS-STARTPTS"
            fade_s = round(min(fade_ms / 1000.0, a_dur * 0.25), 3) if fade_ms > 0.0 else 0.0
            if fade_s >= 0.005:
                if i > 0 or eff_j > 0.0:
                    a_chain += f",afade=t=in:st=0:d={fade_s:.3f}:curve=qsin"
                if i < n - 1 or eff_l > 0.0:
                    fade_out_st = max(0.0, round(a_dur - fade_s, 3))
                    a_chain += f",afade=t=out:st={fade_out_st:.3f}:d={fade_s:.3f}:curve=qsin"

            if use_jl_mix:
                delay_ms = max(0, round((t_starts[i] - eff_j) * 1000.0))
                if delay_ms > 0:
                    a_chain += f",adelay={delay_ms}:all=1"

            filter_parts.append(f"{a_chain}[a{i}]")

    if not has_audio:
        v_inputs = "".join(f"[v{i}]" for i in range(n))
        filter_parts.append(f"{v_inputs}concat=n={n}:v=1:a=0[outv]")
    elif use_jl_mix:
        v_inputs = "".join(f"[v{i}]" for i in range(n))
        a_inputs = "".join(f"[a{i}]" for i in range(n))
        filter_parts.append(f"{v_inputs}concat=n={n}:v=1:a=0[outv]")
        filter_parts.append(
            f"{a_inputs}amix=inputs={n}:duration=longest:normalize=0"
            f",atrim=duration={total_dur:.3f},asetpts=PTS-STARTPTS[outa]"
        )
    else:
        av_inputs = "".join(f"[v{i}][a{i}]" for i in range(n))
        filter_parts.append(f"{av_inputs}concat=n={n}:v=1:a=1[outv][outa]")

    filter_complex_str = ";".join(filter_parts)
    if filter_script_path:
        script_dir = os.path.dirname(os.path.abspath(filter_script_path))
        if script_dir:
            os.makedirs(script_dir, exist_ok=True)
        with open(filter_script_path, "w", encoding="utf-8") as f:
            f.write(filter_complex_str)
        cmd.extend(["-filter_complex_script", filter_script_path])
    else:
        cmd.extend(["-filter_complex", filter_complex_str])

    cmd.extend(["-map", "[outv]"])
    if has_audio:
        cmd.extend(["-map", "[outa]"])

    cmd.extend(_build_video_codec_args(video_codec=video_codec, preset=preset, include_pix_fmt=True))
    if has_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "192k"])
    else:
        cmd.append("-an")

    cmd.extend(["-movflags", "+faststart", output_path])
    return cmd


def splice_topic_segments(
    video_path: str,
    segments: List[Tuple[float, float]],
    output_path: str,
    temp_dir: Optional[str] = None,
    video_codec: Optional[str] = None,
    preset: Optional[str] = None,
    audio_fade_ms: float = 20.0,
    punch_in_zoom: bool = False,
    punch_in_scale: float = 1.08,
    j_cut_sec: float = 0.0,
    l_cut_sec: float = 0.0,
    has_audio: Optional[bool] = None,
    max_slices_per_pass: int = 20,
) -> str:
    """
    Extracts sub-segments and splices them into one video file.
    If single segment, cuts directly to output_path.
    If multiple segments, executes a single-pass FFmpeg filter_complex graph
    (with chunked fallback for very high slice counts and script fallback for long commands).
    """
    if not segments:
        raise ValueError("No segments provided for splicing.")

    out_dir = os.path.dirname(os.path.abspath(output_path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    valid_segs = [(float(s), float(e)) for s, e in segments if float(e) > float(s)]
    if not valid_segs:
        raise ValueError("All segments have zero or invalid duration.")

    stream_info: Optional[Dict[str, Any]] = None
    if has_audio is None or (punch_in_zoom and len(valid_segs) > 1):
        stream_info = probe_media_stream_info(video_path)

    resolved_has_audio = bool(has_audio) if has_audio is not None else bool(stream_info["has_audio"])

    if len(valid_segs) == 1:
        s, e = valid_segs[0]
        cmd = build_ffmpeg_cut_command(
            video_path,
            s,
            e,
            output_path,
            video_codec=video_codec,
            preset=preset,
            has_audio=resolved_has_audio,
        )
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return output_path

    video_width = stream_info.get("width") if stream_info else None
    video_height = stream_info.get("height") if stream_info else None
    video_sar = stream_info.get("sar") if stream_info else None

    chunk_limit = max(2, int(max_slices_per_pass or 20))

    created_temp_files: List[str] = []
    cleanup_temp_dir = False
    work_temp_dir = temp_dir

    def _ensure_temp_dir() -> str:
        nonlocal work_temp_dir, cleanup_temp_dir
        if not work_temp_dir:
            work_temp_dir = tempfile.mkdtemp(prefix="temp_splice_", dir=out_dir or ".")
            cleanup_temp_dir = True
        else:
            os.makedirs(work_temp_dir, exist_ok=True)
        return work_temp_dir

    def _run_splice_cmd(
        chunk_segs: List[Tuple[float, float]],
        chunk_out: str,
        slice_offset: int,
        script_name: str,
    ) -> None:
        cmd = build_ffmpeg_splice_command(
            video_path=video_path,
            segments=chunk_segs,
            output_path=chunk_out,
            video_codec=video_codec,
            preset=preset,
            has_audio=resolved_has_audio,
            audio_fade_ms=audio_fade_ms,
            punch_in_zoom=punch_in_zoom,
            punch_in_scale=punch_in_scale,
            j_cut_sec=j_cut_sec,
            l_cut_sec=l_cut_sec,
            video_width=video_width,
            video_height=video_height,
            video_sar=video_sar,
            slice_index_offset=slice_offset,
        )
        est_cmd_len = sum(len(str(arg)) + 1 for arg in cmd)
        if est_cmd_len > 24000:
            tdir = _ensure_temp_dir()
            script_path = os.path.join(tdir, script_name)
            created_temp_files.append(script_path)
            cmd = build_ffmpeg_splice_command(
                video_path=video_path,
                segments=chunk_segs,
                output_path=chunk_out,
                video_codec=video_codec,
                preset=preset,
                has_audio=resolved_has_audio,
                audio_fade_ms=audio_fade_ms,
                punch_in_zoom=punch_in_zoom,
                punch_in_scale=punch_in_scale,
                j_cut_sec=j_cut_sec,
                l_cut_sec=l_cut_sec,
                video_width=video_width,
                video_height=video_height,
                video_sar=video_sar,
                slice_index_offset=slice_offset,
                filter_script_path=script_path,
            )
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    try:
        if len(valid_segs) <= chunk_limit:
            _run_splice_cmd(valid_segs, output_path, 0, "splice_filter.ffscript")
        else:
            tdir = _ensure_temp_dir()
            chunk_files: List[str] = []
            for chunk_idx, start_idx in enumerate(range(0, len(valid_segs), chunk_limit)):
                chunk_segs = valid_segs[start_idx : start_idx + chunk_limit]
                chunk_path = os.path.join(tdir, f"chunk_{chunk_idx:03d}.mp4")
                created_temp_files.append(chunk_path)
                _run_splice_cmd(
                    chunk_segs,
                    chunk_path,
                    start_idx,
                    f"splice_filter_{chunk_idx:03d}.ffscript",
                )
                chunk_files.append(chunk_path)

            concat_list_path = os.path.join(tdir, "concat_list.txt")
            created_temp_files.append(concat_list_path)
            with open(concat_list_path, "w", encoding="utf-8") as f:
                for p in chunk_files:
                    f.write(f"file '{os.path.abspath(p)}'\n")

            concat_cmd = [
                "ffmpeg", "-y",
                "-f", "concat",
                "-safe", "0",
                "-i", concat_list_path,
                "-c", "copy",
                output_path,
            ]
            subprocess.run(concat_cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    finally:
        for fpath in created_temp_files:
            if os.path.exists(fpath):
                try:
                    os.remove(fpath)
                except OSError:
                    pass
        if cleanup_temp_dir and work_temp_dir and os.path.exists(work_temp_dir):
            shutil.rmtree(work_temp_dir, ignore_errors=True)

    return output_path

def _topic_anchor_start(topic: Dict[str, Any]) -> float:
    segs = topic.get("segments", {})
    if isinstance(segs.get("hook"), dict):
        return float(segs["hook"].get("start_time", 0.0) or 0.0)
    core_beats = _iter_core_beats(segs.get("core"))
    if core_beats:
        return float(core_beats[0].get("start_time", 0.0) or 0.0)
    if isinstance(segs.get("payoff"), dict):
        return float(segs["payoff"].get("start_time", 0.0) or 0.0)
    return 0.0


def run_smart_clipping_pipeline(
    project_folder: str,
    min_duration: float = 15.0,
    max_duration: float = 90.0,
    mode: str = "splice",
    snap_margin: float = 0.05,
    remove_dead_air: bool = True,
    silence_threshold: float = 0.6,
    ai_backend: str = "gemini",
    api_key: Optional[str] = None,
    ai_model_name: Optional[str] = None,
    base_url: Optional[str] = None,
    num_segments: int = 3,
    chunk_size_arg: Optional[Any] = None,
    prompt_file_arg: Optional[str] = None,
    render_clips: bool = False,
    viral_mode: bool = True,
    themes: Optional[str] = None,
    target_pause: float = 0.18,
    audio_energy_guard: bool = True,
    audio_path: Optional[str] = None,
    audio_fade_ms: float = 20.0,
    punch_in_zoom: bool = False,
    punch_in_scale: float = 1.08,
    j_cut_sec: float = 0.0,
    l_cut_sec: float = 0.0,
) -> Dict[str, Any]:
    """
    End-to-end automated smart clipping pipeline:
    1. Loads word transcript from input.json.
    2. Generates narrative context prompt and queries LLM.
    3. Extracts and snaps narrative topics (Hook, Core, Payoff) to word boundaries.
    4. Normalizes splice intervals and optionally splices segments with FFmpeg.
    5. Returns formatted viral_segments dictionary.
    """
    from scripts import create_viral_segments

    effective_themes = str(themes).strip() if (not viral_mode and themes and str(themes).strip()) else None

    input_video = os.path.join(project_folder, "input.mp4")
    if not os.path.exists(input_video):
        alt_video = os.path.join(project_folder, "input_video.mp4")
        if os.path.exists(alt_video):
            input_video = alt_video

    # Load word transcript
    input_json_path = os.path.join(project_folder, "input.json")
    transcript_data = {}
    if os.path.exists(input_json_path):
        with open(input_json_path, "r", encoding="utf-8") as f:
            transcript_data = json.load(f)

    words = extract_words_from_transcript(transcript_data)

    # Build transcript text for LLM
    transcript_segments = create_viral_segments.load_transcript(project_folder)
    transcript_text = create_viral_segments.preprocess_transcript_for_ai(transcript_segments)

    media_end_candidates: List[float] = []
    if words:
        media_end_candidates.extend(
            float(w["end"]) for w in words if w.get("end") is not None
        )
    if isinstance(transcript_segments, list):
        media_end_candidates.extend(
            float(seg["end"])
            for seg in transcript_segments
            if isinstance(seg, dict) and seg.get("end") is not None
        )
    max_media_end = max(media_end_candidates) if media_end_candidates else None

    effective_chunk_size = int(chunk_size_arg) if chunk_size_arg and int(chunk_size_arg) > 0 else 20000
    chunks = chunk_transcript_text(transcript_text, chunk_size=effective_chunk_size)
    if not chunks:
        chunks = [transcript_text]

    print(f"[SMART-CLIPPING] Analyzing narrative context using {ai_backend.upper()} ({len(chunks)} chunk(s), chunk_size: {effective_chunk_size})...")

    topics_per_chunk = max(1, int(math.ceil(num_segments / len(chunks)))) if len(chunks) > 1 else num_segments
    all_extracted_topics = []

    def _process_narrative_chunk(chunk_idx: int, chunk: str) -> Tuple[int, List[Dict[str, Any]]]:
        if len(chunks) > 1:
            print(f"[SMART-CLIPPING] Processing chunk {chunk_idx + 1}/{len(chunks)}...")

        prompt = build_narrative_prompt(
            transcript_text=chunk,
            target_min=min_duration,
            target_max=max_duration,
            num_topics=topics_per_chunk,
            prompt_file=prompt_file_arg,
            themes=effective_themes,
        )
        llm_response = query_ai_backend(
            prompt=prompt,
            ai_backend=ai_backend,
            api_key=api_key,
            ai_model_name=ai_model_name,
            base_url=base_url,
            response_mime_type="application/json",
            max_retries=3,
        )
        chunk_topics = parse_narrative_topics(llm_response)
        return chunk_idx, chunk_topics or []

    if ai_backend in ("gemini", "g4f", "custom") and len(chunks) > 1:
        max_workers = min(4, len(chunks))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(_process_narrative_chunk, idx, c) for idx, c in enumerate(chunks)]
            results = [f.result() for f in concurrent.futures.as_completed(futures)]
        results.sort(key=lambda x: x[0])
        for _, topics_list in results:
            if topics_list:
                all_extracted_topics.extend(topics_list)
    else:
        for chunk_idx, chunk in enumerate(chunks):
            _, chunk_topics = _process_narrative_chunk(chunk_idx, chunk)
            if chunk_topics:
                all_extracted_topics.extend(chunk_topics)

    all_extracted_topics.sort(key=lambda t: float(t.get("score", 0) or 0), reverse=True)
    topics = []
    for t in all_extracted_topics:
        h_start = _topic_anchor_start(t)
        if not any(abs(h_start - _topic_anchor_start(u)) < 10.0 for u in topics):
            topics.append(t)
        if len(topics) >= num_segments:
            break

    if len(topics) < num_segments and len(all_extracted_topics) > len(topics):
        for t in all_extracted_topics:
            if t not in topics:
                topics.append(t)
            if len(topics) >= num_segments:
                break

    def _fallback_to_standard() -> Dict[str, Any]:
        return create_viral_segments.create(
            num_segments,
            viral_mode,
            effective_themes or "",
            min_duration,
            max_duration,
            ai_mode=ai_backend,
            api_key=api_key,
            project_folder=project_folder,
            chunk_size_arg=effective_chunk_size,
            model_name_arg=ai_model_name,
            prompt_file_arg=prompt_file_arg,
            base_url_arg=base_url,
        )

    if not topics:
        print("[SMART-CLIPPING] Warning: No narrative topics parsed from LLM response. Using segment fallbacks.")
        return _fallback_to_standard()

    clips_folder = os.path.join(project_folder, "smart_clips")
    os.makedirs(clips_folder, exist_ok=True)

    rms_curve: Optional[Tuple[List[float], float]] = None
    if remove_dead_air and words and audio_energy_guard:
        candidate_audio = None
        default_wav = os.path.join(project_folder, "audio_16k.wav")
        for cand in (audio_path, default_wav, input_video):
            if cand and os.path.exists(cand):
                try:
                    if os.path.getsize(cand) > 1000:
                        candidate_audio = cand
                        break
                except OSError:
                    continue
        if candidate_audio:
            try:
                from scripts import gaming_audio_detector
                wav_arg = candidate_audio if str(candidate_audio).lower().endswith(".wav") else None
                rms_vals, _, _ = gaming_audio_detector.extract_audio_rms_curve(
                    video_path=candidate_audio,
                    chunk_sec=0.1,
                    audio_path=wav_arg,
                    project_folder=project_folder,
                )
                if rms_vals:
                    rms_curve = (rms_vals, 0.1)
            except Exception as e:
                print(f"[SMART-CLIPPING] Warning: audio energy guard unavailable ({e}); using transcript pauses only.")

    splice_transition_opts: Dict[str, Any] = {}
    if abs(float(audio_fade_ms) - 20.0) > 1e-6:
        splice_transition_opts["audio_fade_ms"] = float(audio_fade_ms)
    if punch_in_zoom:
        splice_transition_opts["punch_in_zoom"] = True
    if abs(float(punch_in_scale) - 1.08) > 1e-6:
        splice_transition_opts["punch_in_scale"] = float(punch_in_scale)
    if float(j_cut_sec or 0.0) > 0.0:
        splice_transition_opts["j_cut_sec"] = float(j_cut_sec)
    if float(l_cut_sec or 0.0) > 0.0:
        splice_transition_opts["l_cut_sec"] = float(l_cut_sec)

    viral_segments_list = []
    for idx, topic in enumerate(topics):
        snapped_topic = snap_narrative_topic_segments(topic, words, margin=snap_margin)
        segs = snapped_topic["segments"]
        hook = segs.get("hook") if isinstance(segs.get("hook"), dict) else {}
        raw_core = segs.get("core")
        core_beats = sorted(
            _iter_core_beats(raw_core),
            key=lambda b: (
                float(b.get("snapped_start", b.get("start_time", 0.0))),
                float(b.get("snapped_end", b.get("end_time", 0.0))),
            ),
        )
        payoff = segs.get("payoff") if isinstance(segs.get("payoff"), dict) else {}
        ordered_parts = ([hook] if hook else []) + core_beats + ([payoff] if payoff else [])

        title = snapped_topic.get("title", f"Smart_Clip_{idx+1}")
        safe_title = "".join(c for c in title if c.isalnum() or c in " _-").strip().replace(" ", "_")[:50]
        raw_subsegs: List[Tuple[float, float]] = []
        if mode == "continuous":
            part_bounds = [
                (
                    float(part.get("snapped_start", part.get("start_time", 0.0))),
                    float(part.get("snapped_end", part.get("end_time", 0.0))),
                )
                for part in ordered_parts
            ]
            valid_bounds = [(s, e) for s, e in part_bounds if e > s]
            if valid_bounds:
                raw_subsegs.append((min(s for s, _ in valid_bounds), max(e for _, e in valid_bounds)))
        else:
            for part in ordered_parts:
                s = float(part.get("snapped_start", part.get("start_time", 0.0)))
                e = float(part.get("snapped_end", part.get("end_time", 0.0)))
                if e > s:
                    raw_subsegs.append((s, e))

        pre_normalized_slices: List[Tuple[float, float]] = []
        for s, e in raw_subsegs:
            if remove_dead_air and words:
                slices = remove_dead_air_from_segment(
                    s,
                    e,
                    words,
                    silence_threshold=silence_threshold,
                    target_pause=target_pause,
                    rms_curve=rms_curve,
                )
                pre_normalized_slices.extend(slices)
            else:
                pre_normalized_slices.append((s, e))

        segments_to_splice = normalize_splice_intervals(
            pre_normalized_slices,
            min_duration=min_duration,
            max_duration=max_duration,
            max_media_end=max_media_end,
            words=words,
        )
        if not segments_to_splice:
            continue

        coherence_warnings = check_splice_coherence(segs, segments_to_splice, words=words)
        for warn_msg in coherence_warnings:
            print(f"[SMART-CLIPPING] Coherence warning ({title}): {warn_msg}")

        text_score = snapped_topic.get("score", 85)
        audio_energy = 75.0
        if os.path.exists(input_video) and segments_to_splice:
            hook_s, hook_e = segments_to_splice[0]
            audio_energy = compute_audio_energy_score(input_video, hook_s, hook_e)
        raw_rubric = snapped_topic.get("rubric")
        if virality_rubric and raw_rubric is not None:
            rubric_verdict = (
                raw_rubric.get("verdict")
                if isinstance(raw_rubric, dict) and raw_rubric.get("verdict")
                else None
            )
            final_score, rubric_data = virality_rubric.compute_composite_score(
                raw_rubric if isinstance(raw_rubric, dict) else {},
                audio_energy=audio_energy,
                user_verdict=rubric_verdict or snapped_topic.get("rationale"),
            )
        elif virality_rubric:
            final_score = compute_hybrid_virality_score(text_score, audio_energy)
            rubric_data = virality_rubric.normalize_rubric_dict(None, final_score)
        else:
            final_score = compute_hybrid_virality_score(text_score, audio_energy)
            rubric_data = raw_rubric
        clip_num = len(viral_segments_list) + 1
        output_filename = f"{clip_num:03d}_{final_score}_{safe_title}.mp4"
        output_clip_path = os.path.join(clips_folder, output_filename)

        if render_clips and os.path.exists(input_video) and segments_to_splice:
            print(f"[SMART-CLIPPING] Splicing topic {clip_num}/{len(topics)}: '{title}' ({len(segments_to_splice)} parts)...")
            try:
                splice_topic_segments(
                    input_video,
                    segments_to_splice,
                    output_clip_path,
                    audio_fade_ms=audio_fade_ms,
                    punch_in_zoom=punch_in_zoom,
                    punch_in_scale=punch_in_scale,
                    j_cut_sec=j_cut_sec,
                    l_cut_sec=l_cut_sec,
                )
            except Exception as e:
                print(f"[SMART-CLIPPING] Error splicing clip {clip_num}: {e}")
        earliest_start = min(s for s, e in segments_to_splice)
        latest_end = max(e for s, e in segments_to_splice)
        total_duration = sum(e - s for s, e in segments_to_splice)

        full_text = " ".join(p.get("text", "") for p in ordered_parts if p.get("text")).strip()
        raw_broll = snapped_topic.get("broll_items", [])
        try:
            from scripts.broll_engine import snap_broll_items_to_transcript
            spliced_words = map_words_to_spliced_timeline(segments_to_splice, words) if words else []
            final_broll = snap_broll_items_to_transcript(raw_broll, spliced_words) if spliced_words else raw_broll
        except Exception as e:
            print(f"[WARN] Failed to snap broll items in smart_clipping: {e}")
            final_broll = raw_broll

        try:
            from scripts.create_viral_segments import extract_hook_title_from_response
            clean_hook = extract_hook_title_from_response(snapped_topic.get("hook_title") or title or "VIRAL HOOK", fallback=title or "VIRAL HOOK")
        except Exception:
            clean_hook = str(snapped_topic.get("hook_title") or title or "VIRAL HOOK").strip().upper()

        seg_entry = {
            "title": title,
            "hook_title": clean_hook,
            "score": final_score,
            "rubric": rubric_data,
            "description": snapped_topic.get("rationale", ""),
            "filepath": output_clip_path,
            "filename": os.path.relpath(output_clip_path, project_folder),
            "start_time": earliest_start,
            "end_time": latest_end,
            "duration": round(total_duration, 3),
            "text": full_text,
            "hook": hook,
            "core": raw_core if raw_core is not None else {},
            "payoff": payoff,
            "smart_clip_path": output_clip_path,
            "broll_items": final_broll,
            "segments_to_splice": segments_to_splice,
        }
        if splice_transition_opts:
            seg_entry.update(splice_transition_opts)
        viral_segments_list.append(seg_entry)

    if not viral_segments_list:
        print("[SMART-CLIPPING] Warning: All extracted topics produced empty splice intervals. Using segment fallbacks.")
        return _fallback_to_standard()

    return {"segments": viral_segments_list}
