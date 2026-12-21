import functools
import re
import json
import os
import shlex
import subprocess
import threading
import concurrent.futures

from scripts.gaming_split import (
    DEFAULT_NVENC_EXTRA_ARGS,
    DEFAULT_NVENC_PRESET,
    _decode_stderr,
    _is_nvenc_error,
    get_max_render_workers,
)

# Explicitly flush all standard output prints immediately with thread safety
_print_lock = threading.Lock()
_raw_print = functools.partial(print, flush=True)

def _safe_print(*args, **kwargs):
    with _print_lock:
        _raw_print(*args, **kwargs)

print = _safe_print

from scripts import (
    subtitle_fonts,
    watermark,
)

_NVENC_AVAILABLE = None

def _escape_filter_path(path):
    return (
        os.path.abspath(path)
        .replace("\\", "/")
        .replace(":", "\\:")
        .replace("'", "\\'")
    )

def _build_subtitle_filter(
    subtitle_path,
):
    subtitle_file = _escape_filter_path(
        subtitle_path
    )
    fonts_directory = _escape_filter_path(
        subtitle_fonts.get_fonts_dir()
    )

    return (
        "subtitles="
        f"'{subtitle_file}':"
        "fontsdir="
        f"'{fonts_directory}'"
    )

def _probe_duration(path):
    try:
        result_stream = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        val = result_stream.stdout.strip() if result_stream.stdout else ""
        if val and val != "N/A":
            return float(val)
    except Exception:
        pass

    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        val = result.stdout.strip() if result.stdout else ""
        if val and val != "N/A":
            return float(val)
    except Exception:
        pass

    return 3.0


def _probe_has_audio(path):
    try:
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=codec_name",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            path,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        val = res.stdout.strip() if res.stdout else ""
        return bool(val)
    except Exception:
        return False


def _validate_render(
    input_path,
    output_path,
):
    if not os.path.isfile(output_path):
        raise RuntimeError(
            "Rendered output was not created: "
            f"{output_path}"
        )

    output_size = os.path.getsize(
        output_path
    )

    if output_size <= 0:
        raise RuntimeError(
            "Rendered output is empty: "
            f"{output_path}"
        )

    input_duration = _probe_duration(
        input_path
    )
    output_duration = _probe_duration(
        output_path
    )

    tolerance = max(
        0.75,
        input_duration * 0.01,
    )

    if (
        abs(
            input_duration
            - output_duration
        )
        > tolerance
    ):
        raise RuntimeError(
            "Rendered output duration mismatch: "
            f"input={input_duration:.3f}s, "
            f"output={output_duration:.3f}s, "
            f"file={output_path}"
        )

    return {
        "size": output_size,
        "duration": output_duration,
    }


def burn_video_file(
    video_path,
    subtitle_path,
    output_path,
    *,
    watermark_config=None,
    watermark_asset=None,
    broll_items=None,
    enable_broll_sfx=True,
    broll_sfx_volume=0.35,
    **kwargs,
):
    """
    Render one final clip.

        source video
        -> transparent WebM broll
        -> watermark
        -> ASS subtitles
        -> encoded MP4
    """
    subtitle_filter = (
        _build_subtitle_filter(
            subtitle_path
        )
    )

    watermark_enabled = bool(
        watermark_config
        and watermark_config.get(
            "mode"
        )
        in {
            "image",
            "text",
        }
    )
    valid_broll = []
    if broll_items:
        for item in broll_items:
            if isinstance(item, dict):
                v_path = item.get("video_path")
                if v_path and os.path.exists(v_path):
                    valid_broll.append(item)

    def run_ffmpeg(
        encoder,
        preset,
        bypass_complex=False,
    ):
        command = [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-hide_banner",
            "-i",
            video_path,
        ]
        input_count = 1
        watermark_in_idx = None
        broll_in_indices = []
        sfx_in_list = []

        if not bypass_complex:
            if watermark_enabled:
                command.extend(["-i", watermark_asset])
                watermark_in_idx = input_count
                input_count += 1

            for b_item in valid_broll:
                v_path = b_item["video_path"]
                if str(v_path).lower().endswith(".webm"):
                    command.extend(["-c:v", "libvpx-vp9"])
                command.extend(["-i", v_path])
                broll_in_indices.append(input_count)
                input_count += 1

            if enable_broll_sfx and valid_broll:
                try:
                    from scripts import broll_sfx
                    for b_idx, b_item in enumerate(valid_broll):
                        tpl_id = b_item.get("template_id", "stat_counter")
                        sfx_path = broll_sfx.get_sfx_path_for_template(tpl_id)
                        if sfx_path and os.path.exists(sfx_path):
                            start = max(0.0, float(b_item.get("start_offset", b_item.get("start_time", 0.0))))
                            command.extend(["-i", sfx_path])
                            sfx_in_list.append((input_count, start, b_idx))
                            input_count += 1
                except Exception as sfx_err:
                    print(f"[WARN] Failed to load B-roll SFX: {sfx_err}")

        has_main_audio = _probe_has_audio(video_path)
        mix_audio = bool(sfx_in_list) and not bypass_complex

        if (valid_broll or watermark_enabled or mix_audio) and not bypass_complex:
            filter_parts = []
            current_stream = "0:v"
            for b_idx, (broll_in_idx, b_item) in enumerate(zip(broll_in_indices, valid_broll)):
                raw_start = b_item.get("start_offset")
                if raw_start is None:
                    raw_start = b_item.get("start_time", 0.0)
                start = max(0.0, float(raw_start or 0.0))
                dur = b_item.get("duration")
                if dur is not None and float(dur) > 0:
                    duration = float(dur)
                else:
                    try:
                        duration = float(_probe_duration(b_item["video_path"]) or 3.0)
                    except Exception:
                        duration = 3.0
                end = start + duration

                broll_in_label = f"broll_in_{b_idx}"
                next_stream = f"broll_out_{b_idx}"

                filter_parts.append(
                    f"[{broll_in_idx}:v]setpts=PTS-STARTPTS+{start:.6f}/TB[{broll_in_label}]"
                )
                filter_parts.append(
                    f"[{current_stream}][{broll_in_label}]overlay=x=0:y=0:enable='between(t,{start:.6f},{end:.6f})':eof_action=pass[{next_stream}]"
                )
                current_stream = next_stream

            if watermark_enabled:
                (
                    wm_filter,
                    filter_summary,
                ) = watermark.build_filter(
                    watermark_config,
                    video_path,
                )
                if current_stream != "0:v":
                    wm_filter = wm_filter.replace("[0:v][watermark]", f"[{current_stream}][watermark]")
                filter_parts.append(wm_filter)
                current_stream = "watermarked"

                print(
                    "Watermark render settings: "
                    f"asset={watermark_asset} "
                    f"video="
                    f"{filter_summary['video_width']}x"
                    f"{filter_summary['video_height']} "
                    f"target_max="
                    f"{filter_summary['target_width']}x"
                    f"{filter_summary['target_height']}px "
                    f"position="
                    f"{filter_summary['position']} "
                    f"opacity="
                    f"{filter_summary['opacity']:.2f} "
                    f"range="
                    f"{filter_summary['start']:.2f}-"
                    f"{filter_summary['end']:.2f}s",
                    flush=True,
                )

                print(
                    "Watermark filter: "
                    f"{wm_filter}",
                    flush=True,
                )

            filter_parts.append(
                f"[{current_stream}]{subtitle_filter}[video_out]"
            )
            # Audio mixing filter parts if SFX inputs are present
            if mix_audio:
                sfx_mix_labels = []
                if has_main_audio:
                    sfx_mix_labels.append("0:a")
                for sfx_in_idx, start_sec, b_idx in sfx_in_list:
                    delay_ms = int(round(start_sec * 1000))
                    vol = max(0.0, min(1.0, float(broll_sfx_volume)))
                    sfx_label = f"sfx_del_{b_idx}"
                    filter_parts.append(
                        f"[{sfx_in_idx}:a]adelay={delay_ms}|{delay_ms},volume={vol:.2f}[{sfx_label}]"
                    )
                    sfx_mix_labels.append(sfx_label)

                if sfx_mix_labels:
                    if len(sfx_mix_labels) == 1:
                        filter_parts.append(f"[{sfx_mix_labels[0]}]anull[audio_out]")
                    else:
                        inputs_str = "".join(f"[{lbl}]" for lbl in sfx_mix_labels)
                        filter_parts.append(
                            f"{inputs_str}amix=inputs={len(sfx_mix_labels)}:duration=first:dropout_transition=0[audio_out]"
                        )

            filter_complex = ";".join(filter_parts)

            command.extend(
                [
                    "-filter_complex",
                    filter_complex,
                    "-map",
                    "[video_out]",
                ]
            )
            if mix_audio:
                command.extend(["-map", "[audio_out]"])
            else:
                command.extend(["-map", "0:a?"])
        else:
            command.extend(
                [
                    "-vf",
                    subtitle_filter,
                ]
            )

        command.extend(
            [
                "-c:v",
                encoder,
                "-preset",
                preset,
            ]
        )

        if encoder == "h264_nvenc":
            command.extend(list(DEFAULT_NVENC_EXTRA_ARGS))
        else:
            command.extend(
                [
                    "-crf",
                    "20",
                ]
            )

        command.extend(
            [
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac" if mix_audio else "copy",
            ]
        )
        if mix_audio:
            command.extend(["-b:a", "192k"])
        command.extend(
            [
                "-movflags",
                "+faststart",
                output_path,
            ]
        )

        print(
            "FFmpeg command: "
            + shlex.join(command),
            flush=True,
        )

        subprocess.run(
            command,
            check=True,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
        )

        return _validate_render(
            video_path,
            output_path,
        )

    global _NVENC_AVAILABLE
    if _NVENC_AVAILABLE is not False:
        try:
            validation = run_ffmpeg(
                "h264_nvenc",
                DEFAULT_NVENC_PRESET,
            )
            _NVENC_AVAILABLE = True
            return (
                True,
                "NVENC Success",
                validation,
            )
        except Exception as nvenc_error:
            if isinstance(
                nvenc_error,
                subprocess.CalledProcessError,
            ):
                nvenc_detail = _decode_stderr(
                    nvenc_error.stderr
                ).strip()
            else:
                nvenc_detail = str(
                    nvenc_error
                ).strip()

            is_complex = bool(valid_broll or watermark_enabled or broll_items)
            is_nvenc_err = _is_nvenc_error(nvenc_detail)
            if is_nvenc_err or (not nvenc_detail and not is_complex):
                _NVENC_AVAILABLE = False
            print(
                "NVENC render failed. "
                "Falling back to libx264."
                + (
                    f" Details: {nvenc_detail}"
                    if nvenc_detail
                    else ""
                ),
                flush=True,
            )

    try:
        validation = run_ffmpeg(
            "libx264",
            "ultrafast",
        )

        return (
            True,
            "CPU Success",
            validation,
        )

    except Exception as cpu_error:
        if valid_broll or watermark_enabled or bool(broll_items):
            print("[WARN] Complex filter render failed. Falling back to simple subtitle burn...", flush=True)
            try:
                validation = run_ffmpeg("libx264", "ultrafast", bypass_complex=True)
                return (
                    True,
                    "CPU Fallback Success (Simple Subs)",
                    validation,
                )
            except Exception as fallback_err:
                pass

        if isinstance(
            cpu_error,
            subprocess.CalledProcessError,
        ):
            cpu_detail = (
                cpu_error.stderr
                or ""
            ).strip()
        else:
            cpu_detail = str(
                cpu_error
            ).strip()

        message = (
            "Failed to render final video "
            f"{os.path.basename(video_path)}"
        )

        if cpu_detail:
            message += (
                f" | FFmpeg: {cpu_detail}"
            )

        print(
            message,
            flush=True,
        )

        return (
            False,
            message,
            None,
        )


def burn(
    project_folder="tmp",
    watermark_config=None,
    broll_items=None,
    enable_html_broll=False,
    enable_broll_sfx=True,
    broll_sfx_volume=0.35,
    skip_clips=None,
    max_workers=None,
    **kwargs,
):
    project_folder_abs = (
        os.path.abspath(
            project_folder
        )
    )
    segments_data = []
    if enable_html_broll and broll_items is None:
        vs_file = os.path.join(project_folder_abs, "viral_segments.txt")
        if not os.path.exists(vs_file):
            vs_file = os.path.join(project_folder_abs, "viral_segments.json")
        if os.path.exists(vs_file):
            try:
                with open(vs_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict) and "segments" in loaded:
                        segments_data = loaded["segments"]
                    elif isinstance(loaded, list):
                        segments_data = loaded
            except Exception as e:
                print(f"Warning: could not load viral_segments for b-roll: {e}")


    subs_folder = os.path.join(
        project_folder_abs,
        "subs_ass",
    )
    videos_folder = os.path.join(
        project_folder_abs,
        "final",
    )
    output_folder = os.path.join(
        project_folder_abs,
        "burned_sub",
    )

    os.makedirs(
        output_folder,
        exist_ok=True,
    )

    if not os.path.isdir(
        videos_folder
    ):
        raise FileNotFoundError(
            "Final video folder not found: "
            f"{videos_folder}"
        )

    if not os.path.isdir(
        subs_folder
    ):
        raise FileNotFoundError(
            "ASS subtitle folder not found: "
            f"{subs_folder}"
        )

    bundled_fonts = (
        subtitle_fonts
        .validate_font_assets()
    )

    print(
        "Bundled subtitle fonts: "
        + ", ".join(
            (
                f"{entry['label']} "
                f"({entry['family']})"
            )
            for entry in bundled_fonts
        ),
        flush=True,
    )

    print(
        "Subtitle fonts directory: "
        f"{subtitle_fonts.get_fonts_dir()}",
        flush=True,
    )

    config = (
        watermark_config
        or watermark.build_config(
            mode="disabled"
        )
    )

    watermark_asset = (
        watermark.prepare_asset(
            config,
            project_folder_abs,
        )
    )

    watermark_enabled = (
        config["mode"]
        != "disabled"
    )

    if watermark_enabled:
        asset_info = (
            watermark.describe_asset(
                watermark_asset
            )
        )

        print(
            "Watermark asset ready: "
            f"path={asset_info['path']} "
            f"size="
            f"{asset_info['width']}x"
            f"{asset_info['height']} "
            f"alpha="
            f"{asset_info['alpha_min']}-"
            f"{asset_info['alpha_max']}",
            flush=True,
        )

    files = sorted(
        os.listdir(videos_folder)
    )

    video_files = [
        filename
        for filename in files
        if filename.lower().endswith(
            (
                ".mp4",
                ".mkv",
                ".avi",
                ".mov",
            )
        )
        and "temp_video_no_audio"
        not in filename
    ]

    if not video_files:
        raise FileNotFoundError(
            "No final videos found in: "
            f"{videos_folder}"
        )

    skipped_count = 0
    skip_set = {str(c) for c in skip_clips} if skip_clips else set()

    render_tasks = []
    for video_file in video_files:
        video_name = os.path.splitext(video_file)[0]
        clean_clip_name = re.sub(r'(_processed|_original_scale)+$', '', video_name)

        if skip_set and (video_file in skip_set or video_name in skip_set or clean_clip_name in skip_set):
            print(
                f"Skipping subtitle burn for {video_name} (already burned in single-pass).",
                flush=True,
            )
            skipped_count += 1
            continue

        subtitle_file = os.path.join(
            subs_folder,
            f"{video_name}.ass",
        )

        if not os.path.exists(subtitle_file):
            processed_candidate = os.path.join(
                subs_folder,
                f"{video_name}_processed.ass",
            )
            if os.path.exists(processed_candidate):
                subtitle_file = processed_candidate
            else:
                clean_candidate = os.path.join(
                    subs_folder,
                    f"{clean_clip_name}.ass",
                )
                if os.path.exists(clean_candidate):
                    subtitle_file = clean_candidate

        if not os.path.exists(subtitle_file):
            print(
                f"Subtitle not found for {video_name}: {subtitle_file}",
                flush=True,
            )
            continue

        task_idx = len(render_tasks)
        render_tasks.append((task_idx, video_file, video_name, clean_clip_name, subtitle_file))

    if not render_tasks and skipped_count == 0:
        raise FileNotFoundError(
            "No videos were rendered because "
            "matching ASS subtitle files were "
            "not found."
        )

    rendered_count = 0
    rendered_lock = threading.Lock()

    def _render_single_task(task_info):
        clip_idx, video_file, video_name, clean_clip_name, subtitle_file = task_info
        input_file = os.path.join(videos_folder, video_file)
        output_file = os.path.join(output_folder, f"{clean_clip_name}.mp4")

        clip_brolls = []
        if broll_items is not None:
            if isinstance(broll_items, dict):
                clip_brolls = (
                    broll_items.get(video_name)
                    or broll_items.get(clean_clip_name)
                    or broll_items.get(clip_idx)
                    or broll_items.get(str(clip_idx))
                    or []
                )
            elif isinstance(broll_items, list):
                if broll_items and isinstance(broll_items[0], list):
                    clip_brolls = broll_items[clip_idx] if clip_idx < len(broll_items) else []
                else:
                    clip_brolls = broll_items if (len(video_files) == 1 or clip_idx == 0) else []
        elif enable_html_broll and segments_data:
            seg = None
            if clip_idx < len(segments_data):
                seg = segments_data[clip_idx]
            if not seg:
                for s in segments_data:
                    title = s.get("title", "")
                    if title and (title in video_name or video_name in title):
                        seg = s
                        break
            clip_brolls = (seg.get("broll_items") if seg else []) or []

        # Snap B-roll timing to exact spoken words from WhisperX transcript
        subs_dir = os.path.join(project_folder_abs, "subs")
        sub_json_path = None
        if os.path.exists(subs_dir):
            for candidate in (
                f"{clean_clip_name}_processed.json",
                f"{video_name}_processed.json",
                f"{clean_clip_name}.json",
                f"{video_name}.json",
            ):
                candidate_p = os.path.join(subs_dir, candidate)
                if os.path.exists(candidate_p):
                    sub_json_path = candidate_p
                    break
            if not sub_json_path:
                match_idx = re.search(r"^(\d{3})_", clean_clip_name) or re.search(r"^(\d{3})_", video_name)
                if match_idx:
                    idx_prefix = match_idx.group(1)
                    for f_name in os.listdir(subs_dir):
                        if f_name.startswith(f"{idx_prefix}_") and f_name.endswith(".json"):
                            sub_json_path = os.path.join(subs_dir, f_name)
                            break

        if clip_brolls and sub_json_path:
            try:
                from scripts.broll_engine import snap_broll_items_to_transcript
                clip_brolls = snap_broll_items_to_transcript(clip_brolls, sub_json_path)
            except Exception as snap_err:
                print(f"[WARN] Failed to snap broll to transcript words: {snap_err}")

        rendered_clip_brolls = []
        if enable_html_broll and clip_brolls:
            cache_dir = os.path.join(project_folder_abs, "broll_cache")
            os.makedirs(cache_dir, exist_ok=True)
            from scripts import broll_renderer

            for b_idx, b_item in enumerate(clip_brolls):
                if not isinstance(b_item, dict):
                    continue
                item_copy = dict(b_item)
                v_path = item_copy.get("video_path")
                if not v_path or not os.path.exists(v_path):
                    tpl_id = item_copy.get("template_id")
                    if tpl_id:
                        out_webm = os.path.join(cache_dir, f"{clean_clip_name}_broll_{b_idx}.webm")
                        duration = float(item_copy.get("duration", 3.0))
                        data = item_copy.get("data", {})
                        if not (os.path.exists(out_webm) and os.path.getsize(out_webm) > 0):
                            print(f"Rendering B-roll clip {b_idx} ({tpl_id}) for {clean_clip_name}...")
                            broll_renderer.render_broll_clip(
                                template_id=tpl_id,
                                data=data,
                                duration=duration,
                                output_path=out_webm,
                            )
                        item_copy["video_path"] = out_webm
                if item_copy.get("video_path") and os.path.exists(item_copy["video_path"]):
                    rendered_clip_brolls.append(item_copy)
        elif clip_brolls:
            rendered_clip_brolls = [b for b in clip_brolls if isinstance(b, dict) and b.get("video_path") and os.path.exists(b["video_path"])]

        if watermark_enabled:
            action = "Applying watermark before subtitles"
        else:
            action = "Burning subtitles"

        print(f"{action}: {video_name}...")

        success, message, validation = burn_video_file(
            input_file,
            subtitle_file,
            output_file,
            watermark_config=config,
            watermark_asset=watermark_asset,
            broll_items=rendered_clip_brolls if rendered_clip_brolls else None,
            enable_broll_sfx=enable_broll_sfx,
            broll_sfx_volume=broll_sfx_volume,
        )
        if not success:
            raise RuntimeError(message)

        nonlocal rendered_count
        with rendered_lock:
            rendered_count += 1

        print(
            f"Done: {output_file} ({validation['size']} bytes, {validation['duration']:.2f}s)"
        )
        return output_file

    if render_tasks:
        if max_workers is None or max_workers < 1:
            max_workers = get_max_render_workers()
        pool_workers = min(max_workers, len(render_tasks))
        with concurrent.futures.ThreadPoolExecutor(max_workers=pool_workers) as executor:
            futures = [executor.submit(_render_single_task, task) for task in render_tasks]
            for f in concurrent.futures.as_completed(futures):
                f.result()

    if rendered_count == 0 and skipped_count == 0:
        raise FileNotFoundError(
            "No videos were rendered because "
            "matching ASS subtitle files were "
            "not found."
        )

    return output_folder