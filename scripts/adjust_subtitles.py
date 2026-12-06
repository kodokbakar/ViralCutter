import json
import math
import re
import os
from typing import Any, Dict, List, Optional

from scripts import subtitle_fonts

POP_TAG = "{\\fscx125\\fscy125\\t(0,100,\\fscx100\\fscy100)\\c&H0000FFFF&}"

GAMING_LAYOUT_VERTICAL_POSITIONS = {
    "split_30_70": 400,
    "split_40_60": 350,
    "floating_pip": 120,
    "blurred_bg": 180,
    "gaming_split": 400,
    "9:16_gaming_split": 400,
}


def is_shout_or_spike_word(word_data: Any) -> bool:
    if not isinstance(word_data, dict):
        return False
    if word_data.get("is_shout") or word_data.get("shout") or word_data.get("is_spike") or word_data.get("spike"):
        return True
    for z_key in ("z_score", "zscore", "audio_zscore", "audio_z"):
        val = word_data.get(z_key)
        if val is not None:
            try:
                if float(val) >= 2.0:
                    return True
            except (ValueError, TypeError):
                pass
    w_text = str(word_data.get("word", "")).strip()
    if w_text:
        try:
            from scripts.gaming_keyword_detector import match_gaming_keywords
            if len(match_gaming_keywords(w_text)) > 0:
                return True
        except Exception:
            pass
    return False

HOOK_HEADER_STYLES = {
    "yellow_box": {
        "primary": "&H0000FFFF",  # Yellow in ASS BBGGRR
        "back": "&H00000000",     # Solid Black Bounding Box
        "outline": "&H00000000",
    },
    "white_box": {
        "primary": "&H00FFFFFF",  # White
        "back": "&H00000000",     # Solid Black Bounding Box
        "outline": "&H00000000",
    },
    "neon": {
        "primary": "&H0000FF00",  # Neon Green
        "back": "&H00000000",     # Solid Black Bounding Box
        "outline": "&H00000000",
    },
}

def format_hook_title(text: str, max_line_chars: int = 24) -> str:
    """Wraps hook title into balanced lines if it exceeds width limit."""
    cleaned = str(text).strip().upper()
    if len(cleaned) <= max_line_chars or " " not in cleaned:
        return cleaned
    words = cleaned.split()
    half = len(cleaned) / 2
    cur_len = 0
    split_idx = 1
    min_dist = float("inf")
    for i, w in enumerate(words[:-1]):
        cur_len += len(w) + 1
        dist = abs(cur_len - half)
        if dist < min_dist:
            min_dist = dist
            split_idx = i + 1
    return "\\N".join([" ".join(words[:split_idx]), " ".join(words[split_idx:])])

def format_time_ass(time_seconds):
    hours = int(time_seconds // 3600)
    minutes = int((time_seconds % 3600) // 60)
    seconds = int(time_seconds % 60)
    centiseconds = int((time_seconds % 1) * 100)
    return f"{hours:01}:{minutes:02}:{seconds:02}.{centiseconds:02}"


def interpolate_word_timestamps(raw_words, seg_start=0.0, seg_end=0.0):
    """
    Interpolates missing (None/empty) timestamps for unaligned words (such as numbers/digits
    that character-level Wav2Vec2 CTC models cannot align because digits are not in vocabulary).
    Guarantees that no word (including numbers) is ever dropped from subtitles!
    """
    if not raw_words:
        return []

    words = []
    for w in raw_words:
        if isinstance(w, dict) and w.get("word"):
            words.append(dict(w))
        elif isinstance(w, str) and w.strip():
            words.append({"word": w.strip()})

    n = len(words)
    if n == 0:
        return []

    def get_valid_float(val):
        if val is None:
            return None
        try:
            return float(val)
        except (ValueError, TypeError):
            return None

    for w in words:
        w["start"] = get_valid_float(w.get("start"))
        w["end"] = get_valid_float(w.get("end"))

    i = 0
    while i < n:
        if words[i]["start"] is None or words[i]["end"] is None:
            j = i
            while j < n and (words[j]["start"] is None or words[j]["end"] is None):
                j += 1

            prev_end = seg_start
            if i > 0 and words[i - 1]["end"] is not None:
                prev_end = words[i - 1]["end"]

            next_start = max(prev_end + 0.1 * (j - i), seg_end)
            if j < n and words[j]["start"] is not None:
                next_start = words[j]["start"]

            gap = max(0.05 * (j - i), next_start - prev_end)
            step = gap / (j - i)

            for k in range(i, j):
                w_s = round(prev_end + (k - i) * step, 3)
                w_e = round(prev_end + (k - i + 1) * step, 3)
                words[k]["start"] = w_s
                words[k]["end"] = max(w_s + 0.04, w_e)

            i = j
        else:
            i += 1

    return words


def reconcile_segment_words(segment):
    """
    Ensures segment has complete words list with no missing/dropped numbers or tokens.
    """
    raw_words = segment.get('words', [])
    try:
        seg_start = float(segment.get('start', 0.0) or 0.0)
    except (ValueError, TypeError):
        seg_start = 0.0
    try:
        seg_end = float(segment.get('end', seg_start + 1.0) or (seg_start + 1.0))
    except (ValueError, TypeError):
        seg_end = seg_start + 1.0
    seg_text = str(segment.get('text', '')).strip()

    if not raw_words:
        if not seg_text:
            return []
        text_tokens = seg_text.split()
        dur = max(0.1, seg_end - seg_start)
        step = dur / len(text_tokens)
        return [{"word": tok, "start": round(seg_start + idx * step, 3), "end": round(seg_start + (idx + 1) * step, 3)} for idx, tok in enumerate(text_tokens)]

    # Interpolate any missing / None timestamps
    return interpolate_word_timestamps(raw_words, seg_start=seg_start, seg_end=seg_end)
def generate_ass_from_file(input_path, output_path, project_folder,
                           base_color, base_size, highlight_size, highlight_color,
                           words_per_block, gap_limit, mode, vertical_position, alignment,
                           font, outline_color, shadow_color, bold, italic, underline,
                            strikeout, border_style, outline_thickness, shadow_size, uppercase,
                            face_modes={}, remove_punctuation=True,
                            enable_hook_header=True, hook_header_style="yellow_box",
                            hook_font_size=22, hook_margin_v=40, hook_title=None,
                            hook_duration=None, **kwargs):
    """
    Generates a single ASS file from a JSON input.
    """

    font_entry = subtitle_fonts.resolve_font(
        font
    )
    ass_font_name = font_entry.get("ass_name") or font_entry.get("label") or font_entry["family"]

    print(
        "Subtitle font selected: "
        f"id={font_entry['id']} "
        f"family={ass_font_name!r} "
        f"style={font_entry['style']!r} "
        f"file={font_entry['filename']}",
        flush=True,
    )

    # 1. Load Timeline Data (if exists)
    # 1. Load Timeline Data (if exists)
    filename = os.path.basename(input_path)
    base_name = os.path.splitext(filename)[0]

    # Try renamed timeline first (e.g. 000_Title_timeline.json)
    # Subtitle is 000_Title_processed.json -> 000_Title_timeline.json
    renamed_timeline_name = base_name.replace("_processed", "") + "_timeline.json"
    renamed_timeline_path = os.path.join(project_folder, "final", renamed_timeline_name)

    timeline_data = None
    idx = None

    if os.path.exists(renamed_timeline_path):
        try:
             with open(renamed_timeline_path, "r") as tf:
                 timeline_data = json.load(tf)
        except: pass

    # Check for Index (outputXXX or XXX_Title)
    match_output = re.search(r"output(\d+)", filename)
    match_index = re.search(r"^(\d{3})_", filename)

    if match_output:
        idx = int(match_output.group(1))
    elif match_index:
        idx = int(match_index.group(1))

    # Fallback to temp timeline if not already loaded and idx known
    if not timeline_data and idx is not None:
         csv_timeline = os.path.join(project_folder, "final", f"temp_video_no_audio_{idx}_timeline.json")
         if os.path.exists(csv_timeline):
             try:
                 with open(csv_timeline, "r") as tf:
                     timeline_data = json.load(tf)
             except: pass

    # 2. Determine Style Overrides (Face Mode)
    # Determine static alignment (fallback)
    key = base_name
    if idx is not None:
        key = f"output{str(idx).zfill(3)}"

    current_alignment = alignment
    current_vertical_position = vertical_position

    layout_mode = kwargs.get("layout_mode") or ""
    mode_face = face_modes.get(key)
    if mode_face in GAMING_LAYOUT_VERTICAL_POSITIONS:
        current_alignment = 2
        current_vertical_position = GAMING_LAYOUT_VERTICAL_POSITIONS[mode_face]
    elif layout_mode in GAMING_LAYOUT_VERTICAL_POSITIONS:
        current_alignment = 2
        current_vertical_position = GAMING_LAYOUT_VERTICAL_POSITIONS[layout_mode]
    elif mode_face in ("gaming_split", "9:16_gaming_split") or layout_mode == "9:16_gaming_split":
        current_alignment = 2
        current_vertical_position = 400
    elif mode_face == "2" and not timeline_data: # Only use static if no timeline
        current_alignment = 5
        current_vertical_position = 0
    # 3. Load JSON
    try:
        with open(input_path, "r", encoding="utf-8") as file:
            json_data = json.load(file)

        segments_count = len(json_data.get('segments', []))
        print(f"[DEBUG] Loaded {input_path}: Found {segments_count} segments.")
    except Exception as e:
        print(f"[ERROR] Loading JSON {input_path}: {e}")
        return

    # 4. Generate Content
    header_styles = [
        f"Style: Default,{ass_font_name},{base_size},{base_color},&H00000000,{outline_color},{shadow_color},{bold},{italic},{underline},{strikeout},100,100,0,0,{border_style},{outline_thickness},{shadow_size},{current_alignment},-2,-2,{current_vertical_position},1"
    ]
    if enable_hook_header:
        hook_style_cfg = HOOK_HEADER_STYLES.get(hook_header_style, HOOK_HEADER_STYLES["yellow_box"])
        hook_primary = hook_style_cfg["primary"]
        hook_back = hook_style_cfg["back"]
        hook_outline = hook_style_cfg["outline"]
        header_styles.append(
            f"Style: HookHeader,{ass_font_name},{hook_font_size},{hook_primary},&H00000000,{hook_outline},{hook_back},1,0,0,0,100,100,0,0,3,4,0,8,15,15,{hook_margin_v},1"
        )

    styles_block = "\n".join(header_styles)

    header_ass = (
        "[Script Info]\n"
        "Title: Dynamic Subtitles\n"
        "ScriptType: v4.00+\n"
        "PlayDepth: 0\n"
        "PlayResX: 360\n"
        "PlayResY: 640\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"{styles_block}\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    # Resolve Hook Title
    resolved_hook_title = ""
    if enable_hook_header:
        if hook_title:
            resolved_hook_title = str(hook_title).strip().upper()
        elif isinstance(json_data, dict):
            resolved_hook_title = json_data.get("hook_title") or ""
            if not resolved_hook_title and "title" in json_data:
                resolved_hook_title = json_data.get("title")

        if not resolved_hook_title and timeline_data:
            if isinstance(timeline_data, list):
                for seg in timeline_data:
                    if isinstance(seg, dict) and seg.get("hook_title"):
                        resolved_hook_title = seg["hook_title"]
                        break
            elif isinstance(timeline_data, dict):
                resolved_hook_title = timeline_data.get("hook_title") or ""

        if not resolved_hook_title:
            try:
                vs_path = os.path.join(project_folder, "viral_segments.txt")
                if os.path.exists(vs_path):
                    with open(vs_path, "r", encoding="utf-8") as vf:
                        vs_data = json.load(vf)
                        segments_list = vs_data.get("segments", [])
                        if idx is not None and 0 <= idx < len(segments_list):
                            resolved_hook_title = segments_list[idx].get("hook_title") or segments_list[idx].get("title", "")
                        else:
                            for seg in segments_list:
                                s_title = seg.get("title", "")
                                safe_s_title = "".join([c for c in s_title if c.isalnum() or c in " _-"]).strip().replace(" ", "_")
                                if safe_s_title and safe_s_title in base_name:
                                    resolved_hook_title = seg.get("hook_title") or s_title
                                    break
            except Exception:
                pass

        if not resolved_hook_title and base_name:
            clean_name = re.sub(r"^\d{3}_", "", base_name).replace("_processed", "").replace("_", " ").strip()
            if clean_name and not clean_name.lower().startswith("temp_video") and not clean_name.lower().startswith("output"):
                resolved_hook_title = clean_name

        if resolved_hook_title:
            resolved_hook_title = str(resolved_hook_title).strip().upper()

    # Calculate Clip End Time
    clip_end_time = 0.0
    for segment in json_data.get('segments', []):
        try:
            clip_end_time = max(clip_end_time, float(segment.get('end', 0.0)))
        except (ValueError, TypeError):
            pass
        for w in segment.get('words', []):
            if isinstance(w, dict) and 'end' in w:
                try:
                    clip_end_time = max(clip_end_time, float(w['end']))
                except (ValueError, TypeError):
                    pass

    if timeline_data and isinstance(timeline_data, list):
        for seg in timeline_data:
            if isinstance(seg, dict) and 'end' in seg:
                try:
                    clip_end_time = max(clip_end_time, float(seg['end']))
                except (ValueError, TypeError):
                    pass

    if clip_end_time <= 0.0:
        clip_end_time = float(json_data.get('duration', 60.0))

    hook_end_time = clip_end_time
    if hook_duration is not None and float(hook_duration) > 0:
        hook_end_time = min(float(hook_duration), clip_end_time) if clip_end_time > 0 else float(hook_duration)
    elif isinstance(json_data, dict) and json_data.get("hook_duration"):
        try:
            h_dur = float(json_data["hook_duration"])
            if h_dur > 0:
                hook_end_time = min(h_dur, clip_end_time) if clip_end_time > 0 else h_dur
        except (ValueError, TypeError):
            pass

    total_lines_written = 0
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(header_ass)

        if enable_hook_header and resolved_hook_title:
            formatted_hook = format_hook_title(resolved_hook_title)
            hook_end_ass = format_time_ass(hook_end_time)
            f.write(f"Dialogue: 1,0:00:00.00,{hook_end_ass},HookHeader,,0,0,0,,{formatted_hook}\n")
            total_lines_written += 1

        spoken_events = []
        try:
            parsed_gap = float(gap_limit)
            gap_limit_val = parsed_gap if math.isfinite(parsed_gap) and parsed_gap > 0.0 else 0.0
        except (TypeError, ValueError):
            gap_limit_val = 0.0

        for segment in json_data.get('segments', []):
            valid_words = reconcile_segment_words(segment)
            if not valid_words:
                continue

            valid_words.sort(key=lambda x: x['start'])
            for idx in range(len(valid_words) - 1):
                curr = valid_words[idx]
                nxt = valid_words[idx + 1]
                if curr['end'] > nxt['start']:
                    curr['end'] = max(curr['start'] + 0.05, nxt['start'])
            total_words = len(valid_words)
            i = 0
            while i < total_words:
                block = []
                while len(block) < words_per_block and i < total_words:
                    current_word = valid_words[i]
                    raw_text = str(current_word.get('word', ''))
                    cleaned_word = re.sub(r'[.,!?;]', '', raw_text) if remove_punctuation else raw_text
                    block.append({**current_word, 'word': cleaned_word})
                    i += 1

                    # Smart natural break: break block at sentence end or natural pause
                    has_punct = raw_text.rstrip().endswith(('.', '!', '?', ',', ';', ':'))
                    has_pause = False
                    if i < total_words:
                        next_word = valid_words[i]
                        has_pause = (next_word['start'] - current_word['end'] >= 0.35)

                    if (has_punct or has_pause) and len(block) >= 1:
                        break
                # Uppercase transformation
                if uppercase:
                     for w_item in block:
                         if 'word' in w_item:
                             w_item['word'] = w_item['word'].upper()

                start_times = [word.get('start', 0) for word in block]
                end_times = [word.get('end', 0) for word in block]

                if not start_times: continue

                for j in range(len(block)):
                    start_sec = max(0.0, float(start_times[j]))
                    end_sec = max(start_sec, float(end_times[j]))

                    # Prevent overlap and bridge short gaps forward on prev["end"]
                    if spoken_events:
                        prev = spoken_events[-1]
                        if start_sec < prev["end"]:
                            start_sec = prev["end"]
                            if end_sec < start_sec:
                                end_sec = start_sec
                        elif 0.0 < (start_sec - prev["end"]) < gap_limit_val:
                            prev["end"] = start_sec

                    line = ""
                    if mode == "highlight":
                        for k, word_data in enumerate(block):
                            word = word_data['word']
                            if k == j:
                                if is_shout_or_spike_word(word_data):
                                    line += f"{{\\fs{highlight_size}}}{POP_TAG}{word} "
                                else:
                                    line += f"{{\\fs{highlight_size}\\c{highlight_color}}}{word} "
                            else:
                                line += f"{{\\fs{base_size}\\c{base_color}}}{word} "
                        line = line.strip()

                    elif mode == "no_highlight" or mode == "sem_higlight":
                        words_line = []
                        for word_data in block:
                            word = word_data['word']
                            if is_shout_or_spike_word(word_data):
                                words_line.append(f"{POP_TAG}{word}")
                            else:
                                words_line.append(word)
                        line = " ".join(words_line).strip()

                    elif mode in {
                        "word_by_word",
                        "palavra_por_palavra",
                    }:
                        active_word_data = block[j]
                        w_text = active_word_data["word"].strip()
                        if is_shout_or_spike_word(active_word_data):
                            line = f"{POP_TAG}{w_text}"
                        else:
                            line = w_text

                    else:
                        # Fallback / No Highlight
                        words_line = []
                        for word_data in block:
                            word = word_data['word']
                            if is_shout_or_spike_word(word_data):
                                words_line.append(f"{POP_TAG}{word}")
                            else:
                                words_line.append(word)
                        line = " ".join(words_line).strip()

                    spoken_events.append({"start": start_sec, "end": end_sec, "line": line})

        for ev in spoken_events:
            # Check dynamic timeline for this specific time
            pos_tag = ""
            line = ev["line"]

            if timeline_data:
                # Verify if middle of subtitle is in a '2' mode segment
                mid_time = (ev["start"] + ev["end"]) / 2
                found_mode = "1"
                for seg in timeline_data:
                    if seg['start'] <= mid_time <= seg['end']:
                        found_mode = seg['mode']
                        break

                if found_mode == "2":
                     # Force Center (Relative to PlayRes 360x640)
                     x_pos = 360 // 2  # 180
                     y_pos = 640 // 2  # 320
                     current_line_alignment = 5 # Center

                     # Apply Override Tags: {\an5\pos(x,y)}
                     pos_tag = f"{{\\an{current_line_alignment}\\pos({x_pos},{y_pos})}}"
                     line_with_pos = f"{pos_tag}{line}"
                else:
                     # Mode 1: Respect User Config (Standard Style)
                     line_with_pos = line
            else:
                line_with_pos = line

            start_ass = format_time_ass(ev["start"])
            end_ass = format_time_ass(ev["end"])
            f.write(f"Dialogue: 0,{start_ass},{end_ass},Default,,0,0,0,,{line_with_pos}\n")
            total_lines_written += 1

    if total_lines_written == 0:
        print(f"[WARN] No dialogue lines written for {input_path}")
    else:
        print(f"[DEBUG] Wrote {total_lines_written} lines to {output_path}")


def adjust(base_color, base_size, highlight_size, highlight_color, words_per_block, gap_limit, mode, vertical_position, alignment, font, outline_color, shadow_color, bold, italic, underline, strikeout, border_style, outline_thickness, shadow_size, uppercase=False, project_folder="tmp", **kwargs):

    # Input and Output Directories
    input_dir = os.path.join(project_folder, "subs")
    output_dir = os.path.join(project_folder, "subs_ass")

    # Create output directory if it doesn't exist
    os.makedirs(output_dir, exist_ok=True)

    remove_punctuation = kwargs.get('remove_punctuation', True)
    enable_hook_header = kwargs.get('enable_hook_header', True)
    hook_header_style = kwargs.get('hook_header_style', 'yellow_box')
    hook_font_size = kwargs.get('hook_font_size', 22)
    hook_margin_v = kwargs.get('hook_margin_v', 40)
    hook_title_arg = kwargs.get('hook_title', None)
    hook_duration = kwargs.get('hook_duration', None)

    # Load face modes if available
    face_modes = {}
    modes_file = os.path.join(project_folder, "face_modes.json")
    if os.path.exists(modes_file):
        try:
             with open(modes_file, "r") as f:
                 face_modes = json.load(f)
             print("Loaded face modes for dynamic subtitle positioning.")
        except Exception as e:
            print(f"Could not load face modes: {e}")

    # Process all JSON files in input directory
    # Process all JSON files in input directory
    if not os.path.exists(input_dir):
        print(f"[ERROR] Subtitle folder missing: {input_dir}")
        raise FileNotFoundError(f"Subtitle folder missing at {input_dir}. Ensure transcription completed successfully.")

    for filename in os.listdir(input_dir):
        if filename.endswith(".json"):
            input_path = os.path.join(input_dir, filename)
            output_filename = os.path.splitext(filename)[0] + ".ass"
            output_path = os.path.join(output_dir, output_filename)

            generate_ass_from_file(input_path, output_path, project_folder,
                           base_color, base_size, highlight_size, highlight_color,
                           words_per_block, gap_limit, mode, vertical_position, alignment,
                           font, outline_color, shadow_color, bold, italic, underline,
                           strikeout, border_style, outline_thickness, shadow_size, uppercase,
                           face_modes, remove_punctuation,
                           enable_hook_header=enable_hook_header,
                           hook_header_style=hook_header_style,
                           hook_font_size=hook_font_size,
                           hook_margin_v=hook_margin_v,
                           hook_title=hook_title_arg,
                           hook_duration=hook_duration,
                           layout_mode=kwargs.get('layout_mode'))

            print(f"Processed file: {filename} -> {output_filename}")

    print("All JSON files processed and converted to ASS.")