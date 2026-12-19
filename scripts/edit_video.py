import contextlib
import functools
import json
import math
import cv2
import numpy as np
import os
import subprocess
from typing import Optional

# Explicitly flush all standard output prints immediately
print = functools.partial(print, flush=True)
import mediapipe as mp
from scripts.one_face import crop_and_resize_single_face, resize_with_padding, detect_face_or_body, crop_center_zoom
from scripts.two_face import crop_and_resize_two_faces, detect_face_or_body_two_faces
try:
    from scripts.face_detection_insightface import init_insightface, detect_faces_insightface, crop_and_resize_insightface
    INSIGHTFACE_AVAILABLE = True
except ImportError:
    INSIGHTFACE_AVAILABLE = False
    print("InsightFace not found or error importing. Install with: pip install insightface onnxruntime-gpu")


# Global cache for encoder
CACHED_ENCODER = None

def get_best_encoder():
    global CACHED_ENCODER
    if CACHED_ENCODER: return CACHED_ENCODER
    
    try:
        # Check available encoders
        result = subprocess.run(['ffmpeg', '-hide_banner', '-encoders'], capture_output=True, text=True)
        output = result.stdout
        
        # Priority: NVENC (NVIDIA) > AMF (AMD) > QSV (Intel) > CPU
        if "h264_nvenc" in output:
            print("Encoder Detected: NVIDIA (h264_nvenc)")
            CACHED_ENCODER = ("h264_nvenc", "fast") # p1-p7 presets could be used but 'fast' maps well
            return CACHED_ENCODER
        
        if "h264_amf" in output:
            print("Encoder Detected: AMD (h264_amf)")
            CACHED_ENCODER = ("h264_amf", "speed") # quality, speed, balanced
            return CACHED_ENCODER
            
        if "h264_qsv" in output:
             print("Encoder Detected: Intel QSV (h264_qsv)")
             CACHED_ENCODER = ("h264_qsv", "veryfast")
             return CACHED_ENCODER
             
        # Mac OS (VideoToolbox)
        if "h264_videotoolbox" in output:
             print("Encoder Detected: MacOS (h264_videotoolbox)")
             CACHED_ENCODER = ("h264_videotoolbox", "default")
             return CACHED_ENCODER

    except Exception as e:
        print(f"Error checking encoders: {e}")

    print("Encoder Detected: CPU (libx264)")
    CACHED_ENCODER = ("libx264", "ultrafast")
    return CACHED_ENCODER

def get_center_bbox(bbox):
    # bbox: [x1, y1, x2, y2]
    return ((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)

def get_center_rect(rect):
    # rect: (x, y, w, h)
    return (rect[0] + rect[2] / 2, rect[1] + rect[3] / 2)

def sort_by_proximity(new_faces, old_faces, center_func):
    """
    Sorts new_faces to match the order of old_faces based on distance.
    new_faces: list of face objects (bbox or tuple)
    old_faces: list of face objects (bbox or tuple)
    center_func: function that takes a face object and returns (cx, cy)
    """
    if not old_faces or len(old_faces) != 2 or len(new_faces) != 2:
        return new_faces
    
    old_c1 = center_func(old_faces[0])
    old_c2 = center_func(old_faces[1])
    
    new_c1 = center_func(new_faces[0])
    new_c2 = center_func(new_faces[1])
    
    # Cost if we keep order: [new1, new2]
    # dist(old1, new1) + dist(old2, new2)
    dist_keep = ((old_c1[0]-new_c1[0])**2 + (old_c1[1]-new_c1[1])**2) + \
                ((old_c2[0]-new_c2[0])**2 + (old_c2[1]-new_c2[1])**2)
                
    # Cost if we swap: [new2, new1]
    # dist(old1, new2) + dist(old2, new1)
    dist_swap = ((old_c1[0]-new_c2[0])**2 + (old_c1[1]-new_c2[1])**2) + \
                ((old_c2[0]-new_c1[0])**2 + (old_c2[1]-new_c1[1])**2)
                
    # If swapping reduces total movement distance, do it
    if dist_swap < dist_keep:
        return [new_faces[1], new_faces[0]]
    
    return new_faces


def _apply_dead_zone(detections, last_detected_faces, center_func, dead_zone, horizontal_only=False):
    """Keep last_detected_faces verbatim when all face centers moved <= dead_zone."""
    if (
        not detections
        or not last_detected_faces
        or len(last_detected_faces) != len(detections)
        or dead_zone is None
        or dead_zone < 0
    ):
        return detections, False

    for old_face, new_face in zip(last_detected_faces, detections):
        old_c = center_func(old_face)
        new_c = center_func(new_face)
        dist = abs(new_c[0] - old_c[0]) if horizontal_only else math.hypot(old_c[0] - new_c[0], old_c[1] - new_c[1])
        if dist > dead_zone:
            return detections, False

    return last_detected_faces, True


def _calculate_mediapipe_mar(face_landmarks, frame_w: int, frame_h: int) -> float:
    """Compute Mouth Aspect Ratio from MediaPipe FaceMesh inner lips (13,14) and corners (78,308)."""
    if face_landmarks is None:
        return 0.0
    lm_list = getattr(face_landmarks, "landmark", face_landmarks)
    if not lm_list or len(lm_list) <= 308:
        return 0.0
    p13 = lm_list[13]
    p14 = lm_list[14]
    p78 = lm_list[78]
    p308 = lm_list[308]
    vert = math.hypot((p13.x - p14.x) * frame_w, (p13.y - p14.y) * frame_h)
    horiz = math.hypot((p78.x - p308.x) * frame_w, (p78.y - p308.y) * frame_h)
    if horiz < 1e-6:
        return 0.0
    return float(vert / horiz)


def _match_mediapipe_mar_to_bboxes(detections, multi_face_landmarks, frame_w: int, frame_h: int) -> list:
    """Match MediaPipe FaceMesh mouth landmarks to (x, y, w, h) face bboxes and return per-bbox MAR."""
    mars = [0.0] * len(detections)
    if not detections or not multi_face_landmarks:
        return mars

    safe_w = max(1, int(frame_w or 1))
    safe_h = max(1, int(frame_h or 1))

    for face_lm in multi_face_landmarks:
        lm_list = getattr(face_lm, "landmark", face_lm)
        if not lm_list or len(lm_list) <= 308:
            continue
        mar = _calculate_mediapipe_mar(lm_list, safe_w, safe_h)
        p78 = lm_list[78]
        p308 = lm_list[308]
        p13 = lm_list[13]
        p14 = lm_list[14]
        mx = ((p78.x + p308.x) * 0.5) * safe_w
        my = ((p13.y + p14.y) * 0.5) * safe_h

        best_inside_idx = -1
        best_inside_dist = float("inf")
        best_any_idx = -1
        best_any_dist = float("inf")

        for idx, (bx, by, bw, bh) in enumerate(detections):
            cx, cy = get_center_rect((bx, by, bw, bh))
            dist = math.hypot(mx - cx, my - cy)
            if bx <= mx <= (bx + bw) and by <= my <= (by + bh):
                if dist < best_inside_dist:
                    best_inside_dist = dist
                    best_inside_idx = idx
            if dist < best_any_dist:
                best_any_dist = dist
                best_any_idx = idx

        target_idx = best_inside_idx if best_inside_idx != -1 else best_any_idx
        if target_idx != -1 and mar > mars[target_idx]:
            mars[target_idx] = mar

    return mars


def _update_activity_scores(
    candidates,
    faces_activity_state,
    active_speaker_mar,
    active_speaker_decay,
    motion_bonuses=None,
):
    """Accumulate per-speaker activity_score via center proximity (< 200 px)."""
    current_state_map = []
    for idx, cand in enumerate(candidates):
        is_talking = cand.get("mouth_ratio", 0.0) > active_speaker_mar
        motion_bonus = motion_bonuses[idx] if motion_bonuses is not None else 0.0
        my_c = cand["center"]

        best_dist = 9999.0
        best_idx = -1
        if faces_activity_state:
            for i, old_s in enumerate(faces_activity_state):
                old_c = old_s["center"]
                dist = math.hypot(my_c[0] - old_c[0], my_c[1] - old_c[1])
                if dist < best_dist:
                    best_dist = dist
                    best_idx = i

        if best_idx != -1 and best_dist < 200:
            old_val = faces_activity_state[best_idx]["activity"]
            change = 1.5 if is_talking else -abs(active_speaker_decay)
            matched_score = max(0.0, min(20.0, old_val + change + motion_bonus))
        else:
            matched_score = 1.0 if is_talking else 0.0

        cand["activity_score"] = matched_score
        current_state_map.append({"center": my_c, "activity": matched_score})

    return current_state_map


def _select_active_speaker_candidate(
    candidates,
    last_detected_faces,
    center_func,
    active_speaker_score_diff,
    dead_zone,
    camera_transition,
    frame_index,
    last_cut_frame,
    fps,
    area_key="area",
    min_cut_hold_seconds=3.0,
):
    """Pick dominant active speaker with hard-cut cooldown, or hold closest face during silence/tie."""
    if not candidates:
        return None, last_cut_frame
    if len(candidates) == 1:
        return candidates[0], last_cut_frame

    by_activity = sorted(
        candidates,
        key=lambda c: (c.get("activity_score", 0.0), c.get(area_key, 0.0)),
        reverse=True,
    )
    best = by_activity[0]
    second = by_activity[1]
    best_score = float(best.get("activity_score", 0.0))
    second_score = float(second.get("activity_score", 0.0))
    has_dominant = best_score > 0.0 and (best_score - second_score) > active_speaker_score_diff

    has_prev_single = last_detected_faces is not None and len(last_detected_faces) == 1
    if not has_prev_single:
        if has_dominant or best_score > second_score:
            return best, frame_index
        return best, last_cut_frame

    old_center = center_func(last_detected_faces[0])
    closest = min(
        candidates,
        key=lambda c: math.hypot(c["center"][0] - old_center[0], c["center"][1] - old_center[1]),
    )

    if not has_dominant:
        return closest, last_cut_frame

    best_dist_to_old = math.hypot(best["center"][0] - old_center[0], best["center"][1] - old_center[1])
    safe_dead_zone = max(0.0, float(dead_zone)) if dead_zone is not None else 0.0
    is_different_face = (best is not closest) and (best_dist_to_old > safe_dead_zone)

    if is_different_face:
        if camera_transition == "hard_cut":
            safe_hold = max(0.0, float(min_cut_hold_seconds if min_cut_hold_seconds is not None else 3.0))
            hold_frames = int(safe_hold * fps)
            if (frame_index - last_cut_frame) < hold_frames:
                return closest, last_cut_frame
        return best, frame_index

    return best, last_cut_frame


def _decide_active_speaker_target_faces(
    candidates,
    active_speaker_score_diff: float,
    area_key: str = "area",
) -> Optional[int]:
    """Return 1 (dominant speaker), 2 (dual active speakers), or None (fallback)."""
    if not candidates or len(candidates) < 2:
        return 1

    by_activity = sorted(
        candidates,
        key=lambda c: (c.get("activity_score", 0.0), c.get(area_key, 0.0)),
        reverse=True,
    )
    score1 = float(by_activity[0].get("activity_score", 0.0))
    score2 = float(by_activity[1].get("activity_score", 0.0))
    if score1 > 0.0 and (score1 - score2) > active_speaker_score_diff:
        return 1
    if score1 > 4.0 and score2 > 4.0:
        return 2
    return None

def _parse_optional_float(val) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, str) and val.strip().upper() in ("", "N/A", "NAN"):
        return None
    try:
        parsed = float(val)
        return parsed if math.isfinite(parsed) else None
    except (ValueError, TypeError):
        return None


def _parse_rate(val) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, str):
        text = val.strip()
        if text.upper() in ("", "N/A", "NAN"):
            return None
        if "/" in text:
            num_str, den_str = text.split("/", 1)
            num = _parse_optional_float(num_str)
            den = _parse_optional_float(den_str)
            if num is None or den is None or den <= 0.0:
                return None
            rate = num / den
        else:
            rate = _parse_optional_float(text)
    else:
        rate = _parse_optional_float(val)
    if rate is None or not math.isfinite(rate) or rate <= 0.0:
        return None
    return rate


def _probe_media_timing(video_path: str) -> Optional[dict]:
    """Probe video/audio stream start_time, frame rates, frame count, and duration via ffprobe."""
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "stream=codec_type,start_time,r_frame_rate,avg_frame_rate,nb_frames,duration:format=duration",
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
    has_audio = False
    r_fps: Optional[float] = None
    avg_fps: Optional[float] = None
    nb_frames: Optional[int] = None
    v_duration: Optional[float] = None
    seen_video = False

    streams = data.get("streams")
    if isinstance(streams, list):
        for stream in streams:
            if not isinstance(stream, dict):
                continue
            codec_type = stream.get("codec_type")
            if codec_type == "video" and not seen_video:
                seen_video = True
                v_start = _parse_optional_float(stream.get("start_time"))
                r_fps = _parse_rate(stream.get("r_frame_rate"))
                avg_fps = _parse_rate(stream.get("avg_frame_rate"))
                raw_nb = _parse_optional_float(stream.get("nb_frames"))
                if raw_nb is not None and raw_nb > 0:
                    nb_frames = int(raw_nb)
                v_duration = _parse_optional_float(stream.get("duration"))
            elif codec_type == "audio" and not has_audio:
                has_audio = True
                a_start = _parse_optional_float(stream.get("start_time"))

    fmt = data.get("format")
    duration = _parse_optional_float(fmt.get("duration")) if isinstance(fmt, dict) else None

    return {
        "v_start": v_start,
        "a_start": a_start,
        "has_audio": has_audio,
        "r_fps": r_fps,
        "avg_fps": avg_fps,
        "nb_frames": nb_frames,
        "v_duration": v_duration,
        "duration": duration,
    }


def _is_vfr_video(timing: Optional[dict]) -> bool:
    """Return True when probed stream rates or frame count indicate variable frame rate."""
    if not timing:
        return False

    r_fps = timing.get("r_fps")
    avg_fps = timing.get("avg_fps")
    if r_fps is None or r_fps <= 0.0 or avg_fps is None or avg_fps <= 0.0:
        return True
    if r_fps > 120.0 or avg_fps > 120.0:
        return True
    if abs(r_fps - avg_fps) / max(r_fps, avg_fps) > 0.015:
        return True

    nb_frames = timing.get("nb_frames")
    v_duration = timing.get("v_duration") if timing.get("v_duration") is not None else timing.get("duration")
    if nb_frames and nb_frames > 0 and v_duration is not None and v_duration > 1.0:
        est_fps = nb_frames / v_duration
        if est_fps > 0.0 and abs(est_fps - avg_fps) / max(est_fps, avg_fps) > 0.02:
            return True

    return False


def _choose_cfr_target_fps(timing: Optional[dict]) -> float:
    """Select a sensible CFR target FPS from probed video metadata."""
    if isinstance(timing, dict):
        r_fps = timing.get("r_fps")
        avg_fps = timing.get("avg_fps")
        if (
            r_fps is not None
            and avg_fps is not None
            and 1.0 <= r_fps <= 120.0
            and avg_fps > 0.0
            and abs(r_fps - avg_fps) / max(r_fps, avg_fps) <= 0.05
        ):
            return float(r_fps)

        if avg_fps is not None and math.isfinite(avg_fps) and avg_fps > 0.0:
            for standard in (24.0, 25.0, 30.0, 50.0, 60.0):
                if abs(avg_fps - standard) <= 0.6:
                    return standard
            return min(60.0, max(10.0, float(avg_fps)))

    return 30.0


def _sanitize_fps(cap_fps, timing: Optional[dict] = None) -> float:
    """Clamp/fallback invalid OpenCV CAP_PROP_FPS values using probed timing or 30.0."""
    parsed = _parse_optional_float(cap_fps)
    if parsed is not None and 1.0 <= parsed <= 120.0:
        return parsed

    if isinstance(timing, dict):
        for key in ("avg_fps", "r_fps"):
            cand = _parse_optional_float(timing.get(key))
            if cand is not None and 1.0 <= cand <= 120.0:
                return cand

    return 30.0


def _resolve_detection_interval_frames(
    detection_period,
    fps: float,
    target_faces: int = 1,
    default_seconds: Optional[float] = None,
    default_frames: int = 5,
) -> int:
    """Resolve scalar or per-face-count dict detection_period (seconds) into frames."""
    def _valid_non_neg_float(raw) -> Optional[float]:
        if isinstance(raw, bool):
            return None
        parsed = _parse_optional_float(raw)
        return parsed if parsed is not None and parsed >= 0.0 else None

    parsed_fps = None if isinstance(fps, bool) else _parse_optional_float(fps)
    safe_fps = min(1000.0, max(1.0, parsed_fps)) if parsed_fps is not None and parsed_fps > 0.0 else 30.0

    def _to_frames(seconds_val: float, default_val: int) -> int:
        prod = seconds_val * safe_fps
        if not math.isfinite(prod):
            return default_val
        return max(1, min(1_000_000, int(prod)))

    safe_default_frames = max(1, int(default_frames))
    parsed_default = _valid_non_neg_float(default_seconds)
    fallback_frames = (
        _to_frames(parsed_default, safe_default_frames)
        if parsed_default is not None
        else safe_default_frames
    )

    if detection_period is None:
        return fallback_frames

    if isinstance(detection_period, dict):
        dict_fallback = (
            fallback_frames
            if parsed_default is not None
            else _to_frames(0.2, safe_default_frames)
        )
        seen_keys = []
        for key in (str(target_faces), target_faces, "1", 1):
            if key in seen_keys:
                continue
            seen_keys.append(key)
            if key in detection_period:
                val = _valid_non_neg_float(detection_period.get(key))
                if val is not None:
                    return _to_frames(val, dict_fallback)
        return dict_fallback

    val = _valid_non_neg_float(detection_period)
    if val is None:
        return fallback_frames
    return _to_frames(val, fallback_frames)


def _compute_av_offsets(timing: Optional[dict]) -> tuple:
    """Compute relative (v_offset, a_offset) seconds needed to align A/V start PTS."""
    if not isinstance(timing, dict):
        return (0.0, 0.0)
    if timing.get("has_audio") is True and timing.get("a_start") is not None:
        v_s = timing["v_start"] if timing.get("v_start") is not None else 0.0
        a_s = timing["a_start"]
        base_pts = min(v_s, a_s)
        return (max(0.0, v_s - base_pts), max(0.0, a_s - base_pts))
    return (0.0, 0.0)


@contextlib.contextmanager
def _prepared_cfr_source(input_file, index, final_folder, timing=None):
    """Normalize VFR inputs to a temporary CFR video-only file and clean it up on exit."""
    if timing is None:
        timing = _probe_media_timing(input_file)

    source_path = input_file
    candidate_cfr = None

    try:
        if _is_vfr_video(timing):
            target_fps = _choose_cfr_target_fps(timing)
            fps_str = f"{target_fps:.6f}".rstrip("0").rstrip(".")
            os.makedirs(final_folder, exist_ok=True)
            candidate_cfr = os.path.join(final_folder, f"temp_video_no_audio_{index}_cfr.mp4")

            encoder_name, encoder_preset = get_best_encoder()
            attempts = [(encoder_name, encoder_preset)]
            if encoder_name != "libx264":
                attempts.append(("libx264", "ultrafast"))

            for enc_name, enc_preset in attempts:
                cmd = [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", input_file,
                    "-an",
                    "-vf", f"setpts=PTS-STARTPTS,fps={fps_str}",
                    "-c:v", enc_name, "-preset", enc_preset,
                    "-pix_fmt", "yuv420p",
                ]
                if "nvenc" in enc_name or "amf" in enc_name:
                    cmd.extend(["-b:v", "5M"])
                cmd.append(candidate_cfr)

                try:
                    subprocess.run(cmd, check=True, capture_output=True, text=True)
                    if os.path.exists(candidate_cfr) and os.path.getsize(candidate_cfr) > 0:
                        source_path = candidate_cfr
                        break
                except (subprocess.CalledProcessError, FileNotFoundError, OSError) as e:
                    print(f"VFR->CFR normalization failed with {enc_name}: {e}")

        yield source_path, timing
    finally:
        if candidate_cfr and os.path.exists(candidate_cfr):
            try:
                os.remove(candidate_cfr)
            except OSError:
                pass


def generate_short_fallback(input_file, output_file, index, project_folder, final_folder, no_face_mode="padding", _preprocessed_input=None, _media_timing=None):
    """Fallback function: Center Crop (Zoom) or Padding if detection fails."""
    print(f"Processing (Fallback): {input_file} | Mode: {no_face_mode}")
    prep_ctx = (
        _prepared_cfr_source(input_file, index, final_folder, timing=_media_timing)
        if _preprocessed_input is None
        else contextlib.nullcontext((_preprocessed_input, _media_timing))
    )
    with prep_ctx as (capture_path, timing):
        if timing is None and _preprocessed_input is not None:
            timing = _probe_media_timing(input_file)

        cap = cv2.VideoCapture(capture_path)
        if not cap.isOpened():
            cap.release()
            print(f"Error opening video: {capture_path}")
            raise RuntimeError(f"Error opening video: {capture_path}")

        process = None
        try:
            fps = _sanitize_fps(cap.get(cv2.CAP_PROP_FPS), timing)
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

            # Target dimensions (9:16)

            target_width = 1080
            target_height = 1920

            encoder_name, encoder_preset = get_best_encoder()

            # Use FFmpeg Pipe instead of cv2.VideoWriter to avoid OpenCV backend errors
            ffmpeg_cmd = [
                'ffmpeg', '-y', '-loglevel', 'error', '-hide_banner', '-stats',
                '-f', 'rawvideo',
                '-vcodec', 'rawvideo',
                '-s', f'{target_width}x{target_height}',
                '-pix_fmt', 'bgr24',
                '-r', str(fps),
                '-i', '-',
                '-c:v', encoder_name,
                '-preset', encoder_preset,
                '-pix_fmt', 'yuv420p',
                output_file
            ]

            # If using hardware encoder, we might want to set bitrate to ensure quality
            if "nvenc" in encoder_name or "amf" in encoder_name:
                 ffmpeg_cmd.extend(["-b:v", "5M"])

            process = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE)

            while True:
                ret, frame = cap.read()
                if not ret:
                    break

                if no_face_mode == "zoom":
                     result = crop_center_zoom(frame)
                else:
                     result = resize_with_padding(frame)

                try:
                    # Write raw bytes to ffmpeg stdin
                    process.stdin.write(result.tobytes())
                except Exception as e:
                    print(f"Error writing frame to ffmpeg pipe: {e}")
                    pass
        finally:
            cap.release()
            if process is not None:
                try:
                    if process.stdin:
                        process.stdin.close()
                except Exception:
                    pass
                process.wait()

        finalize_video(input_file, output_file, index, fps, project_folder, final_folder, timing_info=timing)

def finalize_video(input_file, output_file, index, fps, project_folder, final_folder, timing_info=None):
    """Mux audio and video while preserving container PTS offsets."""
    timing = timing_info if timing_info is not None else _probe_media_timing(input_file)
    has_audio = timing.get("has_audio") if isinstance(timing, dict) else None
    v_offset, a_offset = _compute_av_offsets(timing)

    final_output = os.path.join(final_folder, f"final-output{str(index).zfill(3)}_processed.mp4")
    encoder_name, encoder_preset = get_best_encoder()

    if has_audio is False:
        command = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-stats",
            "-i", output_file,
            "-an",
            "-c:v", encoder_name, "-preset", encoder_preset, "-b:v", "5M",
            "-pix_fmt", "yuv420p",
            final_output,
        ]
    elif has_audio is True:
        command = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-stats"]
        if v_offset >= 0.001:
            command.extend(["-itsoffset", f"{v_offset:.6f}"])
        af_filter = (
            f"asetpts=PTS-STARTPTS+{a_offset:.6f}/TB,aresample=async=1:min_hard_comp=0.001:first_pts=0"
            if a_offset >= 0.001
            else "asetpts=PTS-STARTPTS,aresample=async=1:min_hard_comp=0.001:first_pts=0"
        )
        command.extend([
            "-i", output_file,
            "-i", input_file,
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c:v", encoder_name, "-preset", encoder_preset, "-b:v", "5M",
            "-pix_fmt", "yuv420p",
            "-af", af_filter,
            "-c:a", "aac", "-b:a", "192k",
            final_output,
        ])
    else:
        command = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-stats",
            "-i", output_file,
            "-i", input_file,
            "-map", "0:v:0",
            "-map", "1:a:0?",
            "-c:v", encoder_name, "-preset", encoder_preset, "-b:v", "5M",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            final_output,
        ]

    try:
        subprocess.run(command, check=True)
        print(f"Final file generated: {final_output}")
        try:
            os.remove(output_file)
        except Exception:
            pass
    except subprocess.CalledProcessError as e:
        print(f"Error muxing: {e}")


def calculate_mouth_ratio(landmarks):
    """
    Calculate Mouth Aspect Ratio (MAR) using 68-point landmarks (inner lips).
    Indices: 
    Inner Lips: 60-67 (0-indexed 60 to 67)
    Left Corner: 60
    Right Corner: 64
    Top Center: 62
    Bottom Center: 66
    """
    if landmarks is None:
        return 0
    
    # 3D points (x,y,z) or 2D (x,y). We use first 2 cols.
    pts = landmarks.astype(float)
    
    # Simple vertical vs horizontal
    # Vertical
    p62 = pts[62]
    p66 = pts[66]
    h = np.linalg.norm(p62[:2] - p66[:2])
    
    # Horizontal
    p60 = pts[60]
    p64 = pts[64]
    w = np.linalg.norm(p60[:2] - p64[:2])
    
    if w < 1e-6: return 0
    
    return h / w

def generate_short_mediapipe(input_file, output_file, index, face_mode, project_folder, final_folder, face_detection, face_mesh, pose, detection_period=None, dead_zone=40, focus_active_speaker=False, active_speaker_mar=0.03, active_speaker_score_diff=1.5, active_speaker_decay=2.0, camera_transition="smooth", no_face_mode="padding", _preprocessed_input=None, _media_timing=None, min_cut_hold_seconds=3.0):
    try:
        prep_ctx = (
            _prepared_cfr_source(input_file, index, final_folder, timing=_media_timing)
            if _preprocessed_input is None
            else contextlib.nullcontext((_preprocessed_input, _media_timing))
        )
        with prep_ctx as (capture_path, timing):
            if timing is None and _preprocessed_input is not None:
                timing = _probe_media_timing(input_file)

            cap = cv2.VideoCapture(capture_path)
            if not cap.isOpened():
                cap.release()
                print(f"Error opening video: {capture_path}")
                raise RuntimeError(f"Error opening video: {capture_path}")

            out = None
            try:
                fps = _sanitize_fps(cap.get(cv2.CAP_PROP_FPS), timing)
                frame_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                frame_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                
                fourcc = cv2.VideoWriter_fourcc(*'mp4v')
                out = cv2.VideoWriter(output_file, fourcc, fps, (1080, 1920))

                next_detection_frame = 0

                dead_zone_px = _parse_optional_float(dead_zone)
                if dead_zone_px is None:
                    dead_zone_px = 40.0

                last_detected_faces = None
                last_frame_face_positions = None
                last_success_frame = -1000
                max_frames_without_detection = int(3.0 * fps) # 3 seconds timeout

                transition_duration = 0 if camera_transition == "hard_cut" else int(fps)
                transition_frames = []
                faces_activity_state = []
                hold_seconds = max(0.0, float(min_cut_hold_seconds if min_cut_hold_seconds is not None else 3.0))
                last_cut_frame = -int(hold_seconds * fps)
                coordinate_log = []

                for frame_index in range(total_frames):
                    ret, frame = cap.read()
                    if not ret or frame is None:
                        break

                    if frame_index >= next_detection_frame and len(transition_frames) == 0:
                        # Detect ALL faces (up to 2 in our implementation)
                        detections = detect_face_or_body_two_faces(
                            frame,
                            face_detection,
                            face_mesh,
                            pose,
                            allow_pose_fallback=(camera_transition != "hard_cut"),
                        )

                        target_faces = 2 if face_mode == "2" else 1
                        current_detections = []
                        is_stable = False
                        if detections:
                            candidates = None
                            if focus_active_speaker:
                                multi_face_landmarks = None
                                if face_mesh is not None:
                                    try:
                                        frame_rgb = cv2.cvtColor(frame, getattr(cv2, "COLOR_BGR2RGB", 4))
                                        res_mesh = face_mesh.process(frame_rgb)
                                        multi_face_landmarks = getattr(res_mesh, "multi_face_landmarks", None)
                                    except Exception:
                                        multi_face_landmarks = None
                                if hasattr(frame, "shape") and len(frame.shape) >= 2:
                                    h_f, w_f = frame.shape[:2]
                                else:
                                    h_f, w_f = frame_height, frame_width
                                mars = _match_mediapipe_mar_to_bboxes(detections, multi_face_landmarks, w_f, h_f)
                                candidates = [
                                    {
                                        "bbox": det,
                                        "center": get_center_rect(det),
                                        "area": det[2] * det[3],
                                        "mouth_ratio": mars[idx],
                                    }
                                    for idx, det in enumerate(detections)
                                ]
                                faces_activity_state = _update_activity_scores(
                                    candidates,
                                    faces_activity_state,
                                    active_speaker_mar,
                                    active_speaker_decay,
                                )

                            if face_mode == "auto":
                                if len(detections) >= 2:
                                    decided_faces = (
                                        _decide_active_speaker_target_faces(
                                            candidates,
                                            active_speaker_score_diff=active_speaker_score_diff,
                                            area_key="area",
                                        )
                                        if candidates is not None
                                        else None
                                    )
                                    target_faces = decided_faces if decided_faces is not None else 2
                                else:
                                    target_faces = 1

                            if focus_active_speaker and target_faces == 1 and candidates is not None:
                                selected, last_cut_frame = _select_active_speaker_candidate(
                                    candidates,
                                    last_detected_faces,
                                    get_center_rect,
                                    active_speaker_score_diff=active_speaker_score_diff,
                                    dead_zone=dead_zone_px,
                                    camera_transition=camera_transition,
                                    frame_index=frame_index,
                                    last_cut_frame=last_cut_frame,
                                    fps=fps,
                                    area_key="area",
                                    min_cut_hold_seconds=hold_seconds,
                                )
                                if selected is not None:
                                    current_detections = [selected["bbox"]]
                            else:
                                # Sort detections by approximate Area (w*h) descending to pick main faces first
                                detections.sort(key=lambda s: s[2] * s[3], reverse=True)
                                if len(detections) >= target_faces:
                                    current_detections = detections[:target_faces]
                                else:
                                    current_detections = detections[:1]
                                    target_faces = 1

                                if target_faces == 2 and len(current_detections) == 2:
                                    if last_detected_faces is not None and len(last_detected_faces) == 2:
                                        current_detections = sort_by_proximity(current_detections, last_detected_faces, get_center_rect)

                            current_detections, is_stable = _apply_dead_zone(
                                current_detections,
                                last_detected_faces,
                                get_center_rect,
                                dead_zone_px,
                                horizontal_only=(camera_transition == "hard_cut" and len(current_detections) == 1),
                            )
                            if is_stable and (camera_transition == "hard_cut" or transition_duration <= 0 or len(transition_frames) == 0):
                                transition_frames = []
                        elif focus_active_speaker:
                            faces_activity_state = []
                        
                        # Check for stability/lookahead could go here but skipping for brevity unless requested.
                        
                        if current_detections and len(current_detections) == target_faces:
                            if camera_transition == "hard_cut" or transition_duration <= 0:
                                transition_frames = []
                            elif not is_stable and last_frame_face_positions is not None:
                                start_faces = np.array(last_frame_face_positions)
                                end_faces = np.array(current_detections)
                                try:
                                    transition_frames = np.linspace(start_faces, end_faces, transition_duration, dtype=int)
                                except Exception as e:
                                    # Fallback if shapes mismatch unexpectedly
                                    transition_frames = []
                            else:
                                transition_frames = []
                            last_detected_faces = current_detections
                            last_success_frame = frame_index
                        else:
                            pass
                        
                        # Update next detection frame
                        step = _resolve_detection_interval_frames(
                            detection_period,
                            fps,
                            target_faces=target_faces,
                            default_seconds=1.0 if target_faces == 2 else None,
                            default_frames=5,
                        )

                        next_detection_frame = frame_index + step

                    if len(transition_frames) > 0:
                        current_faces = transition_frames[0]
                        transition_frames = transition_frames[1:]
                    elif last_detected_faces is not None and (frame_index - last_success_frame) <= max_frames_without_detection:
                        current_faces = last_detected_faces
                    else:
                        if no_face_mode == "zoom":
                            result = crop_center_zoom(frame)
                        else:
                            result = resize_with_padding(frame)
                        coordinate_log.append({"frame": frame_index, "faces": []})
                        out.write(result)
                        continue

                    last_frame_face_positions = current_faces

                    if hasattr(current_faces, '__len__') and len(current_faces) == 2:
                         result = crop_and_resize_two_faces(frame, current_faces)
                    else:
                         # Ensure it's list of tuples or single tuple? current_faces is list of tuples from detection
                         # If 1 face: [ (x,y,w,h) ]
                         if hasattr(current_faces, '__len__') and len(current_faces) > 0:
                             f = current_faces[0]
                             result = crop_and_resize_single_face(frame, f)
                         else:
                             if no_face_mode == "zoom":
                                 result = crop_center_zoom(frame)
                             else:
                                 result = resize_with_padding(frame)
                    
                    out.write(result)
            finally:
                cap.release()
                if out is not None:
                    out.release()
            
            finalize_video(input_file, output_file, index, fps, project_folder, final_folder, timing_info=timing)

    except Exception as e:
        print(f"Error in MediaPipe processing: {e}")
        raise e # Rethrow to trigger fallback

def generate_short_haar(input_file, output_file, index, project_folder, final_folder, detection_period=None, no_face_mode="padding", _preprocessed_input=None, _media_timing=None):
    """Face detection using OpenCV Haar Cascades."""
    print(f"Processing (Haar Cascade): {input_file}")
    
    prep_ctx = (
        _prepared_cfr_source(input_file, index, final_folder, timing=_media_timing)
        if _preprocessed_input is None
        else contextlib.nullcontext((_preprocessed_input, _media_timing))
    )
    with prep_ctx as (capture_path, timing):
        if timing is None and _preprocessed_input is not None:
            timing = _probe_media_timing(input_file)

        # Load Haar Cascade
        cascade_path = cv2.data.haarcascades + 'haarcascade_frontalface_default.xml'
        face_cascade = cv2.CascadeClassifier(cascade_path)
        if face_cascade.empty():
            print("Error: Could not load Haar Cascade XML. Falling back to center crop.")
            generate_short_fallback(
                input_file,
                output_file,
                index,
                project_folder,
                final_folder,
                no_face_mode=no_face_mode,
                _preprocessed_input=capture_path,
                _media_timing=timing,
            )
            return

        cap = cv2.VideoCapture(capture_path)
        if not cap.isOpened():
            cap.release()
            print(f"Error opening video: {capture_path}")
            raise RuntimeError(f"Error opening video: {capture_path}")

        out = None
        try:
            fps = _sanitize_fps(cap.get(cv2.CAP_PROP_FPS), timing)
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            
            fourcc = cv2.VideoWriter_fourcc(*'mp4v')
            out = cv2.VideoWriter(output_file, fourcc, fps, (1080, 1920))
            
            # Logic copied from generate_short_mediapipe
            detection_interval = _resolve_detection_interval_frames(
                detection_period,
                fps,
                target_faces=1,
                default_seconds=2.0,
            )
            last_detected_faces = None
            last_frame_face_positions = None
            last_success_frame = -1000
            max_frames_without_detection = int(3.0 * fps)

            transition_duration = int(fps) # 1 second smooth transition
            transition_frames = []

            for frame_index in range(total_frames):
                ret, frame = cap.read()
                if not ret or frame is None:
                    break

                if frame_index % detection_interval == 0:
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    faces = face_cascade.detectMultiScale(gray, 1.1, 4)
                    
                    detections = []
                    if len(faces) > 0:
                        # Pick largest face
                        largest_face = max(faces, key=lambda f: f[2] * f[3])
                        # Ensure int type
                        detections = [tuple(map(int, largest_face))]

                    if detections:
                        if last_frame_face_positions is not None:
                            # Simple linear interpolation for smoothing
                            start_faces = np.array(last_frame_face_positions)
                            end_faces = np.array(detections)
                            
                            # Generate transition frames
                            steps = transition_duration
                            transition_frames = []
                            for s in range(steps):
                                t = (s + 1) / steps
                                interp = (1 - t) * start_faces + t * end_faces
                                transition_frames.append(interp.astype(int).tolist()) # Convert back to list of lists/tuples
                        else:
                            transition_frames = []
                        last_detected_faces = detections
                        last_success_frame = frame_index
                    else:
                        pass

                if len(transition_frames) > 0:
                    current_faces = transition_frames[0]
                    transition_frames = transition_frames[1:]
                elif last_detected_faces is not None and (frame_index - last_success_frame) <= max_frames_without_detection:
                    current_faces = last_detected_faces
                else:
                    # No face detected for a while -> Center/Padding fallback
                    if no_face_mode == "zoom":
                        result = crop_center_zoom(frame)
                    else:
                        result = resize_with_padding(frame)
                    out.write(result)
                    continue

                last_frame_face_positions = current_faces
                # haar detections are list containing one tuple (x,y,w,h)
                # current_faces is list of one tuple
                if isinstance(current_faces, list):
                     face_bbox = current_faces[0]
                else:
                     face_bbox = current_faces # Should be handled

                result = crop_and_resize_single_face(frame, face_bbox)
                out.write(result)
        finally:
            cap.release()
            if out is not None:
                out.release()
        
        finalize_video(input_file, output_file, index, fps, project_folder, final_folder, timing_info=timing)

def generate_short_insightface(input_file, output_file, index, project_folder, final_folder, face_mode="auto", detection_period=None, filter_threshold=0.35, two_face_threshold=0.60, confidence_threshold=0.30, dead_zone=40, focus_active_speaker=False, active_speaker_mar=0.03, active_speaker_score_diff=1.5, include_motion=False, active_speaker_motion_deadzone=3.0, active_speaker_motion_sensitivity=0.05, active_speaker_decay=2.0, camera_transition="smooth", no_face_mode="padding", _preprocessed_input=None, _media_timing=None, min_cut_hold_seconds=3.0):
    """Face detection using InsightFace (SOTA)."""
    print(f"Processing (InsightFace): {input_file} | Mode: {face_mode}")
    
    prep_ctx = (
        _prepared_cfr_source(input_file, index, final_folder, timing=_media_timing)
        if _preprocessed_input is None
        else contextlib.nullcontext((_preprocessed_input, _media_timing))
    )
    with prep_ctx as (capture_path, timing):
        if timing is None and _preprocessed_input is not None:
            timing = _probe_media_timing(input_file)

        cap = cv2.VideoCapture(capture_path)
        if not cap.isOpened():
            cap.release()
            print(f"Error opening video: {capture_path}")
            raise RuntimeError(f"Error opening video: {capture_path}")

        out = None
        try:
            fps = _sanitize_fps(cap.get(cv2.CAP_PROP_FPS), timing)
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            frame_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            frame_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    
            # Using mp4v for container, but final mux will fix encoding
            fourcc = cv2.VideoWriter_fourcc(*'mp4v')
            out = cv2.VideoWriter(output_file, fourcc, fps, (1080, 1920))
    
            # Dynamic Interval Logic
            next_detection_frame = 0
    
            dead_zone_px = _parse_optional_float(dead_zone)
            if dead_zone_px is None:
                dead_zone_px = 40.0

            last_detected_faces = None
            last_frame_face_positions = None
            last_success_frame = -1000
            max_frames_without_detection = int(3.0 * fps) # 3 seconds timeout
            hold_seconds = max(0.0, float(min_cut_hold_seconds if min_cut_hold_seconds is not None else 3.0))
            last_cut_frame = -int(hold_seconds * fps)

            transition_duration = 0 if camera_transition == "hard_cut" else 4 # Smooth transition over 4 frames (almost continuous)
            transition_frames = []

            # Current state of face mode (1 or 2)
            # If auto, we decide per detection interval
            current_num_faces_state = 1
            if face_mode == "2":
                current_num_faces_state = 2

            frame_1_face_count = 0
            frame_2_face_count = 0

            buffered_frame = None
    
            # Timeline tracking: list of (frame_index, mode_str)
            # We will compress this later.
            timeline_frames = [] # Store mode for *every written frame* or at least detection points
    
            timeline_frames = [] # Store mode for *every written frame* or at least detection points
            coordinate_log = [] # Store raw face coordinates frame-by-frame
    
            # For Active Speaker Logic
            # Map of "Face ID" to activity score?
            # Since we don't have ID tracker, we blindly assign score to faces based on proximity to previous frame
            # A list of dictionaries: [{'center': (x,y), 'activity': score}, ...]
            faces_activity_state = [] 
    
            for frame_index in range(total_frames):
                if buffered_frame is not None:
                     frame = buffered_frame
                     ret = True
                     buffered_frame = None
                else:
                     ret, frame = cap.read()

                if not ret or frame is None:
                    break

                if frame_index >= next_detection_frame and len(transition_frames) == 0:
                    # Detect faces
                    faces = detect_faces_insightface(frame)
                    if faces:
                        scores = [f"{f.get('det_score',0):.2f}" for f in faces]
                        print(f"DEBUG: Frame {frame_index} | Raw Faces: {len(faces)} | Scores: {scores}")
                    else:
                        pass # print(f"DEBUG: Frame {frame_index} | No Raw Faces")

                    # --- ACTIVITY / SPEAKER DETECTION ---
                    # (Feature currently disabled for stability - relying on simple size checks)
                    last_raw_faces = faces 
                    # ------------------------------------

                    # --- INTELLIGENT FILTERING ---
                    valid_faces = []
                    if faces:
                        # 1. Filter by confidence (Using user threshold)
                        faces = [f for f in faces if f.get('det_score', 0) > confidence_threshold]
                
                        if faces:
                            # Pre-calculate areas and SPEAKER SCORE
                            for f in faces:
                                w = f['bbox'][2] - f['bbox'][0]
                                h = f['bbox'][3] - f['bbox'][1]
                                f['area'] = w * h
                                f['center'] = ((f['bbox'][0] + f['bbox'][2]) / 2, (f['bbox'][1] + f['bbox'][3]) / 2)
                        
                                act = f.get('activity', 0)
                                f['effective_area'] = f['area'] * (1.0 + (act * 0.05))

                            # Find largest face
                            max_area = max(f['area'] for f in faces)
                    
                            # 2. Relative Size Filter
                            valid_faces = [f for f in faces if f['area'] > (filter_threshold * max_area)]
                    
                            if len(valid_faces) < len(faces):
                                print(f"DEBUG: Filtered {len(faces)-len(valid_faces)} small faces. Max Area: {max_area}. Filter Thresh: {filter_threshold}")
                    
                            faces = valid_faces
            
                    # --- ACTIVE SPEAKER UPDATE ---
                    if faces:
                        # 1. Update activity scores for current faces
                        # Simple matching to previous state
                        current_state_map = []
                
                        for f in faces:
                            # Calculate instantaneous openness
                            mar = 0
                            if 'landmark_3d_68' in f:
                                mar = calculate_mouth_ratio(f['landmark_3d_68'])
                            elif 'landmark_2d_106' in f:
                                # Fallback or Todo: map 106 to 68 approximate
                                # 106 indices: 52-71 are lips.
                                # Inner roughly 64-71?
                                # Let's rely on 3d_68 which is standard in buffalo_l
                                pass
                    
                            f['mouth_ratio'] = mar
                            # Heuristic: Ratio > 0.05 implies openish, > 0.1 talk.
                            # Adjust thresholds: 0.03 is common for closed mouth, 0.05 is starting to open.
                    
                            # Log raw MAR for debugging
                            # print(f"DEBUG: Frame {frame_index} Face {i} MAR: {mar:.4f}")
                    
                            is_talking = 1.0 if mar > active_speaker_mar else 0.0 
                    

                    # --- CROWD MODE LOGIC ---
                    # If too many faces, don't even try to track. Fallback to No-Face logic (Zoom/Padding)
                    CROWD_THRESHOLD = 7 
                    # FIX: Use last_raw_faces (before size filtering) so we count background people too!
                    is_crowd = len(last_raw_faces) >= CROWD_THRESHOLD
                    if is_crowd:
                        print(f"DEBUG: Crowd Mode Active! {len(faces)} faces >= {CROWD_THRESHOLD}. Triggering Fallback (No Face Mode).")
                        faces = [] 
                        valid_faces = [] # CAUTION: Must clear strict backup too!
                        # FORCE RESET HISTORY so it doesn't "stick" to the last face found
                        last_detected_faces = None
                        transition_frames = []
                        faces_activity_state = [] 
                        zoom_ema_bbox = None # Reset smoothing too
                    # ---------------------------

                    # Update Activity State - Two Pass for Global Motion Compensation
                    if focus_active_speaker and faces:
                        # Pass 1: Global Motion (Camera Shake) Calculation
                        # We calculate motion for ALL confident faces (before size filtering) to get best global estimate
                        raw_motions = []
                
                        # First, ensure we have a temporary mapping of current faces to history
                        # We do this non-destructively just to get motion values
                        for f in faces:
                            my_c = f['center']
                            best_dist = 9999
                            if faces_activity_state:
                                 for old_s in faces_activity_state:
                                     old_c = old_s['center']
                                     dist = np.sqrt((my_c[0]-old_c[0])**2 + (my_c[1]-old_c[1])**2)
                                     if dist < best_dist:
                                         best_dist = dist
                    
                            if best_dist < 200:
                                f['_raw_motion'] = best_dist
                            else:
                                f['_raw_motion'] = 0.0
                    
                            if include_motion:
                                raw_motions.append(f['_raw_motion'])

                        global_motion = 0.0
                        if include_motion and len(raw_motions) >= 2:
                            global_motion = min(raw_motions)

                        # Pass 2: Update Scores for ALL faces
                        motion_bonuses = []
                        for f in faces:
                            motion_bonus = 0.0
                            if include_motion and faces_activity_state:
                                comp_motion = max(0.0, f.get('_raw_motion', 0.0) - global_motion)
                                f['motion_val'] = comp_motion
                                if comp_motion > active_speaker_motion_deadzone:
                                    motion_bonus = min(2.5, (comp_motion - active_speaker_motion_deadzone) * active_speaker_motion_sensitivity)
                            else:
                                f['motion_val'] = 0.0
                            motion_bonuses.append(motion_bonus)

                        faces_activity_state = _update_activity_scores(
                            faces,
                            faces_activity_state,
                            active_speaker_mar,
                            active_speaker_decay,
                            motion_bonuses=motion_bonuses,
                        )
                    else:
                        faces_activity_state = []

                    faces = valid_faces
            
                    # Decide 1 or 2 faces
                    target_faces = 1
                    if face_mode == "2":
                        target_faces = 2
                    elif face_mode == "auto":
                        if len(faces) >= 2:
                            # Default decision variable
                            decided = False
                    
                            if focus_active_speaker:
                                 faces_by_act = sorted(faces, key=lambda f: f.get('activity_score', 0), reverse=True)
                                 f1 = faces_by_act[0]
                                 f2 = faces_by_act[1]
                                 score1 = f1.get('activity_score', 0)
                                 score2 = f2.get('activity_score', 0)
                         
                                 y1 = f1['center'][1]
                                 y2 = f2['center'][1]
                                 pos1 = "Top" if y1 < y2 else "Bottom"
                                 pos2 = "Top" if y2 < y1 else "Bottom"
                         
                                 print(f"DEBUG: Frame {frame_index} | {pos1} (MAR: {f1.get('mouth_ratio',0):.3f}, Mov: {f1.get('motion_val',0):.1f}, Score: {score1:.1f}) | {pos2} (MAR: {f2.get('mouth_ratio',0):.3f}, Mov: {f2.get('motion_val',0):.1f}, Score: {score2:.1f})")

                                 decided_faces = _decide_active_speaker_target_faces(
                                     faces,
                                     active_speaker_score_diff=active_speaker_score_diff,
                                     area_key="effective_area",
                                 )
                                 if decided_faces == 1:
                                     target_faces = 1
                                     decided = True
                                     print(f"DEBUG: Active Speaker Focus Triggered! Diff ({score1 - score2:.2f}) > Thresh ({active_speaker_score_diff}). Focusing on dominant speaker.")
                                 elif decided_faces == 2:
                                     target_faces = 2
                                     decided = True
                                     print(f"DEBUG: Dual Active Speakers! Both scores > 4.0. Forcing Split Mode.")
                         
                                 # If scores are low (both silent), fallback to size ratio (decided=False) or force 1 if very silent?
                                 # Let's fallback to size.

                            if not decided:
                                # Standard Logic: Check relative sizes (effective area)
                                faces_sorted_temp = sorted(faces, key=lambda f: f.get('effective_area', 0), reverse=True)
                                largest = faces_sorted_temp[0]['effective_area']
                                second = faces_sorted_temp[1]['effective_area']
    
                                # Two-Face Constraint
                                if second > (two_face_threshold * largest):
                                    target_faces = 2
                                else:
                                    target_faces = 1
                        else:
                            target_faces = 1
            
                    # If no faces found effectively after filter
                    if not faces and not valid_faces:
                         # Logic ensures faces = valid_faces already
                         pass
            
                    # -----------------------------
            
                    # Fallback Lookahead: If detection fails or partial
                    # But DO NOT look ahead if we are in Crowd Mode (we explicitly wanted 0 faces)
                    if len(faces) < target_faces and not is_crowd:
                        # Try 1 frame ahead
                        ret2, frame2 = cap.read()
                        if ret2 and frame2 is not None:
                             faces2 = detect_faces_insightface(frame2)
                     
                             # --- Apply same filtering to lookahead ---
                             valid_faces2 = []
                             if faces2:
                                 faces2 = [f for f in faces2 if f.get('det_score', 0) > 0.50]
                                 if faces2:
                                     for f in faces2:
                                         w = f['bbox'][2] - f['bbox'][0]
                                         h = f['bbox'][3] - f['bbox'][1]
                                         f['area'] = w * h
                                         f['center'] = ((f['bbox'][0] + f['bbox'][2]) / 2, (f['bbox'][1] + f['bbox'][3]) / 2)
                                         f['effective_area'] = f['area'] # Default for lookahead
                                     max_area2 = max(f['area'] for f in faces2)
                                     # STRICTER FILTER: threshold of max area
                                     valid_faces2 = [f for f in faces2 if f['area'] > (filter_threshold * max_area2)]
                             faces2 = valid_faces2
                             # ----------------------------------------


                             # If lookahead found what we wanted OR found something better than nothing
                             if len(faces2) >= target_faces:
                                 faces = faces2 # Use lookahead faces for current frame
                             elif len(faces) == 0 and len(faces2) > 0:
                                 faces = faces2 # Better than nothing
                         
                             buffered_frame = frame2 # Store for next iteration

                    detections = []
            
                    if len(faces) >= target_faces:
                        # --- FACE TRACKING / SORTING ---
                        if target_faces == 1 and focus_active_speaker and len(faces) >= 2:
                            selected_face, last_cut_frame = _select_active_speaker_candidate(
                                faces,
                                last_detected_faces,
                                get_center_bbox,
                                active_speaker_score_diff=active_speaker_score_diff,
                                dead_zone=dead_zone_px,
                                camera_transition=camera_transition,
                                frame_index=frame_index,
                                last_cut_frame=last_cut_frame,
                                fps=fps,
                                area_key="effective_area",
                                min_cut_hold_seconds=hold_seconds,
                            )
                            faces_sorted = [selected_face]
                        elif last_detected_faces is not None and len(last_detected_faces) == target_faces:
                           if target_faces == 1:
                               old_center = get_center_bbox(last_detected_faces[0])
                       
                               def sort_score(f):
                                   dist = np.sqrt((f['center'][0] - old_center[0])**2 + (f['center'][1] - old_center[1])**2)
                                   return dist - (f['effective_area'] * 0.0001) 
                       
                               faces_sorted = sorted(faces, key=sort_score)
                           else:
                               faces_sorted = sorted(faces, key=lambda f: f['effective_area'], reverse=True)
                        else:
                           if focus_active_speaker and target_faces == 1:
                                faces_sorted = sorted(faces, key=lambda f: f.get('activity_score', 0), reverse=True)
                           else:
                                faces_sorted = sorted(faces, key=lambda f: f.get('effective_area', 0), reverse=True)
                
                        if target_faces == 2:
                            # Convert [x1, y1, x2, y2] to (x, y, w, h) logic is later
                            # Ensure we have 2 faces
                            f1 = faces_sorted[0]['bbox']
                            f2 = faces_sorted[1]['bbox']
                    
                            if last_detected_faces is not None and len(last_detected_faces) == 2:
                                detections = sort_by_proximity([f1, f2], last_detected_faces, get_center_bbox)
                            else:
                                detections = [f1, f2]
                        
                            current_num_faces_state = 2
                        else:
                            # 1 face
                            detections = [faces_sorted[0]['bbox']]
                            current_num_faces_state = 1
                    else:
                         # If we wanted 2 but found 1, or wanted 1 found 0
                         if len(faces) > 0:
                             # Fallback to 1 face if found at least 1
                             faces_sorted = sorted(faces, key=lambda f: f['effective_area'], reverse=True)
                             detections = [faces_sorted[0]['bbox']]
                             current_num_faces_state = 1
                         else:
                             detections = []

                    if detections:
                        # --- STABILIZATION (DEAD ZONE) ---
                        detections, is_stable = _apply_dead_zone(
                            detections,
                            last_detected_faces,
                            get_center_bbox,
                            dead_zone_px,
                            horizontal_only=(camera_transition == "hard_cut" and len(detections) == 1),
                        )
                        if is_stable:
                            transition_frames = []
                        # ---------------------------------

                        if camera_transition == "hard_cut" or transition_duration <= 0:
                            transition_frames = []
                        elif last_frame_face_positions is not None and len(last_frame_face_positions) == len(detections):
                            # Only transition if we decided to MOVE (i.e., not stable)
                            forced_transition = not is_stable
                            if forced_transition and last_detected_faces is not None and len(detections) == len(last_detected_faces):
                                 arrays_equal = True
                                 for i in range(len(detections)):
                                     if not np.array_equal(detections[i], last_detected_faces[i]):
                                         arrays_equal = False
                                         break
                                 if arrays_equal:
                                     forced_transition = False

                            if not transition_frames and forced_transition:
                                start_faces = np.array(last_frame_face_positions)
                                end_faces = np.array(detections)
                                steps = transition_duration
                                transition_frames = []
                                for s in range(steps):
                                    t = (s + 1) / steps
                                    interp = (1 - t) * start_faces + t * end_faces
                                    transition_frames.append(interp.astype(int).tolist())
                        else:
                            # Reset transition if face count changed or first detect
                            transition_frames = []
                        last_detected_faces = detections
                        last_success_frame = frame_index
                    else:
                        pass


                    # Update next detection frame based on NEW state
                    step = _resolve_detection_interval_frames(
                        detection_period,
                        fps,
                        target_faces=current_num_faces_state,
                        default_seconds=1.0 if current_num_faces_state == 2 else None,
                        default_frames=5,
                    )

                    next_detection_frame = frame_index + step

                if len(transition_frames) > 0:
                    current_faces = transition_frames[0]
                    transition_frames = transition_frames[1:]
                elif last_detected_faces is not None and (frame_index - last_success_frame) <= max_frames_without_detection:
                    current_faces = last_detected_faces
                else:
                    # Fallback for this frame
                    if no_face_mode == "zoom":
                        result = crop_center_zoom(frame)
                    else:
                        result = resize_with_padding(frame)
                    out.write(result)
                    timeline_frames.append((frame_index, "1")) # Fix: Ensure fallback is treated as single face for subs
            
                    # Fix XML Log sync (Empty faces for fallback)
                    coords_entry = {"frame": frame_index, "src_size": [frame_width, frame_height], "faces": []}
                    coordinate_log.append(coords_entry)
            
                    continue

                last_frame_face_positions = current_faces
        
                target_len = len(current_faces)
        
                if target_len == 2:
                     frame_2_face_count += 1
                     # Convert [x1, y1, x2, y2] to (x, y, w, h)
                     f1 = current_faces[0]
                     f2 = current_faces[1]
                     rect1 = (f1[0], f1[1], f1[2]-f1[0], f1[3]-f1[1])
                     rect2 = (f2[0], f2[1], f2[2]-f2[0], f2[3]-f2[1])
                     result = crop_and_resize_two_faces(frame, [rect1, rect2])
                     timeline_frames.append((frame_index, "2"))
                else:
                     frame_1_face_count += 1
                     # 1 face
                     # current_faces[0] is [x1, y1, x2, y2]
                     result = crop_and_resize_insightface(frame, current_faces[0])
                     timeline_frames.append((frame_index, "1"))
             
                # Capture Coordinates (Frame-by-Frame)
                coords_entry = {"frame": frame_index, "src_size": [frame_width, frame_height], "faces": []}
                try:
                    # We want to store [x1, y1, x2, y2, rh] for each face
                    if isinstance(current_faces, (list, tuple)):
                        processed_faces_log = []
                        for f in current_faces:
                            f_list = list(map(int, f[:4])) # Standard bbox
                            # Calculate rh (relative height)
                            face_h = f_list[3] - f_list[1]
                            rh = face_h / float(frame_height)
                            f_list.append(float(f"{rh:.4f}")) # Append as 5th element
                            processed_faces_log.append(f_list)
                        coords_entry["faces"] = processed_faces_log
                
                    elif isinstance(current_faces, np.ndarray):
                        # Similar logic for numpy
                        processed_faces_log = []
                        for f in current_faces:
                            f_list = f[:4].astype(int).tolist()
                            face_h = f_list[3] - f_list[1]
                            rh = face_h / float(frame_height)
                            f_list.append(float(f"{rh:.4f}"))
                            processed_faces_log.append(f_list)
                        coords_entry["faces"] = processed_faces_log
                except: pass
                coordinate_log.append(coords_entry)

                out.write(result)

        finally:
            cap.release()
            if out is not None:
                out.release()
    
        # Compress timeline into segments
        # [(start_time, end_time, mode), ...]
        compressed_timeline = []
        if timeline_frames:
            curr_mode = timeline_frames[0][1]
            start_f = timeline_frames[0][0]
        
            for i in range(1, len(timeline_frames)):
                frame_idx, mode = timeline_frames[i]
                if mode != curr_mode:
                    # End current segment
                    # Convert frame to seconds
                    end_f = timeline_frames[i-1][0]
                    compressed_timeline.append({
                        "start": float(start_f) / fps,
                        "end": float(end_f) / fps, # or frame_idx / fps for continuity
                        "mode": curr_mode
                    })
                    # Start new
                    curr_mode = mode
                    start_f = frame_idx
        
            # Add last
            end_f = timeline_frames[-1][0]
            compressed_timeline.append({
                 "start": float(start_f) / fps,
                 "end": (float(end_f) + 1) / fps,
                 "mode": curr_mode
            })

        v_offset, _ = _compute_av_offsets(timing)
        if v_offset >= 0.001:
            for seg in compressed_timeline:
                seg["start"] = round(seg["start"] + v_offset, 6)
                seg["end"] = round(seg["end"] + v_offset, 6)
    
        # Save timeline JSON
        timeline_file = output_file.replace(".mp4", "_timeline.json")
        try:
            import json
            with open(timeline_file, "w") as f:
                json.dump(compressed_timeline, f)
            print(f"Timeline saved: {timeline_file}")
        except Exception as e:
            print(f"Error saving timeline: {e}")

        # Save Coords JSON
        coords_file = output_file.replace(".mp4", "_coords.json")
        try:
            with open(coords_file, "w") as f:
                json.dump(coordinate_log, f)
            print(f"Face Coordinates saved: {coords_file}")
        except Exception as e:
            print(f"Error saving coords: {e}")

        finalize_video(input_file, output_file, index, fps, project_folder, final_folder, timing_info=timing)
    
        # Return dominant mode logic (or keep 15% rule as overall fallback)
        if frame_2_face_count > (total_frames * 0.15):
            return "2"
        return "1"


def edit(project_folder="tmp", face_model="insightface", face_mode="auto", detection_period=None, filter_threshold=0.35, two_face_threshold=0.60, confidence_threshold=0.30, dead_zone=40, focus_active_speaker=False, active_speaker_mar=0.03, active_speaker_score_diff=1.5, include_motion=False, active_speaker_motion_deadzone=3.0, active_speaker_motion_sensitivity=0.05, active_speaker_decay=2.0, camera_transition="smooth", segments_data=None, no_face_mode="padding", min_cut_hold_seconds=3.0):
    # Lazy init solutions only when needed to avoid AttributeError if import failed partially
    mp_face_detection = None
    mp_face_mesh = None
    mp_pose = None
    
    index = 0
    cuts_folder = os.path.join(project_folder, "cuts")
    final_folder = os.path.join(project_folder, "final")
    os.makedirs(final_folder, exist_ok=True)
    
    face_modes_log = {}
    
    # Priority: User Choice -> Fallbacks
    
    insightface_working = False
    
    # Only init InsightFace if selected or default
    if INSIGHTFACE_AVAILABLE and (face_model == "insightface"):
        try:
            print("Initializing InsightFace...")
            init_insightface()
            insightface_working = True
            print("InsightFace Initialized Successfully.")
        except Exception as e:
            print(f"WARNING: InsightFace Initialization Failed ({e}). Will try MediaPipe.")
            insightface_working = False

    mediapipe_working = False
    use_haar = False
    
    # If insightface failed OR user chose mediapipe, init mediapipe
    should_use_mediapipe = (face_model == "mediapipe") or (face_model == "insightface" and not insightface_working)
    
    if should_use_mediapipe:
        try:
            # Check if solutions is available (it might not be if import failed silently or partial)
            if not hasattr(mp, 'solutions'):
                raise ImportError("mediapipe.solutions not found")
                
            mp_face_detection = mp.solutions.face_detection
            mp_face_mesh = mp.solutions.face_mesh
            mp_pose = mp.solutions.pose
            
            # Try to init with model_selection=0 (Short Range) as a smoketest
            with mp_face_detection.FaceDetection(model_selection=0, min_detection_confidence=0.5) as fd:
                pass
            mediapipe_working = True
            print("MediaPipe Initialized Successfully.")
        except Exception as e:
            print(f"WARNING: MediaPipe Initialization Failed ({e}). Switching to OpenCV Haar Cascade.")
            mediapipe_working = False
            use_haar = True
    
    # Logic for MediaPipe replaced by dynamic pass
    # mp_num_faces = 2 if face_mode == "2" else 1  

    import glob
    found_files = sorted(glob.glob(os.path.join(cuts_folder, "*_original_scale.mp4")))

    if not found_files:
        print(f"No files found in {cuts_folder}.")
        # Try finding lookahead in case listdir failed? No, glob is fine.
        return

    for input_file in found_files:
        input_filename = os.path.basename(input_file)
        
        # Extract Index
        index = 0
        try:
             parts = input_filename.split('_')
             if parts[0].isdigit(): index = int(parts[0])
             elif input_filename.startswith("output"): # output000
                 idx_str = input_filename[6:9]
                 if idx_str.isdigit(): index = int(idx_str)
        except: pass
        
        output_file = os.path.join(final_folder, f"temp_video_no_audio_{index}.mp4")

        # Determine Final Name (Title)
        base_name_final = input_filename.replace("_original_scale.mp4", "")
        # If legacy name, try to improve it
        if input_filename.startswith("output") and segments_data and index < len(segments_data):
             title = segments_data[index].get("title", f"Segment_{index}")
             safe_title = "".join([c for c in title if c.isalnum() or c in " _-"]).strip().replace(" ", "_")[:60]
             base_name_final = f"{index:03d}_{safe_title}"

        if os.path.exists(input_file):
            success = False
            detected_mode = "1" # Default if detection fails or fallback

            with _prepared_cfr_source(input_file, index, final_folder) as (capture_file, timing):
                # 1. Try InsightFace
                if insightface_working:
                    try:
                        # Capture returned mode
                        res = generate_short_insightface(input_file, output_file, index, project_folder, final_folder, face_mode=face_mode, detection_period=detection_period, 
                                                         filter_threshold=filter_threshold, two_face_threshold=two_face_threshold, confidence_threshold=confidence_threshold, dead_zone=dead_zone, focus_active_speaker=focus_active_speaker,
                                                         active_speaker_mar=active_speaker_mar, active_speaker_score_diff=active_speaker_score_diff, include_motion=include_motion,
                                                         active_speaker_motion_deadzone=active_speaker_motion_deadzone,
                                                         active_speaker_motion_sensitivity=active_speaker_motion_sensitivity,
                                                         active_speaker_decay=active_speaker_decay,
                                                         camera_transition=camera_transition,
                                                         no_face_mode=no_face_mode,
                                                         min_cut_hold_seconds=min_cut_hold_seconds,
                                                         _preprocessed_input=capture_file,
                                                         _media_timing=timing)
                        if res: detected_mode = res
                        success = True
                    except Exception as e:
                        import traceback
                        traceback.print_exc()
                        print(f"InsightFace processing failed for {input_filename}: {e}")
                        print("Falling back to MediaPipe/Haar...")
                
                # 2. Try MediaPipe if InsightFace failed or not available
                if not success and mediapipe_working:
                    try:
                        with mp_face_detection.FaceDetection(model_selection=1, min_detection_confidence=0.2) as face_detection, \
                             mp_face_mesh.FaceMesh(static_image_mode=False, max_num_faces=2, refine_landmarks=True, min_detection_confidence=0.2, min_tracking_confidence=0.2) as face_mesh, \
                             mp_pose.Pose(static_image_mode=False, min_detection_confidence=0.5, min_tracking_confidence=0.5) as pose:
                            
                            generate_short_mediapipe(
                                input_file, output_file, index, face_mode, project_folder, final_folder,
                                face_detection, face_mesh, pose,
                                detection_period=detection_period,
                                dead_zone=dead_zone,
                                focus_active_speaker=focus_active_speaker,
                                active_speaker_mar=active_speaker_mar,
                                active_speaker_score_diff=active_speaker_score_diff,
                                active_speaker_decay=active_speaker_decay,
                                camera_transition=camera_transition,
                                no_face_mode=no_face_mode,
                                min_cut_hold_seconds=min_cut_hold_seconds,
                                _preprocessed_input=capture_file,
                                _media_timing=timing,
                            )
                            # We don't easily know detected mode here without return, assuming '1' or '2' based on last frame? 
                            # Ideally function should return as well.
                            detected_mode = "1" # Placeholder, user didn't complain about stats.
                            # detected_mode = str(mp_num_faces) # Error fix: mp_num_faces not defined
                            if face_mode == "2":
                                detected_mode = "2"
                        success = True
                    except Exception as e:
                         print(f"MediaPipe processing failed (fallback): {e}")
                
                # 3. Try Haar if others failed
                if not success and (use_haar or (not mediapipe_working and not insightface_working)):
                     try:
                        print("Attempts with Haar Cascade...")
                        generate_short_haar(input_file, output_file, index, project_folder, final_folder, detection_period=detection_period, no_face_mode=no_face_mode, _preprocessed_input=capture_file, _media_timing=timing)
                        success = True
                     except Exception as e2:
                        print(f"Haar fallback also failed: {e2}")

                # 4. Last Resort: Center Crop
                if not success:
                    generate_short_fallback(input_file, output_file, index, project_folder, final_folder, no_face_mode=no_face_mode, _preprocessed_input=capture_file, _media_timing=timing)
                    detected_mode = "1"
                    success = True
            
            # Save mode
            face_modes_log[f"output{str(index).zfill(3)}"] = detected_mode

        if success:
             try:
                 new_mp4_name = f"{base_name_final}.mp4"
                 new_mp4_path = os.path.join(final_folder, new_mp4_name)
                 
                 # Source is what finalize_video created
                 # finalize_video creates `final-output{index}_processed.mp4`
                 generated_mp4_name = f"final-output{str(index).zfill(3)}_processed.mp4"
                 generated_mp4_path = os.path.join(final_folder, generated_mp4_name)
                 
                 # 1. Rename MP4
                 if os.path.exists(generated_mp4_path):
                     if os.path.exists(new_mp4_path): os.remove(new_mp4_path)
                     os.rename(generated_mp4_path, new_mp4_path)
                     print(f"Renamed Output to Title: {new_mp4_name}")
                     
                     # 2. Rename JSON Subtitle (if exists and hasn't been renamed by cut_segments)
                     subs_folder = os.path.join(project_folder, "subs")
                     
                     # Check if legacy name exists
                     old_json_name = f"final-output{str(index).zfill(3)}_processed.json"
                     old_json_path = os.path.join(subs_folder, old_json_name)
                     
                     new_json_name = f"{base_name_final}_processed.json"
                     new_json_path = os.path.join(subs_folder, new_json_name)
                     
                     if os.path.exists(old_json_path):
                         if os.path.exists(new_json_path): os.remove(new_json_path)
                         os.rename(old_json_path, new_json_path)
                         print(f"Renamed Subtitles to Title: {new_json_name}")
                         
                     # 3. Rename Timeline JSON
                     # Timeline is temp_video_no_audio_{index}_timeline.json (created by generate_short...)
                     old_timeline_name = f"temp_video_no_audio_{index}_timeline.json"
                     old_timeline_path = os.path.join(final_folder, old_timeline_name)
                     
                     new_timeline_name = f"{base_name_final}_timeline.json"
                     new_timeline_path = os.path.join(final_folder, new_timeline_name)
                     
                     if os.path.exists(old_timeline_path):
                         if os.path.exists(new_timeline_path): os.remove(new_timeline_path)
                         os.rename(old_timeline_path, new_timeline_path)
                         print(f"Renamed Timeline to Title: {new_timeline_name}")

                     # Inject hook_title into timeline JSON for downstream subtitle/header rendering
                     if os.path.exists(new_timeline_path):
                         try:
                             seg_hook = None
                             if segments_data and index < len(segments_data):
                                 seg_hook = segments_data[index].get("hook_title") or segments_data[index].get("title")
                             if seg_hook:
                                 with open(new_timeline_path, "r", encoding="utf-8") as tf:
                                     tl_content = json.load(tf)
                                 if isinstance(tl_content, list):
                                     for item in tl_content:
                                         if isinstance(item, dict):
                                             item["hook_title"] = str(seg_hook).strip().upper()
                                     with open(new_timeline_path, "w", encoding="utf-8") as tf:
                                         json.dump(tl_content, tf, indent=2)
                         except Exception:
                             pass
                         
                     # 4. Rename Coords JSON
                     old_coords_name = f"temp_video_no_audio_{index}_coords.json"
                     old_coords_path = os.path.join(final_folder, old_coords_name)
                     
                     new_coords_name = f"{base_name_final}_coords.json"
                     new_coords_path = os.path.join(final_folder, new_coords_name)
                     
                     if os.path.exists(old_coords_path):
                         if os.path.exists(new_coords_path): os.remove(new_coords_path)
                         os.rename(old_coords_path, new_coords_path)
                         print(f"Renamed Coords to Title: {new_coords_name}")
                         
             except Exception as e:
                 print(f"Warning: Could not rename file with title: {e}") 
        
    # Save Face Modes to JSON for subtitle usage
    modes_file = os.path.join(project_folder, "face_modes.json")
    try:
        import json
        with open(modes_file, "w") as f:
            json.dump(face_modes_log, f)
        print(f"Detect Stats saved: {modes_file}")
    except Exception as e:
        print(f"Error saving face modes: {e}")

if __name__ == "__main__":
    edit()