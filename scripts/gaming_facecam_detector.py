import os
import math
import time
import shutil
import tempfile
import subprocess
import logging
from pathlib import Path
from typing import List, Dict, Tuple, Optional, Any

logger = logging.getLogger(__name__)

FACECAM_QUADRANTS: Dict[str, str] = {
    "top-right": "0.68,0.05,0.28,0.22",
    "top-left": "0.04,0.05,0.28,0.22",
    "bottom-left": "0.04,0.72,0.28,0.22",
    "bottom-right": "0.68,0.72,0.28,0.22",
}
DEFAULT_FACECAM_BOX = FACECAM_QUADRANTS["top-right"]

DEFAULT_FUSE_QUADRANT_DEADLINE_SEC = 60.0
DEFAULT_FUSE_REACTIONS_DEADLINE_SEC = 180.0
DEFAULT_FUSE_WINDOW_TIMEOUT_SEC = 45

_CACHED_CUDA_ORT: Optional[bool] = None


def _has_cuda_onnxruntime() -> bool:
    """Checks once whether onnxruntime exposes CUDAExecutionProvider and its shared lib loads."""
    global _CACHED_CUDA_ORT
    if _CACHED_CUDA_ORT is not None:
        return _CACHED_CUDA_ORT
    try:
        import ctypes
        import sys
        import onnxruntime as ort

        if "CUDAExecutionProvider" not in ort.get_available_providers():
            _CACHED_CUDA_ORT = False
            return _CACHED_CUDA_ORT

        ort_file = getattr(ort, "__file__", None)
        if not isinstance(ort_file, (str, os.PathLike)):
            logger.warning(
                "onnxruntime reports CUDAExecutionProvider but __file__ is unavailable; falling back to CPU."
            )
            _CACHED_CUDA_ORT = False
            return _CACHED_CUDA_ORT

        if sys.platform == "win32":
            lib_name = "onnxruntime_providers_cuda.dll"
        elif sys.platform == "darwin":
            lib_name = "libonnxruntime_providers_cuda.dylib"
        else:
            lib_name = "libonnxruntime_providers_cuda.so"

        lib_path = Path(ort_file).resolve().parent / "capi" / lib_name
        if not lib_path.is_file():
            logger.warning(
                "onnxruntime reports CUDAExecutionProvider but provider library not found: %s; falling back to CPU.",
                lib_path,
            )
            _CACHED_CUDA_ORT = False
            return _CACHED_CUDA_ORT

        try:
            if sys.platform != "win32" and hasattr(ctypes, "RTLD_GLOBAL"):
                shared_lib = lib_path.parent / "libonnxruntime_providers_shared.so"
                if shared_lib.is_file():
                    ctypes.CDLL(str(shared_lib), mode=ctypes.RTLD_GLOBAL)
            ctypes.CDLL(str(lib_path))
        except OSError as exc:
            logger.warning(
                "onnxruntime CUDAExecutionProvider library failed to load (%s): %s; falling back to CPU.",
                lib_path,
                exc,
            )
            _CACHED_CUDA_ORT = False
            return _CACHED_CUDA_ORT

        _CACHED_CUDA_ORT = True
    except Exception as exc:
        logger.warning("onnxruntime CUDA probe failed: %s; falling back to CPU.", exc)
        _CACHED_CUDA_ORT = False
    return _CACHED_CUDA_ORT


def _load_haar_cascade(cv2: Any) -> Any:
    """Loads OpenCV's frontal-face Haar cascade if available."""
    if hasattr(cv2, "CascadeClassifier") and hasattr(cv2, "data") and hasattr(cv2.data, "haarcascades"):
        cascade_path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
        if os.path.exists(cascade_path):
            try:
                return cv2.CascadeClassifier(cascade_path)
            except Exception:
                return None
    return None


def is_remote_or_fuse_path(video_path: Optional[str]) -> bool:
    """
    Checks if a video file path resides on a remote or FUSE filesystem
    (such as Google Drive on Google Colab under /content/drive or /mnt/drive).
    """
    if not video_path or not isinstance(video_path, str):
        return False
    norm_path = video_path.replace("\\", "/")
    if norm_path.startswith(("/content/drive", "/mnt/drive")):
        return True
    try:
        resolved = str(Path(norm_path).resolve()).replace("\\", "/")
        if resolved.startswith(("/content/drive", "/mnt/drive")):
            return True
    except Exception:
        pass
    return False


def _compute_scratch_timeout(max_timestamp: Optional[float]) -> int:
    """
    Computes a bounded FFmpeg scratch-extraction timeout (seconds) from max_timestamp.
    """
    if max_timestamp is not None and max_timestamp >= 0:
        return min(600, max(120, int(round(60.0 + max_timestamp * 0.15))))
    return 300


def _unlink_quietly(path: Optional[str]) -> None:
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except Exception:
            pass


def _get_env_float(name: str, default: float, min_value: float = 0.1) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    val = _safe_float(raw, None)
    if val is None or val <= 0.0:
        return default
    return max(min_value, val)


def _get_env_int(name: str, default: int, min_value: int = 5) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    val = _safe_float(raw, None)
    if val is None or val <= 0.0:
        return default
    return max(min_value, int(round(val)))


def _resolve_scratch_dir_and_check_space(min_free_bytes: int = 50 * 1024 * 1024) -> Optional[str]:
    """Resolves writable local scratch directory and verifies minimum free disk space."""
    scratch_dir = "/tmp/antigravity"
    if not (os.path.exists(scratch_dir) and os.path.isdir(scratch_dir) and os.access(scratch_dir, os.W_OK)):
        scratch_dir = tempfile.gettempdir()

    try:
        free_bytes = shutil.disk_usage(scratch_dir).free
        if free_bytes < min_free_bytes:
            logger.warning(
                f"Insufficient disk space in {scratch_dir} ({free_bytes} bytes free < {min_free_bytes} required). "
                f"Skipping scratch video extraction."
            )
            return None
    except Exception as e:
        logger.warning(f"Failed to check disk space in {scratch_dir}: {e}")
        return None

    return scratch_dir


def _build_scratch_ffmpeg_attempts() -> List[Tuple[List[str], str, str, List[str]]]:
    """Builds deduplicated HW/CPU FFmpeg decode+encode attempt list without mutating global caches."""
    # Lazy imports avoid circular import with scripts.gaming_split.
    # Never mutate _CACHED_ENCODER or _CACHED_HWACCEL on per-VOD scratch failures.
    try:
        from scripts.gaming_split import get_best_hwaccel
        hwaccel_args = list(get_best_hwaccel() or [])
    except Exception as e:
        logger.warning(f"Failed to probe HW accel for scratch extraction; using CPU decode: {e}")
        hwaccel_args = []

    try:
        from scripts.gaming_split import get_best_encoder
        codec, preset, _ = get_best_encoder()
    except Exception as e:
        logger.warning(f"Failed to probe encoder for scratch extraction; using libx264: {e}")
        codec, preset = "libx264", "ultrafast"

    cpu_codec, cpu_preset, cpu_extra = "libx264", "ultrafast", ["-crf", "28"]
    # Cap HW scratch bitrate at 1M for 640px disk safety across NVENC/AMF/QSV.
    hw_extra = ["-b:v", "1M"]
    use_cuda = bool(hwaccel_args)

    raw_attempts: List[Tuple[List[str], str, str, List[str]]] = []
    if use_cuda and codec != "libx264":
        raw_attempts.append((hwaccel_args, codec, preset, hw_extra))
    if codec != "libx264":
        raw_attempts.append(([], codec, preset, hw_extra))
    if use_cuda and codec == "libx264":
        raw_attempts.append((hwaccel_args, cpu_codec, cpu_preset, cpu_extra))
    raw_attempts.append(([], cpu_codec, cpu_preset, cpu_extra))

    attempts: List[Tuple[List[str], str, str, List[str]]] = []
    seen = set()
    for att in raw_attempts:
        key = (tuple(att[0]), att[1], att[2], tuple(att[3]))
        if key not in seen:
            seen.add(key)
            attempts.append(att)

    return attempts


def _run_ffmpeg_scratch_crop(
    video_path: str,
    facecam_box_str: str,
    output_path: str,
    timeout_sec: int,
    start_sec: Optional[float] = None,
    duration_sec: Optional[float] = None,
    max_timestamp: Optional[float] = None,
    attempts: Optional[List[Tuple[List[str], str, str, List[str]]]] = None,
    log_prefix: str = "SCRATCH",
    deadline: Optional[float] = None,
) -> Tuple[bool, bool]:
    """
    Runs FFmpeg crop+scale into output_path across fallback attempts.
    Returns (ok, fatal_or_timeout).
    """
    try:
        from scripts.gaming_split import parse_normalized_box
        x_norm, y_norm, w_norm, h_norm = parse_normalized_box(facecam_box_str)
    except Exception:
        x_norm, y_norm, w_norm, h_norm = 0.0, 0.0, 0.5, 0.5

    eff_attempts = attempts if attempts is not None else _build_scratch_ffmpeg_attempts()

    vf_filter = (
        f"crop=trunc(iw*{w_norm}/2)*2:trunc(ih*{h_norm}/2)*2:"
        f"trunc(iw*{x_norm}/2)*2:trunc(ih*{y_norm}/2)*2,"
        f"scale='min(640,iw)':-2"
    )

    last_err: Optional[Exception] = None
    sparse_mode = start_sec is not None and duration_sec is not None
    for idx, (att_hwaccel, att_codec, att_preset, att_extra) in enumerate(eff_attempts, start=1):
        attempt_timeout = timeout_sec
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                print(
                    f"[{log_prefix}] Warning: Wall-clock deadline exceeded before attempt "
                    f"{idx}/{len(eff_attempts)}; aborting extraction.",
                    flush=True,
                )
                _unlink_quietly(output_path)
                return False, True
            attempt_timeout = max(1, min(timeout_sec, int(math.ceil(remaining))))

        cmd = ["ffmpeg", "-y"]
        if att_hwaccel:
            # Place hwaccel before -i; omit -hwaccel_output_format cuda because crop/scale are CPU filters.
            cmd.extend(att_hwaccel)
        if sparse_mode:
            cmd.extend(["-ss", f"{start_sec:.2f}", "-i", video_path, "-t", f"{duration_sec:.2f}"])
        else:
            cmd.extend(["-i", video_path])
            if max_timestamp is not None and max_timestamp >= 0:
                cmd.extend(["-to", str(round(max_timestamp + 2.0, 2))])
        cmd.extend([
            "-vf", vf_filter,
            "-c:v", att_codec,
            "-preset", att_preset,
            *att_extra,
            "-an", "-sn", "-dn",
            output_path,
        ])

        try:
            subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=True,
                timeout=attempt_timeout,
            )
            last_err = None
            break
        except subprocess.CalledProcessError as e:
            last_err = e
            _unlink_quietly(output_path)
            mode = f"{' '.join(att_hwaccel)}+{att_codec}" if att_hwaccel else f"cpu+{att_codec}"
            logger.warning(
                f"Scratch extraction attempt {idx}/{len(eff_attempts)} ({mode}) "
                f"failed for {video_path}: {e}"
            )
            retry_note = "retrying next attempt..." if idx < len(eff_attempts) else "no attempts left."
            print(f"[{log_prefix}] Attempt {idx}/{len(eff_attempts)} ({mode}) failed; {retry_note}", flush=True)
            continue
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
            logger.warning(f"Failed to extract facecam scratch video from {video_path}: {e}")
            print(f"[{log_prefix}] Extraction failed ({type(e).__name__}: {e}).", flush=True)
            _unlink_quietly(output_path)
            return False, True

    if last_err is not None:
        _unlink_quietly(output_path)
        return False, False

    if not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
        logger.warning(f"Scratch video was not created or is empty: {output_path}")
        _unlink_quietly(output_path)
        return False, False

    return True, False


def _merge_facecam_windows(
    clean_ts: List[float],
    pad_before: float = 0.5,
    pad_after: float = 1.0,
) -> List[Tuple[float, float, List[float]]]:
    """
    Converts candidate timestamps into padded [start, end] extraction windows,
    clamping start to 0.0 and merging overlapping/touching windows.
    """
    if not clean_ts:
        return []

    ordered_ts = sorted(set(clean_ts))
    windows: List[Tuple[float, float, List[float]]] = []
    for ts in ordered_ts:
        win_start = max(0.0, round(ts - pad_before, 2))
        win_end = round(ts + pad_after, 2)
        if windows and win_start <= windows[-1][1]:
            cur_start, cur_end, cur_ts = windows[-1]
            cur_ts.append(ts)
            windows[-1] = (cur_start, max(cur_end, win_end), cur_ts)
        else:
            windows.append((win_start, win_end, [ts]))
    return windows


def _extract_facecam_window_clip(
    video_path: str,
    facecam_box_str: str,
    start_sec: float,
    duration_sec: float,
    timeout_sec: int,
    scratch_dir: Optional[str] = None,
    attempts: Optional[List[Tuple[List[str], str, str, List[str]]]] = None,
    deadline: Optional[float] = None,
) -> Optional[str]:
    """
    Extracts a short cropped facecam window clip into local scratch storage.
    Returns the temp clip path on success, or None on failure/timeout/low space.
    """
    eff_scratch_dir = scratch_dir if scratch_dir is not None else _resolve_scratch_dir_and_check_space()
    if not eff_scratch_dir:
        return None

    win_path: Optional[str] = None
    try:
        temp_file = tempfile.NamedTemporaryFile(
            suffix=".mp4",
            prefix="facecam_win_",
            dir=eff_scratch_dir,
            delete=False,
        )
        win_path = temp_file.name
        temp_file.close()

        ok, _fatal = _run_ffmpeg_scratch_crop(
            video_path=video_path,
            facecam_box_str=facecam_box_str,
            output_path=win_path,
            timeout_sec=max(1, int(timeout_sec)),
            start_sec=max(0.0, float(start_sec)),
            duration_sec=max(0.1, float(duration_sec)),
            attempts=attempts,
            log_prefix="FACECAM-WIN",
            deadline=deadline,
        )
        if not ok:
            _unlink_quietly(win_path)
            return None
        return win_path
    except Exception as e:
        logger.warning(f"Failed to extract facecam window clip from {video_path}: {e}")
        _unlink_quietly(win_path)
        return None


def extract_facecam_scratch_video(
    video_path: str,
    facecam_box_str: str,
    max_timestamp: Optional[float] = None,
    min_free_bytes: int = 50 * 1024 * 1024,
) -> Optional[str]:
    """
    Pre-extracts low-resolution facecam quadrant into a local scratch video file.
    Returns the path to the scratch file, or None if extraction fails or space is low.
    """
    scratch_dir = _resolve_scratch_dir_and_check_space(min_free_bytes)
    if not scratch_dir:
        return None

    attempts = _build_scratch_ffmpeg_attempts()
    timeout_sec = _compute_scratch_timeout(max_timestamp)
    t0 = time.monotonic()
    target_label = f"{round(max_timestamp + 2.0, 2)}s" if max_timestamp is not None and max_timestamp >= 0 else "full"
    print(
        f"[SCRATCH] Starting extraction (target={target_label}, timeout={timeout_sec}s, attempts={len(attempts)})...",
        flush=True,
    )

    scratch_path = None
    try:
        temp_file = tempfile.NamedTemporaryFile(
            suffix=".mp4",
            prefix="facecam_scratch_",
            dir=scratch_dir,
            delete=False,
        )
        scratch_path = temp_file.name
        temp_file.close()

        ok, _fatal = _run_ffmpeg_scratch_crop(
            video_path=video_path,
            facecam_box_str=facecam_box_str,
            output_path=scratch_path,
            timeout_sec=timeout_sec,
            max_timestamp=max_timestamp,
            attempts=attempts,
            log_prefix="SCRATCH",
        )
        elapsed = time.monotonic() - t0
        if not ok:
            print(f"[SCRATCH] Extraction failed after {elapsed:.1f}s.", flush=True)
            _unlink_quietly(scratch_path)
            return None

        size_mb = os.path.getsize(scratch_path) / (1024.0 * 1024.0)
        print(f"[SCRATCH] Extraction complete ({size_mb:.2f} MB in {elapsed:.1f}s).", flush=True)
        return scratch_path

    except Exception as e:
        logger.warning(f"Failed to extract facecam scratch video from {video_path}: {e}")
        print(f"[SCRATCH] Extraction failed ({type(e).__name__}: {e}).", flush=True)
        _unlink_quietly(scratch_path)
        return None


def auto_detect_facecam_quadrant(
    video_path: str,
    sample_frames: int = 5,
    min_votes: int = 1,
    deadline_sec: Optional[float] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """
    Detects which quadrant the streamer facecam is located in by sampling keyframes.
    Returns (quadrant_name, normalized_box_string) or (None, None) if no facecam detected or on error.
    """
    fallback: Tuple[Optional[str], Optional[str]] = (None, None)
    if not video_path or not os.path.exists(video_path):
        return fallback

    try:
        import cv2
    except ImportError:
        return fallback

    is_fuse = is_remote_or_fuse_path(video_path)
    if deadline_sec is not None and deadline_sec > 0:
        eff_deadline_sec: Optional[float] = float(deadline_sec)
    elif is_fuse:
        eff_deadline_sec = _get_env_float("FACECAM_QUADRANT_DEADLINE_SEC", DEFAULT_FUSE_QUADRANT_DEADLINE_SEC)
    else:
        eff_deadline_sec = None

    cap = None
    try:
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return fallback

        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        if total_frames <= 0 or width <= 0 or height <= 0:
            cap.release()
            return fallback

        num_samples = max(1, sample_frames)
        step = total_frames / (num_samples + 1)
        frame_indices = [int((i + 1) * step) for i in range(num_samples)]

        start_time = time.monotonic()
        deadline = (start_time + eff_deadline_sec) if eff_deadline_sec is not None else None
        mode_label = "FUSE" if is_fuse else "local"
        deadline_label = f"{eff_deadline_sec:.1f}s" if eff_deadline_sec is not None else "none"
        print(
            f"[FACECAM-AUTO] Scanning {num_samples} sample frame(s) "
            f"(total={total_frames}, mode={mode_label}, deadline={deadline_label})...",
            flush=True,
        )

        use_cuda_ort = _has_cuda_onnxruntime()
        face_cascade = None
        haar_attempted = False
        insight_app = None

        if use_cuda_ort:
            try:
                from scripts.face_detection_insightface import init_insightface
                insight_app = init_insightface()
            except Exception:
                insight_app = None
        else:
            face_cascade = _load_haar_cascade(cv2)
            haar_attempted = True
            if face_cascade is None:
                try:
                    from scripts.face_detection_insightface import init_insightface
                    insight_app = init_insightface()
                except Exception:
                    insight_app = None

        def _detect_with_haar(frame: Any) -> List[Tuple[float, float]]:
            centers: List[Tuple[float, float]] = []
            if face_cascade is None:
                return centers
            try:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                det_faces = face_cascade.detectMultiScale(gray, 1.1, 3, minSize=(20, 20))
                for fx, fy, fw, fh in det_faces:
                    cx = (fx + fw / 2.0) / width
                    cy = (fy + fh / 2.0) / height
                    centers.append((cx, cy))
            except Exception:
                pass
            return centers

        def _detect_with_insightface(frame: Any) -> List[Tuple[float, float]]:
            centers: List[Tuple[float, float]] = []
            if insight_app is None:
                return centers
            try:
                faces = insight_app.get(frame)
                for f in faces:
                    cx = ((f.bbox[0] + f.bbox[2]) / 2.0) / width
                    cy = ((f.bbox[1] + f.bbox[3]) / 2.0) / height
                    centers.append((cx, cy))
            except Exception:
                pass
            return centers

        votes: Dict[str, int] = {"top-right": 0, "top-left": 0, "bottom-left": 0, "bottom-right": 0}
        timed_out = False

        for sample_idx, f_idx in enumerate(frame_indices, start=1):
            if deadline is not None:
                now = time.monotonic()
                if now >= deadline:
                    elapsed = now - start_time
                    print(
                        f"[FACECAM-AUTO] Warning: Wall-clock deadline reached "
                        f"({elapsed:.1f}s/{eff_deadline_sec:.1f}s) at sample {sample_idx}/{num_samples}; stopping early.",
                        flush=True,
                    )
                    timed_out = True
                    break

            cap.set(cv2.CAP_PROP_POS_FRAMES, min(f_idx, total_frames - 1))
            ret, frame = cap.read()
            if not ret or frame is None:
                print(
                    f"[FACECAM-AUTO] Sample {sample_idx}/{num_samples} (frame {f_idx}): unreadable frame.",
                    flush=True,
                )
                continue

            if use_cuda_ort:
                detected_centers = _detect_with_insightface(frame)
                if not detected_centers:
                    if not haar_attempted:
                        face_cascade = _load_haar_cascade(cv2)
                        haar_attempted = True
                    detected_centers = _detect_with_haar(frame)
            else:
                detected_centers = _detect_with_haar(frame)
                if not detected_centers:
                    detected_centers = _detect_with_insightface(frame)

            print(
                f"[FACECAM-AUTO] Sample {sample_idx}/{num_samples} (frame {f_idx}): {len(detected_centers)} face(s).",
                flush=True,
            )

            for cx, cy in detected_centers:
                if cx >= 0.5 and cy < 0.5:
                    votes["top-right"] += 1
                elif cx < 0.5 and cy < 0.5:
                    votes["top-left"] += 1
                elif cx < 0.5 and cy >= 0.5:
                    votes["bottom-left"] += 1
                else:
                    votes["bottom-right"] += 1

        cap.release()
        total_elapsed = time.monotonic() - start_time
        status_label = "timed out" if timed_out else "complete"
        max_votes = max(votes.values())
        if max_votes >= min_votes and max_votes > 0:
            winner = max(votes, key=votes.get)
            print(
                f"[FACECAM-AUTO] Scan {status_label} in {total_elapsed:.1f}s: winner={winner} (votes={max_votes}).",
                flush=True,
            )
            return winner, FACECAM_QUADRANTS[winner]

        print(
            f"[FACECAM-AUTO] Scan {status_label} in {total_elapsed:.1f}s: no quadrant met min_votes={min_votes}.",
            flush=True,
        )
        return fallback
    except Exception:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
        return fallback


def auto_detect_facecam_box(
    video_path: str,
    sample_frames: int = 5,
    min_votes: int = 1,
) -> Optional[str]:
    """
    Returns normalized facecam crop box string for video_path by detecting face quadrant,
    or None if no facecam detected.
    """
    _quadrant, box_str = auto_detect_facecam_quadrant(
        video_path, sample_frames=sample_frames, min_votes=min_votes
    )
    return box_str
def _safe_float(val: Any, default: Optional[float] = 0.0) -> Optional[float]:
    """Safely converts input to float, guarding against None, bool, NaN, and Inf."""
    if val is None or isinstance(val, bool):
        return default
    try:
        res = float(val)
        if math.isnan(res) or math.isinf(res):
            return default
        return res
    except (ValueError, TypeError):
        return default

def compute_mouth_aspect_ratio(landmarks: List[Tuple[float, float]]) -> float:
    """
    Computes Mouth Aspect Ratio (MAR) from 4 or 5 landmark coordinates:
    landmarks[0]: left corner, landmarks[1]: right corner,
    landmarks[2]: top lip, landmarks[3]: bottom lip.
    MAR = height / width.
    """
    if landmarks is None:
        return 0.0

    try:
        if len(landmarks) < 4:
            return 0.0
        left = landmarks[0]
        right = landmarks[1]
        top = landmarks[2]
        bottom = landmarks[3]

        lx = _safe_float(left[0], None)
        ly = _safe_float(left[1], None)
        rx = _safe_float(right[0], None)
        ry = _safe_float(right[1], None)
        tx = _safe_float(top[0], None)
        ty = _safe_float(top[1], None)
        bx = _safe_float(bottom[0], None)
        by = _safe_float(bottom[1], None)

        if None in (lx, ly, rx, ry, tx, ty, bx, by):
            return 0.0

        width = math.sqrt((rx - lx) ** 2 + (ry - ly) ** 2)
        height = math.sqrt((bx - tx) ** 2 + (by - ty) ** 2)

        if width <= 1e-4:
            return 0.0

        mar = height / width
        if math.isnan(mar) or math.isinf(mar) or mar < 0.0:
            return 0.0

        return round(mar, 3)
    except (IndexError, TypeError, ValueError):
        return 0.0


def score_facecam_reaction(mar: float, motion_velocity: float) -> float:
    """
    Scores facecam reaction intensity out of 100 based on mouth opening and head movement.
    MAR > 0.12 triggers high score; velocity > 15.0 px/frame adds body movement bonus.
    """
    mar_val = max(0.0, _safe_float(mar, 0.0) or 0.0)
    vel_val = max(0.0, _safe_float(motion_velocity, 0.0) or 0.0)

    if mar_val >= 0.12:
        mar_score = min(60.0, 30.0 + (mar_val - 0.12) * 250.0)
    else:
        mar_score = max(0.0, mar_val * 200.0)

    motion_score = 0.0
    if vel_val > 3.0:
        motion_score = (vel_val - 3.0) * 1.5
        if vel_val > 15.0:
            motion_score += 10.0
        motion_score = min(40.0, max(0.0, motion_score))

    total = min(100.0, max(0.0, mar_score + motion_score))
    return round(total, 1)


def _get_mediapipe_face_mesh() -> Any:
    """
    Lazily imports mediapipe and instantiates FaceMesh detector.
    Returns FaceMesh instance or None on ImportError or initialization exception.
    """
    try:
        import mediapipe as mp
        if hasattr(mp, "solutions") and hasattr(mp.solutions, "face_mesh"):
            return mp.solutions.face_mesh.FaceMesh(
                static_image_mode=False,
                max_num_faces=1,
                refine_landmarks=True,
                min_detection_confidence=0.3,
                min_tracking_confidence=0.3,
            )
    except Exception:
        pass
    return None


def _get_lazy_insightface_app(cached_state: Optional[Dict[str, Any]] = None) -> Any:
    """
    Lazily initializes InsightFace app once.
    cached_state dictionary tracks {'app': ..., 'attempted': bool}.
    """
    if cached_state is None:
        cached_state = {}
    if cached_state.get("attempted", False):
        return cached_state.get("app")
    cached_state["attempted"] = True
    try:
        from scripts.face_detection_insightface import init_insightface
        cached_state["app"] = init_insightface()
    except Exception:
        cached_state["app"] = None
    return cached_state.get("app")


def _detect_face_in_region(
    img: Any,
    face_mesh: Any,
    face_cascade: Any,
    insight_state: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """
    Detects face within given image using detector priority:
    Priority 1: MediaPipe Face Mesh
    Priority 2: OpenCV Haar Cascade
    Priority 3: Lazy InsightFace Fallback
    Returns dict with 'bbox', 'center', and optional 'mar', or None if no face detected.
    """
    if img is None or not hasattr(img, "shape") or len(img.shape) < 2:
        return None
    h, w = img.shape[:2]
    if h <= 0 or w <= 0:
        return None

    # Priority 1 — MediaPipe Face Mesh
    if face_mesh is not None:
        try:
            import cv2
            rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
            results = face_mesh.process(rgb)
            if results and getattr(results, "multi_face_landmarks", None):
                raw_landmarks = results.multi_face_landmarks[0].landmark
                if raw_landmarks:
                    scaled_pts = []
                    iterator = raw_landmarks.values() if isinstance(raw_landmarks, dict) else raw_landmarks
                    for lm in iterator:
                        if lm is not None:
                            lx = getattr(lm, "x", None)
                            ly = getattr(lm, "y", None)
                            if lx is None and isinstance(lm, (tuple, list)) and len(lm) >= 2:
                                lx, ly = lm[0], lm[1]
                            if lx is not None and ly is not None:
                                scaled_pts.append((float(lx) * w, float(ly) * h))

                    if scaled_pts:
                        xs = [p[0] for p in scaled_pts]
                        ys = [p[1] for p in scaled_pts]
                        min_x, max_x = min(xs), max(xs)
                        min_y, max_y = min(ys), max(ys)
                        cx = float((min_x + max_x) / 2.0)
                        cy = float((min_y + max_y) / 2.0)
                        bbox = (float(min_x), float(min_y), float(max_x), float(max_y))

                        mar_val = None
                        try:
                            def _get_pt(idx: int) -> Tuple[float, float]:
                                lm = raw_landmarks[idx]
                                lx = getattr(lm, "x", None)
                                ly = getattr(lm, "y", None)
                                if lx is None and isinstance(lm, (tuple, list)) and len(lm) >= 2:
                                    lx, ly = lm[0], lm[1]
                                return (float(lx) * w, float(ly) * h)

                            p61 = _get_pt(61)
                            p291 = _get_pt(291)
                            p13 = _get_pt(13)
                            p14 = _get_pt(14)
                            mar_val = compute_mouth_aspect_ratio([p61, p291, p13, p14])
                        except (IndexError, KeyError, TypeError, Exception):
                            mar_val = None

                        return {
                            "bbox": bbox,
                            "center": (cx, cy),
                            "mar": mar_val,
                        }
        except Exception:
            pass

    # Priority 2 — OpenCV Haar Cascade
    if face_cascade is not None:
        try:
            import cv2
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            det_faces = face_cascade.detectMultiScale(gray, 1.1, 3)
            if det_faces is not None and len(det_faces) > 0:
                best_face = max(det_faces, key=lambda f: f[2] * f[3])
                fx, fy, fw, fh = best_face
                cx = float(fx + fw / 2.0)
                cy = float(fy + fh / 2.0)
                bbox = (float(fx), float(fy), float(fx + fw), float(fy + fh))
                return {
                    "bbox": bbox,
                    "center": (cx, cy),
                    "mar": None,
                }
        except Exception:
            pass

    # Priority 3 — Lazy InsightFace Fallback
    insight_app = _get_lazy_insightface_app(insight_state)
    if insight_app is not None:
        try:
            faces = insight_app.get(img)
            if faces:
                best_face = max(
                    faces,
                    key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1])
                )
                cx = float((best_face.bbox[0] + best_face.bbox[2]) / 2.0)
                cy = float((best_face.bbox[1] + best_face.bbox[3]) / 2.0)
                bbox = (
                    float(best_face.bbox[0]),
                    float(best_face.bbox[1]),
                    float(best_face.bbox[2]),
                    float(best_face.bbox[3]),
                )

                mar_val = None
                if hasattr(best_face, "landmarks") and best_face.landmarks is not None:
                    mar_val = compute_mouth_aspect_ratio(best_face.landmarks)
                elif hasattr(best_face, "kps") and best_face.kps is not None and len(best_face.kps) >= 5:
                    left_m = best_face.kps[3]
                    right_m = best_face.kps[4]
                    mouth_center_x = (left_m[0] + right_m[0]) / 2.0
                    mouth_center_y = (left_m[1] + right_m[1]) / 2.0
                    approx_landmarks = [
                        (float(left_m[0]), float(left_m[1])),
                        (float(right_m[0]), float(right_m[1])),
                        (float(mouth_center_x), float(mouth_center_y - 5.0)),
                        (float(mouth_center_x), float(mouth_center_y + 5.0)),
                    ]
                    mar_val = compute_mouth_aspect_ratio(approx_landmarks)

                return {
                    "bbox": bbox,
                    "center": (cx, cy),
                    "mar": mar_val,
                }
        except Exception:
            pass

    return None


def _neutral_facecam_reaction(ts: float) -> Dict[str, Any]:
    return {
        "timestamp": ts,
        "mar": 0.05,
        "motion_velocity": 0.0,
        "score": 0.0,
    }


def _analyze_timestamps_on_capture(
    cap: Any,
    timestamps: List[float],
    fps: float,
    width: int,
    height: int,
    total_frames: int,
    px_x: int,
    px_y: int,
    px_w: int,
    px_h: int,
    face_mesh: Any,
    face_cascade: Any,
    insight_state: Dict[str, Any],
    cv2: Any,
    time_offset_sec: float = 0.0,
) -> List[Dict[str, Any]]:
    reactions: List[Dict[str, Any]] = []
    for ts in timestamps:
        local_ts = max(0.0, ts - time_offset_sec)
        center_frame = int(round(local_ts * fps))
        sample_offsets = [-2, -1, 0, 1, 2]

        sampled_frames = []
        for off in sample_offsets:
            f_idx = max(0, center_frame + off)
            if total_frames > 0 and f_idx >= total_frames:
                f_idx = max(0, total_frames - 1)
            cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
            ret, frame = cap.read()
            if ret and frame is not None:
                if height > 0 and width > 0:
                    crop = frame[px_y:px_y + px_h, px_x:px_x + px_w]
                    if crop.size > 0:
                        sampled_frames.append(crop)
                    else:
                        sampled_frames.append(frame)
                else:
                    sampled_frames.append(frame)

        if not sampled_frames:
            reactions.append(_neutral_facecam_reaction(ts))
            continue

        face_centers = []
        mars = []
        last_bbox = None
        last_center = None
        last_mar = None

        for crop_img in sampled_frames:
            if crop_img is None or not hasattr(crop_img, "shape"):
                continue
            crop_h, crop_w = crop_img.shape[:2]
            if crop_h <= 0 or crop_w <= 0:
                continue

            det_res = None
            mapped_roi = False
            roi_x1, roi_y1 = 0, 0

            # Temporal ROI caching: search in padded window around last detected bbox
            if last_bbox is not None:
                bx1, by1, bx2, by2 = last_bbox
                bw = max(10.0, bx2 - bx1)
                bh = max(10.0, by2 - by1)
                pad_x = bw * 0.30
                pad_y = bh * 0.30
                roi_x1 = max(0, int(round(bx1 - pad_x)))
                roi_y1 = max(0, int(round(by1 - pad_y)))
                roi_x2 = min(crop_w, int(round(bx2 + pad_x)))
                roi_y2 = min(crop_h, int(round(by2 + pad_y)))

                if roi_x2 - roi_x1 >= 20 and roi_y2 - roi_y1 >= 20:
                    roi_img = crop_img[roi_y1:roi_y2, roi_x1:roi_x2]
                    if getattr(roi_img, "size", 0) > 0:
                        det_res = _detect_face_in_region(
                            roi_img, face_mesh, face_cascade, insight_state
                        )
                        if det_res is not None:
                            mapped_roi = True

            # Fallback to full crop_img if ROI search was skipped or did not detect face
            if det_res is None:
                det_res = _detect_face_in_region(
                    crop_img, face_mesh, face_cascade, insight_state
                )
                mapped_roi = False

            if det_res is not None:
                if mapped_roi:
                    rx1, ry1, rx2, ry2 = det_res["bbox"]
                    rcx, rcy = det_res["center"]
                    cur_bbox = (rx1 + roi_x1, ry1 + roi_y1, rx2 + roi_x1, ry2 + roi_y1)
                    cur_center = (rcx + roi_x1, rcy + roi_y1)
                else:
                    cur_bbox = det_res["bbox"]
                    cur_center = det_res["center"]

                cur_mar = det_res["mar"]

                last_bbox = cur_bbox
                last_center = cur_center
                if cur_mar is not None:
                    last_mar = cur_mar

                face_centers.append(cur_center)
                if cur_mar is not None:
                    mars.append(cur_mar)
                elif last_mar is not None:
                    mars.append(last_mar)
            else:
                # Momentary tracking continuity fallback (e.g., motion blur)
                if last_center is not None:
                    face_centers.append(last_center)
                    if last_mar is not None:
                        mars.append(last_mar)

        if not face_centers:
            reactions.append(_neutral_facecam_reaction(ts))
            continue

        displacements = []
        for k in range(1, len(face_centers)):
            d = math.sqrt(
                (face_centers[k][0] - face_centers[k - 1][0]) ** 2
                + (face_centers[k][1] - face_centers[k - 1][1]) ** 2
            )
            displacements.append(d)

        motion_velocity = max(displacements) if displacements else 0.0
        mar = max(mars) if mars else 0.05
        reaction_score = score_facecam_reaction(mar=mar, motion_velocity=motion_velocity)

        reactions.append({
            "timestamp": ts,
            "mar": round(mar, 3),
            "motion_velocity": round(motion_velocity, 2),
            "score": reaction_score,
        })

    return reactions


def detect_facecam_reactions(
    video_path: str,
    facecam_box_str: Optional[str] = None,
    candidate_timestamps: Optional[List[float]] = None,
    deadline_sec: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """
    Extracts facecam frames around candidate_timestamps (or scans stream) and detects reactions.
    Gracefully returns [] if video is missing, facecam is absent/disabled, or candidate_timestamps is empty.
    """
    if not video_path or not isinstance(video_path, str) or not os.path.exists(video_path):
        return []

    if facecam_box_str is not None and str(facecam_box_str).strip().lower() in ("none", "off", "no", "false"):
        return []

    if candidate_timestamps is None:
        return []

    try:
        clean_ts = []
        for ts in candidate_timestamps:
            v = _safe_float(ts, None)
            if v is not None and v >= 0.0:
                clean_ts.append(round(v, 2))
    except (TypeError, Exception):
        return []

    clean_ts = sorted(set(clean_ts))
    if not clean_ts:
        return []

    if facecam_box_str is None or str(facecam_box_str).strip().lower() == "auto":
        detected_box = auto_detect_facecam_box(video_path)
        if not detected_box:
            return []
        facecam_box_str = detected_box

    fallback_reactions = [_neutral_facecam_reaction(ts) for ts in clean_ts]

    try:
        import cv2
    except ImportError:
        return fallback_reactions

    is_fuse = is_remote_or_fuse_path(video_path)
    if deadline_sec is not None and deadline_sec > 0:
        eff_deadline_sec: Optional[float] = float(deadline_sec)
    elif is_fuse:
        eff_deadline_sec = _get_env_float("FACECAM_REACTIONS_DEADLINE_SEC", DEFAULT_FUSE_REACTIONS_DEADLINE_SEC)
    else:
        eff_deadline_sec = None

    start_time = time.monotonic()
    deadline = (start_time + eff_deadline_sec) if eff_deadline_sec is not None else None

    if is_fuse:
        windows = _merge_facecam_windows(clean_ts)
        per_window_timeout_sec = _get_env_int(
            "FACECAM_WINDOW_TIMEOUT_SEC",
            DEFAULT_FUSE_WINDOW_TIMEOUT_SEC,
            min_value=5,
        )
        scratch_dir = _resolve_scratch_dir_and_check_space()
        if not scratch_dir:
            print(
                f"[FACECAM] Warning: Scratch directory unavailable or low disk space for remote/FUSE path "
                f"{video_path}; skipping facecam reaction scan to avoid slow direct FUSE reads.",
                flush=True,
            )
            return fallback_reactions

        attempts = _build_scratch_ffmpeg_attempts()
        deadline_label = f"{eff_deadline_sec:.1f}s" if eff_deadline_sec is not None else "none"
        print(
            f"[FACECAM] Scanning {len(clean_ts)} timestamp(s) -> {len(windows)} sparse window(s) "
            f"(mode=FUSE, deadline={deadline_label})...",
            flush=True,
        )

        face_mesh = _get_mediapipe_face_mesh()
        insight_state: Dict[str, Any] = {"app": None, "attempted": False}
        face_cascade = _load_haar_cascade(cv2)

        reactions_by_ts: Dict[float, Dict[str, Any]] = {}
        consecutive_failures = 0
        max_consecutive_failures = 2
        succeeded_windows = 0

        try:
            for idx, (win_start, win_end, group_ts) in enumerate(windows, start=1):
                now = time.monotonic()
                elapsed = now - start_time
                if deadline is not None and now >= deadline:
                    print(
                        f"[FACECAM] Warning: Wall-clock deadline reached "
                        f"({elapsed:.1f}s/{eff_deadline_sec:.1f}s) before window {idx}/{len(windows)}; "
                        f"filling remaining timestamps with neutral fallback.",
                        flush=True,
                    )
                    for _, _, rem_ts in windows[idx - 1:]:
                        for ts in rem_ts:
                            reactions_by_ts[ts] = _neutral_facecam_reaction(ts)
                    break

                win_dur = max(0.1, round(win_end - win_start, 2))
                if deadline is not None:
                    remaining = max(0.0, deadline - now)
                    win_timeout = max(1, min(per_window_timeout_sec, int(math.ceil(remaining))))
                else:
                    win_timeout = per_window_timeout_sec

                budget_label = f"{elapsed:.1f}s/{eff_deadline_sec:.1f}s" if eff_deadline_sec is not None else f"{elapsed:.1f}s"
                print(
                    f"[FACECAM] Window {idx}/{len(windows)} [{win_start:.2f}..{win_end:.2f}]s "
                    f"({len(group_ts)} ts, {budget_label})",
                    flush=True,
                )

                win_path = _extract_facecam_window_clip(
                    video_path,
                    facecam_box_str,
                    start_sec=win_start,
                    duration_sec=win_dur,
                    timeout_sec=win_timeout,
                    scratch_dir=scratch_dir,
                    attempts=attempts,
                    deadline=deadline,
                )
                if not win_path:
                    consecutive_failures += 1
                    print(
                        f"[FACECAM] Warning: Sparse window {idx}/{len(windows)} [{win_start:.2f}..{win_end:.2f}]s "
                        f"failed (consecutive={consecutive_failures}/{max_consecutive_failures}); "
                        f"using neutral fallback for window.",
                        flush=True,
                    )
                    for ts in group_ts:
                        reactions_by_ts[ts] = _neutral_facecam_reaction(ts)
                    if consecutive_failures >= max_consecutive_failures:
                        print(
                            f"[FACECAM] Warning: Aborting remaining sparse windows after "
                            f"{consecutive_failures} consecutive failures to avoid slow remote/FUSE reads.",
                            flush=True,
                        )
                        for _, _, rem_ts in windows[idx:]:
                            for ts in rem_ts:
                                reactions_by_ts[ts] = _neutral_facecam_reaction(ts)
                        break
                    continue

                win_cap = None
                window_ok = False
                try:
                    win_cap = cv2.VideoCapture(win_path)
                    if not win_cap.isOpened():
                        print(
                            f"[FACECAM] Warning: Failed to open extracted window {idx}/{len(windows)}; "
                            f"using neutral fallback.",
                            flush=True,
                        )
                    else:
                        fps = win_cap.get(cv2.CAP_PROP_FPS) or 30.0
                        if fps <= 0.0 or math.isnan(fps):
                            fps = 30.0
                        width = int(win_cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                        height = int(win_cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                        total_frames = int(win_cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                        win_results = _analyze_timestamps_on_capture(
                            cap=win_cap,
                            timestamps=group_ts,
                            fps=fps,
                            width=width,
                            height=height,
                            total_frames=total_frames,
                            px_x=0,
                            px_y=0,
                            px_w=max(1, width),
                            px_h=max(1, height),
                            face_mesh=face_mesh,
                            face_cascade=face_cascade,
                            insight_state=insight_state,
                            cv2=cv2,
                            time_offset_sec=win_start,
                        )
                        for rec in win_results:
                            reactions_by_ts[rec["timestamp"]] = rec
                        window_ok = True
                except Exception as exc:
                    logger.warning("Failed to analyze facecam window %s: %s", win_path, exc)
                    print(
                        f"[FACECAM] Warning: Error analyzing window {idx}/{len(windows)} ({exc}); "
                        f"using neutral fallback.",
                        flush=True,
                    )
                finally:
                    if win_cap is not None:
                        try:
                            win_cap.release()
                        except Exception:
                            pass
                    _unlink_quietly(win_path)

                if window_ok:
                    consecutive_failures = 0
                    succeeded_windows += 1
                else:
                    consecutive_failures += 1
                    for ts in group_ts:
                        reactions_by_ts[ts] = _neutral_facecam_reaction(ts)
                    if consecutive_failures >= max_consecutive_failures:
                        print(
                            f"[FACECAM] Warning: Aborting remaining sparse windows after "
                            f"{consecutive_failures} consecutive failures to avoid slow remote/FUSE reads.",
                            flush=True,
                        )
                        for _, _, rem_ts in windows[idx:]:
                            for ts in rem_ts:
                                reactions_by_ts[ts] = _neutral_facecam_reaction(ts)
                        break

            total_elapsed = time.monotonic() - start_time
            print(
                f"[FACECAM] Done: {succeeded_windows}/{len(windows)} window(s) analyzed in {total_elapsed:.1f}s.",
                flush=True,
            )
            return [reactions_by_ts.get(ts, _neutral_facecam_reaction(ts)) for ts in clean_ts]
        except Exception:
            return fallback_reactions
        finally:
            if face_mesh is not None:
                try:
                    face_mesh.close()
                except Exception:
                    pass

    try:
        from scripts.gaming_split import parse_normalized_box
        x_norm, y_norm, w_norm, h_norm = parse_normalized_box(facecam_box_str)
    except Exception:
        x_norm, y_norm, w_norm, h_norm = 0.0, 0.0, 0.5, 0.5

    cap = None
    face_mesh = None
    try:
        try:
            cap = cv2.VideoCapture(video_path)
            if not cap.isOpened():
                return fallback_reactions
        except Exception:
            return fallback_reactions

        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        if fps <= 0.0 or math.isnan(fps):
            fps = 30.0
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)

        px_x = int(round(x_norm * width)) if width > 0 else 0
        px_y = int(round(y_norm * height)) if height > 0 else 0
        px_w = max(1, int(round(w_norm * width))) if width > 0 else 1
        px_h = max(1, int(round(h_norm * height))) if height > 0 else 1

        face_mesh = _get_mediapipe_face_mesh()
        insight_state: Dict[str, Any] = {"app": None, "attempted": False}
        face_cascade = _load_haar_cascade(cv2)

        deadline_label = f"{eff_deadline_sec:.1f}s" if eff_deadline_sec is not None else "none"
        print(
            f"[FACECAM] Scanning {len(clean_ts)} timestamp(s) (mode=local, deadline={deadline_label})...",
            flush=True,
        )

        if deadline is None:
            reactions = _analyze_timestamps_on_capture(
                cap=cap,
                timestamps=clean_ts,
                fps=fps,
                width=width,
                height=height,
                total_frames=total_frames,
                px_x=px_x,
                px_y=px_y,
                px_w=px_w,
                px_h=px_h,
                face_mesh=face_mesh,
                face_cascade=face_cascade,
                insight_state=insight_state,
                cv2=cv2,
            )
        else:
            reactions = []
            for idx, ts in enumerate(clean_ts, start=1):
                now = time.monotonic()
                if now >= deadline:
                    elapsed = now - start_time
                    print(
                        f"[FACECAM] Warning: Wall-clock deadline reached "
                        f"({elapsed:.1f}s/{eff_deadline_sec:.1f}s) before timestamp {idx}/{len(clean_ts)}; "
                        f"filling remaining timestamps with neutral fallback.",
                        flush=True,
                    )
                    for rem_ts in clean_ts[idx - 1:]:
                        reactions.append(_neutral_facecam_reaction(rem_ts))
                    break
                reactions.extend(
                    _analyze_timestamps_on_capture(
                        cap=cap,
                        timestamps=[ts],
                        fps=fps,
                        width=width,
                        height=height,
                        total_frames=total_frames,
                        px_x=px_x,
                        px_y=px_y,
                        px_w=px_w,
                        px_h=px_h,
                        face_mesh=face_mesh,
                        face_cascade=face_cascade,
                        insight_state=insight_state,
                        cv2=cv2,
                    )
                )

        total_elapsed = time.monotonic() - start_time
        print(f"[FACECAM] Done: {len(reactions)}/{len(clean_ts)} timestamp(s) analyzed in {total_elapsed:.1f}s.", flush=True)
        return reactions
    except Exception:
        return fallback_reactions
    finally:
        if face_mesh is not None:
            try:
                face_mesh.close()
            except Exception:
                pass
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
