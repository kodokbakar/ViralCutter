import functools
from scripts import cut_json
import os
import subprocess
import json
import math
from typing import Optional, Tuple

# Explicitly flush all standard output prints immediately
print = functools.partial(print, flush=True)


def _parse_optional_float(value) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, str) and value.strip().upper() in ("", "N/A", "NAN"):
        return None
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (ValueError, TypeError):
        return None


def _probe_stream_starts_and_duration(video_path: str) -> Optional[dict]:
    """Probe video/audio stream start_time and container duration via ffprobe."""
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "stream=codec_type,start_time:format=duration",
        "-of", "json",
        video_path,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return None

    if getattr(res, "returncode", 1) != 0 or not isinstance(getattr(res, "stdout", None), str):
        return None

    try:
        data = json.loads(res.stdout)
    except (ValueError, TypeError):
        return None

    if not isinstance(data, dict):
        return None

    v_start: Optional[float] = None
    a_start: Optional[float] = None
    streams = data.get("streams")
    if isinstance(streams, list):
        for stream in streams:
            if not isinstance(stream, dict):
                continue
            codec_type = stream.get("codec_type")
            if codec_type == "video" and v_start is None:
                v_start = _parse_optional_float(stream.get("start_time"))
            elif codec_type == "audio" and a_start is None:
                a_start = _parse_optional_float(stream.get("start_time"))

    fmt = data.get("format")
    duration = _parse_optional_float(fmt.get("duration")) if isinstance(fmt, dict) else None
    return {"v_start": v_start, "a_start": a_start, "duration": duration}


def _probe_preceding_keyframe(input_file: str, target_seconds: float) -> Optional[float]:
    """Find the latest video keyframe at or before target_seconds using bounded read_intervals."""
    if target_seconds <= 0.0:
        return 0.0

    for lookback in (30.0, 120.0):
        window_start = max(0.0, float(target_seconds) - lookback)
        window_end = float(target_seconds) + 0.1
        cmd = [
            "ffprobe",
            "-v", "error",
            "-select_streams", "v:0",
            "-read_intervals", f"{window_start:.3f}%{window_end:.3f}",
            "-show_entries", "stream=start_time:packet=pts_time,dts_time,flags",
            "-of", "json",
            input_file,
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        except (FileNotFoundError, OSError, subprocess.SubprocessError):
            return None

        if getattr(res, "returncode", 1) != 0 or not isinstance(getattr(res, "stdout", None), str):
            return None

        try:
            data = json.loads(res.stdout)
        except (ValueError, TypeError):
            return None

        if not isinstance(data, dict):
            return None

        stream_start = 0.0
        streams = data.get("streams")
        if isinstance(streams, list) and streams and isinstance(streams[0], dict):
            parsed_start = _parse_optional_float(streams[0].get("start_time"))
            if parsed_start is not None:
                stream_start = parsed_start

        candidates = []
        packets = data.get("packets")
        if isinstance(packets, list):
            for pkt in packets:
                if not isinstance(pkt, dict):
                    continue
                if "K" not in str(pkt.get("flags", "")):
                    continue
                raw_ts = _parse_optional_float(pkt.get("pts_time"))
                if raw_ts is None:
                    raw_ts = _parse_optional_float(pkt.get("dts_time"))
                if raw_ts is None:
                    continue
                rel_ts = max(0.0, raw_ts - stream_start)
                if rel_ts <= float(target_seconds) + 1e-6:
                    candidates.append(rel_ts)

        if candidates:
            return max(candidates)
        if window_start <= 0.0:
            break

    return None


def _resolve_effective_cut_window(
    input_file: str,
    output_path: str,
    start_time_seconds: float,
    duration_seconds: float,
    used_stream_copy: bool,
    skip_video: bool,
) -> Tuple[float, float]:
    """Resolve the actual [start, end] source window represented by a stream-copied clip."""
    default_start = float(start_time_seconds)
    default_end = default_start + float(duration_seconds)

    if start_time_seconds <= 0.0:
        return (default_start, default_end)
    if not used_stream_copy and not skip_video:
        return (default_start, default_end)
    if not (os.path.exists(output_path) and os.path.getsize(output_path) > 0):
        return (default_start, default_end)

    clip_info = _probe_stream_starts_and_duration(output_path)
    keyframe_start = _probe_preceding_keyframe(input_file, start_time_seconds)

    v_start = clip_info.get("v_start") if clip_info else None
    a_start = clip_info.get("a_start") if clip_info else None
    clip_duration = clip_info.get("duration") if clip_info else None

    candidate = default_start
    if keyframe_start is not None and 0.0 <= keyframe_start <= default_start:
        candidate = keyframe_start
        if v_start is not None and a_start is not None:
            if 0.0 < v_start < 1.0 and a_start <= v_start + 1e-3:
                candidate = max(0.0, candidate - v_start)
    elif v_start is not None and a_start is not None and (a_start - v_start) > 0.05:
        candidate = max(0.0, default_start - (a_start - v_start))

    effective_start = max(0.0, min(default_start, candidate))

    if clip_duration is not None and clip_duration > 0.0:
        effective_end = effective_start + clip_duration
    else:
        effective_end = max(default_end, effective_start + float(duration_seconds))

    return (round(effective_start, 3), round(effective_end, 3))

def check_nvenc_support():
    try:
        result = subprocess.run(["ffmpeg", "-encoders"], capture_output=True, text=True)
        return "h264_nvenc" in result.stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False

def cut(
    segments,
    project_folder="tmp",
    skip_video=False,
    audio_fade_ms=None,
    punch_in_zoom=None,
    punch_in_scale=None,
    j_cut_sec=None,
    l_cut_sec=None,
):
    default_splice_opts = {
        "audio_fade_ms": audio_fade_ms,
        "punch_in_zoom": punch_in_zoom,
        "punch_in_scale": punch_in_scale,
        "j_cut_sec": j_cut_sec,
        "l_cut_sec": l_cut_sec,
    }

    def generate_segments(response, project_folder, skip_video):
        if not check_nvenc_support():
            print("NVENC is not supported on this system. Falling back to libx264.")
            video_codec = "libx264"
        else:
            video_codec = "h264_nvenc"

        # Procurar input_video.mp4 no project_folder ou tmp
        input_file = os.path.join(project_folder, "input.mp4")
        if not os.path.exists(input_file):
            # Tenta fallback legado
            input_file_legacy = os.path.join(project_folder, "input_video.mp4")
            if os.path.exists(input_file_legacy):
                input_file = input_file_legacy
            else:
                print(f"Input file not found in {project_folder}")
                return

        # Pasta de saida para os cortes
        cuts_folder = os.path.join(project_folder, "cuts")
        os.makedirs(cuts_folder, exist_ok=True)
        
        # Pasta de saida para legendas json cortadas
        subs_folder = os.path.join(project_folder, "subs")
        os.makedirs(subs_folder, exist_ok=True)

        # Input JSON (Transkription original)
        input_json_path = os.path.join(project_folder, "input.json")

        segments = response.get("segments", [])
        for i, segment in enumerate(segments):
            start_time = segment.get("start_time", "00:00:00")
            duration = segment.get("duration", 0)

            # Heurística para duration:
            if isinstance(duration, (int, float)):
                if duration < 1000:
                    duration_seconds = float(duration)
                else:
                    duration_seconds = duration / 1000.0
                duration_str = f"{duration_seconds:.3f}"
            else:
                # Tenta converter string (HH:MM:SS ou float str)
                try:
                    duration_seconds = float(duration)
                    duration_str = f"{duration_seconds:.3f}"
                except ValueError:
                    # Assumindo formato hh:mm:ss se nao for float
                     # Implementar parser se necessario, mas assumindo float por enquanto baseado no historico
                    duration_seconds = 0
                    duration_str = duration
            
            # Heurística para start_time:
            if isinstance(start_time, (int, float)):
                if start_time > 10000: # Se for milisegundos grandes? Assumindo segundos ou HHMMSS?
                   # O código original: if start_time int -> start_time/1000.0.
                   # Vamos manter a lógica original: int -> milisegundos
                   pass
            
            # Refazendo a logica original exata para seguranca e capturando o float:
            if isinstance(start_time, int):
                start_time_seconds = start_time / 1000.0
                start_time_str = f"{start_time_seconds:.3f}"
            elif isinstance(start_time, float):
                 start_time_seconds = start_time
                 start_time_str = f"{start_time_seconds:.3f}"
            else:
                # String "00:00:00" ou "12.34"
                try:
                    start_time_seconds = float(start_time)
                    start_time_str = f"{start_time_seconds:.3f}"
                except:
                    # Se for HH:MM:SS, ffmpeg aceita, mas precisamos converter para float para o json cutter
                    # Função auxiliar simples
                    h, m, s = str(start_time).split(':')
                    start_time_seconds = int(h) * 3600 + int(m) * 60 + float(s)
                    start_time_str = str(start_time)

            # Título para nome de arquivo
            title = segment.get("title", f"Segment_{i+1}")
            safe_title = "".join([c for c in title if c.isalnum() or c in " _-"]).strip()
            safe_title = safe_title.replace(" ", "_")[:60]

            order_num = segment.get("order") if segment.get("order") is not None else (i + 1)
            try:
                order_num = int(order_num)
            except (ValueError, TypeError):
                order_num = i + 1

            raw_score = segment.get("score") or segment.get("virality_score") or 0
            try:
                score_val = int(round(float(raw_score)))
            except (ValueError, TypeError):
                score_val = 0

            base_name = f"{order_num:03d}_{score_val}_{safe_title}"
            output_filename = f"{base_name}_original_scale.mp4"
            output_path = os.path.join(cuts_folder, output_filename)

            print(f"Processing segment {i+1}/{len(segments)}", flush=True)
            print(f"Start time: {start_time}, Duration: {duration}", flush=True)
            # print(f"Executing command: {' '.join(command)}")

            # VIDEO GENERATION
            sub_slices = segment.get("segments_to_splice") or segment.get("sub_segments")
            used_stream_copy = False
            if not skip_video:
                if sub_slices and isinstance(sub_slices, list) and len(sub_slices) > 1:
                    from scripts.smart_clipping import splice_topic_segments
                    splice_kwargs = {"video_codec": video_codec}
                    for opt_key, opt_val in default_splice_opts.items():
                        resolved_val = opt_val
                        if resolved_val is None:
                            resolved_val = segment.get(opt_key)
                        if resolved_val is None and isinstance(response, dict):
                            resolved_val = response.get(opt_key)
                        if resolved_val is not None:
                            splice_kwargs[opt_key] = resolved_val
                    try:
                        splice_topic_segments(
                            input_file,
                            [(float(s), float(e)) for s, e in sub_slices],
                            output_path,
                            **splice_kwargs,
                        )
                        print(f"Generated spliced segment: {output_filename}", flush=True)
                    except Exception as e:
                        print(f"Error splicing segment {i+1}: {e}", flush=True)
                else:
                    # Single continuous cut: attempt stream copy first for fast lossless extraction
                    copy_command = [
                        "ffmpeg",
                        "-y",
                        "-loglevel", "error", "-hide_banner",
                        "-ss", start_time_str,
                        "-i", input_file,
                        "-t", duration_str,
                        "-c:v", "copy",
                        "-c:a", "copy",
                        "-avoid_negative_ts", "make_zero",
                        output_path
                    ]

                    reencode_command = [
                        "ffmpeg",
                        "-y",
                        "-loglevel", "error", "-hide_banner",
                        "-ss", start_time_str,
                        "-i", input_file,
                        "-t", duration_str,
                        "-c:v", video_codec
                    ]

                    if video_codec == "h264_nvenc":
                        reencode_command.extend([
                            "-preset", "p1",
                            "-b:v", "5M",
                        ])
                    else:
                        reencode_command.extend([
                            "-preset", "ultrafast",
                            "-crf", "23"
                        ])

                    reencode_command.extend([
                        "-c:a", "aac",
                        "-b:a", "128k",
                        output_path
                    ])

                    copy_success = False
                    try:
                        res = subprocess.run(copy_command, check=True, text=True, capture_output=True)
                        if isinstance(getattr(res, "returncode", None), int) and res.returncode != 0:
                            raise subprocess.CalledProcessError(
                                res.returncode, copy_command, output=getattr(res, "stdout", ""), stderr=getattr(res, "stderr", "")
                            )
                        if os.path.exists(output_path):
                            if os.path.getsize(output_path) == 0:
                                os.remove(output_path)
                                raise subprocess.CalledProcessError(1, copy_command, stderr="Empty output file created by stream copy")
                            else:
                                file_size = os.path.getsize(output_path)
                                print(f"Generated segment: {output_filename}, Size: {file_size} bytes (stream copy)", flush=True)
                        copy_success = True
                    except (subprocess.CalledProcessError, subprocess.SubprocessError, Exception) as e:
                        print(f"Stream copy failed for segment {i+1} ({e}), falling back to re-encoding...", flush=True)
                        if os.path.exists(output_path):
                            try:
                                os.remove(output_path)
                            except OSError:
                                pass

                    if not copy_success:
                        try:
                            subprocess.run(reencode_command, check=True, text=True)
                            if os.path.exists(output_path):
                                file_size = os.path.getsize(output_path)
                                print(f"Generated segment: {output_filename}, Size: {file_size} bytes", flush=True)
                        except subprocess.CalledProcessError as e:
                            print(f"Error executing ffmpeg: {e}", flush=True)
                    used_stream_copy = copy_success
            else:
                print(f"Skipping video generation for {output_filename} (using existing). check json...", flush=True)
            
            # --- JSON CUTTING (ALWAYS RUN) ---
            if sub_slices and isinstance(sub_slices, list) and len(sub_slices) > 1:
                effective_start = start_time_seconds
                effective_end = start_time_seconds + float(duration_seconds)
                effective_sub_slices = sub_slices
            else:
                effective_start, effective_end = _resolve_effective_cut_window(
                    input_file,
                    output_path,
                    start_time_seconds,
                    duration_seconds,
                    used_stream_copy,
                    skip_video,
                )
                if sub_slices and isinstance(sub_slices, list) and len(sub_slices) == 1:
                    delta = start_time_seconds - effective_start
                    effective_sub_slices = [(max(0.0, float(sub_slices[0][0]) - delta), effective_end)]
                else:
                    effective_sub_slices = sub_slices
            
            # Nome do json correspondente ao vídeo FINAL com titulo
            json_output_filename = f"{base_name}_processed.json"
            json_output_path = os.path.join(subs_folder, json_output_filename)
            
            seg_hook_title = segment.get("hook_title") or segment.get("title")
            cut_json.cut_json_transcript(
                input_json_path,
                json_output_path,
                effective_start,
                effective_end,
                hook_title=seg_hook_title,
                title=segment.get("title"),
                segments_to_splice=effective_sub_slices,
            )
            # --------------------

            print("\n" + "="*50 + "\n")

    # Reading the JSON file if segments not provided (legacy behavior)
    if segments is None:
        json_path = os.path.join(project_folder, 'viral_segments.txt')
        with open(json_path, 'r', encoding='utf-8') as file:
            response = json.load(file)
    else:
        response = segments

    generate_segments(response, project_folder, skip_video)
