import os
import re
import sys
import subprocess
import threading
from typing import Tuple, Optional, List

DEFAULT_NVENC_PRESET: str = "p4"
DEFAULT_NVENC_EXTRA_ARGS: Tuple[str, ...] = ("-rc", "vbr", "-cq", "23", "-b:v", "0")

_HW_ENCODERS = ("h264_nvenc", "h264_amf", "h264_qsv")
_DEFAULT_HW_RENDER_WORKERS = 2
_NVENC_COND = threading.Condition()
_NVENC_ACTIVE = 0
_NVENC_FORCE_SERIAL = False
_NVENC_SESSION_LIMIT_PATTERNS = (
    "openencodesessionex",
    "out of memory",
    "incompatible client key",
    "maximum number of simultaneous",
    "simultaneous nvenc sessions",
    "too many sessions",
    "session limit",
    "sessions limit",
    "no free encode sessions",
    "nv_enc_err_out_of_memory",
)

_HW_ENCODER_ERROR_KEYWORDS = (
    "nvenc", "cuda", "cuvid", "device",
    "openencodesessionex", "incompatible client key",
    "maximum number of simultaneous", "out of memory",
    "no capable devices", "cannot load libcuda", "cannot load nvcuda",
    "driver version", "failed to initialize encoder", "error while opening encoder",
    "amf", "qsv", "mfx", "hwupload", "hwdownload",
)

_AUDIO_ERROR_KEYWORDS = (
    "cannot copy", "codec not currently supported in container",
    "could not write header", "tag mp4a", "tag not found",
    "could not find tag for codec", "audio codec",
)

def _decode_stderr(stderr) -> str:
    """Safely decodes subprocess stderr (bytes, str, or None) to str."""
    if stderr is None:
        return ""
    if isinstance(stderr, (bytes, bytearray)):
        return stderr.decode("utf-8", errors="replace")
    return str(stderr)

def _is_nvenc_error(stderr) -> bool:
    """Returns True if stderr mentions a hardware encoder/CUDA/device failure."""
    text = _decode_stderr(stderr).lower().replace("no space left on device", "")
    return any(kw in text for kw in _HW_ENCODER_ERROR_KEYWORDS)

def _is_nvenc_session_limit_error(stderr) -> bool:
    """Returns True if stderr indicates an NVENC concurrent session-limit error."""
    text = _decode_stderr(stderr).lower()
    return any(pattern in text for pattern in _NVENC_SESSION_LIMIT_PATTERNS)

def _run_ffmpeg_cmd(
    cmd: List[str],
    use_nvenc_slot: bool,
    force_serial: bool = False,
):
    """Runs an FFmpeg command, optionally serializing NVENC jobs once forced."""
    global _NVENC_ACTIVE, _NVENC_FORCE_SERIAL
    run_kwargs = dict(
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        check=True,
    )
    if not use_nvenc_slot:
        return subprocess.run(cmd, **run_kwargs)

    with _NVENC_COND:
        if force_serial:
            _NVENC_FORCE_SERIAL = True
        while _NVENC_FORCE_SERIAL and _NVENC_ACTIVE > 0:
            _NVENC_COND.wait()
        _NVENC_ACTIVE += 1
    try:
        return subprocess.run(cmd, **run_kwargs)
    finally:
        with _NVENC_COND:
            _NVENC_ACTIVE -= 1
            _NVENC_COND.notify_all()

def _is_audio_error(stderr) -> bool:
    """Returns True if stderr indicates an audio copy/muxing failure."""
    text = _decode_stderr(stderr).lower()
    return any(kw in text for kw in _AUDIO_ERROR_KEYWORDS)

_CACHED_ENCODER = ("libx264", "ultrafast", ["-crf", "18"]) if "pytest" in sys.modules else None
_CACHED_HWACCEL: Optional[Tuple[str, ...]] = () if "pytest" in sys.modules else None
_REQUIRED_CUDA_FILTERS = ("scale_cuda", "overlay_cuda", "hwupload_cuda", "hwdownload")
_CUDA_INTERP_ALGOS = ("nearest", "bilinear", "bicubic", "lanczos")
_CACHED_CUDA_FILTERS: Optional[Tuple[str, ...]] = () if "pytest" in sys.modules else None
_PROBE_TIMEOUT_S = 10
_PROBE_FRAME_SIZE = "256x256"
_PROBE_STDERR_LIMIT = 200

def _format_probe_error(exc: Exception) -> str:
    """Formats a probe failure into a concise snippet with truncated stderr."""
    stderr = _decode_stderr(getattr(exc, "stderr", None))
    detail = " ".join(stderr.split()) if stderr.strip() else str(exc)
    if len(detail) > _PROBE_STDERR_LIMIT:
        detail = detail[:_PROBE_STDERR_LIMIT] + "..."
    return detail

def _run_ffmpeg_probe(label: str, cmd: List[str]) -> bool:
    """Runs a 1-frame FFmpeg capability probe and logs a concise warning on failure."""
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            check=True,
            timeout=_PROBE_TIMEOUT_S,
        )
        returncode = getattr(res, "returncode", 0)
        if isinstance(returncode, int) and returncode != 0:
            err = subprocess.CalledProcessError(
                returncode, cmd, stderr=getattr(res, "stderr", None)
            )
            print(f"[WARN] FFmpeg {label} probe failed: {_format_probe_error(err)}", flush=True)
            return False
        return True
    except Exception as exc:
        print(f"[WARN] FFmpeg {label} probe failed: {_format_probe_error(exc)}", flush=True)
        return False

def _probe_encoder(codec: str) -> bool:
    """Runs a 1-frame 256x256 runtime probe for a hardware video encoder."""
    return _run_ffmpeg_probe(
        f"{codec} encoder",
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc=d=0.1:s={_PROBE_FRAME_SIZE}:r=1",
            "-frames:v", "1",
            "-c:v", codec,
            "-f", "null", "-",
        ],
    )

def get_best_hwaccel() -> List[str]:
    """
    Detects whether CUDA/NVDEC hardware decoding is runtime-usable via FFmpeg.
    Returns a fresh list copy: ["-hwaccel", "cuda"] if available, else [].
    """
    global _CACHED_HWACCEL
    if _CACHED_HWACCEL is not None:
        return list(_CACHED_HWACCEL)

    try:
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-hwaccels"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
        )
        if "cuda" in (res.stdout or "").split():
            if _run_ffmpeg_probe(
                "cuda hwaccel",
                [
                    "ffmpeg", "-hide_banner", "-v", "error",
                    "-init_hw_device", "cuda",
                    "-f", "lavfi", "-i", f"color=c=black:s={_PROBE_FRAME_SIZE}:d=0.1",
                    "-frames:v", "1", "-f", "null", "-",
                ],
            ):
                _CACHED_HWACCEL = ("-hwaccel", "cuda")
                return list(_CACHED_HWACCEL)
    except Exception as exc:
        print(f"[WARN] FFmpeg hwaccel detection failed: {_format_probe_error(exc)}", flush=True)
    _CACHED_HWACCEL = ()
    return []

def get_cuda_filters() -> Tuple[str, ...]:
    """
    Detects whether required CUDA video filters are listed and runtime-usable via FFmpeg.
    Returns _REQUIRED_CUDA_FILTERS if available, else ().
    """
    global _CACHED_CUDA_FILTERS
    if _CACHED_CUDA_FILTERS is not None:
        return _CACHED_CUDA_FILTERS

    try:
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-filters"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
        )
        available = set()
        for line in (res.stdout or "").splitlines():
            parts = line.split()
            if len(parts) >= 2:
                available.add(parts[1])
        if all(f in available for f in _REQUIRED_CUDA_FILTERS):
            if _run_ffmpeg_probe(
                "cuda filters",
                [
                    "ffmpeg", "-hide_banner", "-v", "error",
                    "-init_hw_device", "cuda",
                    "-f", "lavfi", "-i", f"color=c=black:s={_PROBE_FRAME_SIZE}:d=0.1",
                    "-vf", "format=nv12,hwupload_cuda,scale_cuda=32:32:interp_algo=bilinear,hwdownload,format=nv12",
                    "-frames:v", "1", "-f", "null", "-",
                ],
            ):
                _CACHED_CUDA_FILTERS = _REQUIRED_CUDA_FILTERS
                return _CACHED_CUDA_FILTERS
    except Exception as exc:
        print(f"[WARN] FFmpeg CUDA filter detection failed: {_format_probe_error(exc)}", flush=True)
    _CACHED_CUDA_FILTERS = ()
    return ()

def get_best_encoder() -> Tuple[str, str, List[str]]:
    """
    Detects best available video encoder with hardware acceleration and caching.
    Returns (codec_name, preset, extra_args).
    """
    global _CACHED_ENCODER
    if _CACHED_ENCODER is not None:
        return _CACHED_ENCODER

    try:
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
        )
        out = res.stdout or ""

        for codec, preset, extra_args in (
            ("h264_nvenc", DEFAULT_NVENC_PRESET, DEFAULT_NVENC_EXTRA_ARGS),
            ("h264_amf", "speed", ("-b:v", "5M")),
            ("h264_qsv", "veryfast", ("-b:v", "5M")),
        ):
            if codec in out and _probe_encoder(codec):
                _CACHED_ENCODER = (codec, preset, list(extra_args))
                return _CACHED_ENCODER
    except Exception as exc:
        print(f"[WARN] FFmpeg encoder detection failed: {_format_probe_error(exc)}", flush=True)
    _CACHED_ENCODER = ("libx264", "ultrafast", ["-crf", "18"])
    return _CACHED_ENCODER

def get_max_render_workers(default_cap: int = 3) -> int:
    """
    Computes maximum worker threads for layout rendering and subtitle burning.
    Uses VIRALCUTTER_MAX_RENDER_WORKERS environment variable if set (clamped to >= 1).
    When a hardware encoder is active, caps to min(default_cap, _DEFAULT_HW_RENDER_WORKERS).
    Otherwise computes min(default_cap, max(1, (os.cpu_count() or 2) // 2)).
    """
    env_workers = os.getenv("VIRALCUTTER_MAX_RENDER_WORKERS")
    if env_workers is not None:
        try:
            return max(1, int(str(env_workers).strip()))
        except (ValueError, TypeError):
            pass
    codec = get_best_encoder()[0]
    if codec in _HW_ENCODERS:
        return max(1, min(default_cap, _DEFAULT_HW_RENDER_WORKERS))
    cpu_workers = max(1, (os.cpu_count() or 2) // 2)
    return max(1, min(default_cap, cpu_workers))

from scripts.gaming_facecam_detector import FACECAM_QUADRANTS, DEFAULT_FACECAM_BOX
DEFAULT_GAMEPLAY_BOX = "0.25,0.0,0.50,0.622"
DEFAULT_MANUAL_CROP_BOX = "0.3418,0.0,0.3164,1.0"
DEFAULT_KILLFEED_BOX = "0.70,0.05,0.25,0.12"
VALID_GAMING_LAYOUTS = ("split_30_70", "split_40_60", "floating_pip", "blurred_bg")

class RenderResult(str):
    subtitles_burned: bool

    def __new__(cls, value: str, subtitles_burned: bool = False):
        obj = super().__new__(cls, value)
        obj.subtitles_burned = subtitles_burned
        return obj

def escape_filter_path(path: str) -> str:
    """Escapes file path for FFmpeg filter arguments (subtitles filter)."""
    p = os.path.abspath(str(path)).replace("\\", "/")
    for ch in (':', "'", '[', ']'):
        p = p.replace(ch, f"\\{ch}")
    return p

def parse_normalized_box(box_str: str) -> Tuple[float, float, float, float]:
    """
    Parses 'x,y,w,h' string or quadrant preset into clamped (x, y, w, h) floats in range [0.0, 1.0].
    Enforces minimum width/height of 0.05 to avoid zero-dimension FFmpeg crashes.
    """
    cleaned = str(box_str or "").strip().lower()
    if cleaned in FACECAM_QUADRANTS:
        cleaned = FACECAM_QUADRANTS[cleaned]
    elif cleaned == "auto":
        cleaned = DEFAULT_FACECAM_BOX

    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if len(parts) != 4:
        parts = [p.strip() for p in DEFAULT_FACECAM_BOX.split(",")]
    try:
        x, y, w, h = [float(p) for p in parts]
    except (ValueError, TypeError):
        x, y, w, h = 0.0, 0.0, 0.5, 0.5

    w = max(0.05, min(1.0, w))
    h = max(0.05, min(1.0, h))
    x = max(0.0, min(1.0 - w, x))
    y = max(0.0, min(1.0 - h, y))

    x = round(x, 4)
    y = round(y, 4)
    w = round(w, 4)
    h = round(h, 4)

    if x + w > 1.0:
        x = round(1.0 - w, 4)
    if y + h > 1.0:
        y = round(1.0 - h, 4)

    return x, y, w, h

def to_pixel_box(normalized_box: str, src_w: int, src_h: int) -> Tuple[int, int, int, int]:
    """
    Converts normalized coordinates to even pixel integers (x, y, w, h).
    """
    x, y, w, h = parse_normalized_box(normalized_box)
    px_x = int(round(x * src_w))
    px_y = int(round(y * src_h))
    px_w = int(round(w * src_w))
    px_h = int(round(h * src_h))

    px_w = max(2, min(src_w, px_w - (px_w % 2)))
    px_h = max(2, min(src_h, px_h - (px_h % 2)))

    px_x = min(px_x, src_w - px_w)
    px_y = min(px_y, src_h - px_h)
    px_x = max(0, px_x - (px_x % 2))
    px_y = max(0, px_y - (px_y % 2))

    if px_x + px_w > src_w:
        px_w = max(2, (src_w - px_x) - ((src_w - px_x) % 2))
    if px_y + px_h > src_h:
        px_h = max(2, (src_h - px_y) - ((src_h - px_y) % 2))

    return px_x, px_y, px_w, px_h

def build_gaming_split_filter(
    facecam_box: str,
    gameplay_box: str,
    src_w: int,
    src_h: int,
    scale_flags: str = "bicubic",
    layout: str = "split_30_70",
    killfeed_box: Optional[str] = None,
    subtitle_ass_path: Optional[str] = None,
    use_cuda: bool = False,
) -> str:
    """
    Generates FFmpeg filter_complex string for gaming layouts:
    - split_30_70: 1080x576 facecam top (30%), 1080x1344 gameplay bottom (70%)
    - split_40_60: 1080x768 facecam top (40%), 1080x1152 gameplay bottom (60%)
    - floating_pip: 1080x1920 gameplay background with floating facecam PiP overlay
    - blurred_bg: blurred gameplay background with facecam top and gameplay center
    Optional killfeed_box overlay positioned at top-right (x=W-w-20:y=20) with white border.
    Total: 1080x1920 (9:16), terminating strictly on pad [stacked_v] (or [v_out] if subtitles).
    """
    # Backward compatibility: swap if layout passed positionally into scale_flags
    if scale_flags in VALID_GAMING_LAYOUTS and layout == "split_30_70":
        layout = scale_flags
        scale_flags = "bicubic"
    if layout not in VALID_GAMING_LAYOUTS:
        layout = "split_30_70"

    cuda_interp = scale_flags if scale_flags in _CUDA_INTERP_ALGOS else "bicubic"

    cam_x, cam_y, cam_w, cam_h = to_pixel_box(facecam_box, src_w, src_h)
    game_x, game_y, game_w, game_h = to_pixel_box(gameplay_box, src_w, src_h)

    has_kf = bool(killfeed_box and str(killfeed_box).strip() and str(killfeed_box).strip().lower() != "none")
    base_pad = "[base_v]" if has_kf else "[stacked_v]"
    end_cuda = "[base_v]" if has_kf else ",hwdownload,format=nv12[stacked_v]"

    if layout == "split_40_60":
        split_n = 3 if has_kf else 2
        splits = f"[0:v]split={split_n}[raw_cam][raw_game]" + ("[raw_kf];" if has_kf else ";")
        if use_cuda:
            filt = (
                f"{splits}"
                f"[raw_cam]crop={cam_w}:{cam_h}:{cam_x}:{cam_y},format=nv12,hwupload_cuda,scale_cuda=1080:768:interp_algo={cuda_interp},hwdownload,format=nv12[cam_top];"
                f"[raw_game]crop={game_w}:{game_h}:{game_x}:{game_y},format=nv12,hwupload_cuda,scale_cuda=1080:1152:interp_algo={cuda_interp},hwdownload,format=nv12[game_bottom];"
                f"[cam_top][game_bottom]vstack=inputs=2{base_pad}"
            )
        else:
            filt = (
                f"{splits}"
                f"[raw_cam]crop={cam_w}:{cam_h}:{cam_x}:{cam_y},scale=1080:768:flags={scale_flags}[cam_top];"
                f"[raw_game]crop={game_w}:{game_h}:{game_x}:{game_y},scale=1080:1152:flags={scale_flags}[game_bottom];"
                f"[cam_top][game_bottom]vstack=inputs=2{base_pad}"
            )
    elif layout == "floating_pip":
        split_n = 3 if has_kf else 2
        splits = f"[0:v]split={split_n}[raw_cam][raw_game]" + ("[raw_kf];" if has_kf else ";")
        if use_cuda:
            filt = (
                f"{splits}"
                f"[raw_game]crop={game_w}:{game_h}:{game_x}:{game_y},format=nv12,hwupload_cuda,scale_cuda=1080:1920:interp_algo={cuda_interp}[game_bg];"
                f"[raw_cam]crop={cam_w}:{cam_h}:{cam_x}:{cam_y},format=nv12,hwupload_cuda,scale_cuda=360:270:interp_algo={cuda_interp}[cam_pip];"
                f"[game_bg][cam_pip]overlay_cuda=x=40:y=60{end_cuda}"
            )
        else:
            filt = (
                f"{splits}"
                f"[raw_game]crop={game_w}:{game_h}:{game_x}:{game_y},scale=1080:1920:flags={scale_flags}[game_bg];"
                f"[raw_cam]crop={cam_w}:{cam_h}:{cam_x}:{cam_y},scale=360:270:flags={scale_flags}[cam_pip];"
                f"[game_bg][cam_pip]overlay=x=40:y=60{base_pad}"
            )
    elif layout == "blurred_bg":
        split_n = 4 if has_kf else 3
        splits = f"[0:v]split={split_n}[raw_bg][raw_cam][raw_game]" + ("[raw_kf];" if has_kf else ";")
        if use_cuda:
            filt = (
                f"{splits}"
                f"[raw_bg]crop={game_w}:{game_h}:{game_x}:{game_y},scale=270:480:flags=bilinear,boxblur=5:2,format=nv12,hwupload_cuda,scale_cuda=1080:1920:interp_algo=bilinear[bg_blur];"
                f"[raw_cam]crop={cam_w}:{cam_h}:{cam_x}:{cam_y},format=nv12,hwupload_cuda,scale_cuda=1080:576:interp_algo={cuda_interp}[cam_top];"
                f"[raw_game]crop={game_w}:{game_h}:{game_x}:{game_y},format=nv12,hwupload_cuda,scale_cuda=1080:608:interp_algo={cuda_interp}[game_mid];"
                f"[bg_blur][cam_top]overlay_cuda=x=0:y=0[bg_cam];"
                f"[bg_cam][game_mid]overlay_cuda=x=0:y=620{end_cuda}"
            )
        else:
            filt = (
                f"{splits}"
                f"[raw_bg]crop={game_w}:{game_h}:{game_x}:{game_y},scale=270:480:flags=bilinear,boxblur=5:2,scale=1080:1920:flags=bilinear[bg_blur];"
                f"[raw_cam]crop={cam_w}:{cam_h}:{cam_x}:{cam_y},scale=1080:576:flags={scale_flags}[cam_top];"
                f"[raw_game]crop={game_w}:{game_h}:{game_x}:{game_y},scale=1080:608:flags={scale_flags}[game_mid];"
                f"[bg_blur][cam_top]overlay=x=0:y=0[bg_cam];"
                f"[bg_cam][game_mid]overlay=x=0:y=620{base_pad}"
            )
    else:  # split_30_70 (default)
        split_n = 3 if has_kf else 2
        splits = f"[0:v]split={split_n}[raw_cam][raw_game]" + ("[raw_kf];" if has_kf else ";")
        if use_cuda:
            filt = (
                f"{splits}"
                f"[raw_cam]crop={cam_w}:{cam_h}:{cam_x}:{cam_y},format=nv12,hwupload_cuda,scale_cuda=1080:576:interp_algo={cuda_interp},hwdownload,format=nv12[cam_top];"
                f"[raw_game]crop={game_w}:{game_h}:{game_x}:{game_y},format=nv12,hwupload_cuda,scale_cuda=1080:1344:interp_algo={cuda_interp},hwdownload,format=nv12[game_bottom];"
                f"[cam_top][game_bottom]vstack=inputs=2{base_pad}"
            )
        else:
            filt = (
                f"{splits}"
                f"[raw_cam]crop={cam_w}:{cam_h}:{cam_x}:{cam_y},scale=1080:576:flags={scale_flags}[cam_top];"
                f"[raw_game]crop={game_w}:{game_h}:{game_x}:{game_y},scale=1080:1344:flags={scale_flags}[game_bottom];"
                f"[cam_top][game_bottom]vstack=inputs=2{base_pad}"
            )

    if has_kf:
        kf_x, kf_y, kf_w, kf_h = to_pixel_box(str(killfeed_box), src_w, src_h)
        if use_cuda and layout in ("floating_pip", "blurred_bg"):
            kf_out_x = max(0, 1080 - kf_w - 20)
            filt += (
                f";[raw_kf]crop={kf_w}:{kf_h}:{kf_x}:{kf_y},drawbox=t=2:c=white@0.6,format=nv12,hwupload_cuda[kf_boxed];"
                f"[base_v][kf_boxed]overlay_cuda=x={kf_out_x}:y=20,hwdownload,format=nv12[stacked_v]"
            )
        else:
            filt += (
                f";[raw_kf]crop={kf_w}:{kf_h}:{kf_x}:{kf_y},drawbox=t=2:c=white@0.6[kf_boxed];"
                f"[base_v][kf_boxed]overlay=x=W-w-20:y=20[stacked_v]"
            )

    if subtitle_ass_path:
        escaped_ass = escape_filter_path(subtitle_ass_path)
        from scripts import subtitle_fonts
        escaped_fonts = escape_filter_path(subtitle_fonts.get_fonts_dir())
        filt += f";[stacked_v]subtitles=filename='{escaped_ass}':fontsdir='{escaped_fonts}'[v_out]"

    return filt

def probe_video_dimensions(video_path: str) -> Tuple[int, int]:
    """Returns (width, height) of video file via ffprobe, falling back to (1920, 1080)."""
    if not os.path.exists(video_path):
        return 1920, 1080
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-of", "csv=s=x:p=0",
        video_path
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        out = res.stdout.strip().split("x")
        if len(out) == 2:
            return int(out[0]), int(out[1])
    except Exception:
        pass
    return 1920, 1080

def is_vertical_video(video_path: str) -> bool:
    """Returns True if the video exists and has width < height (portrait/vertical)."""
    if not video_path or not isinstance(video_path, str):
        return False
    try:
        w, h = probe_video_dimensions(video_path)
        return bool(w > 0 and h > 0 and w < h)
    except Exception:
        return False

def _run_ffmpeg_with_fallbacks(
    build_cmd_fn,
    hwaccel_args: List[str],
    codec: str,
    preset: str,
    extra_args: List[str],
) -> Tuple[str, str, List[str]]:
    """
    Runs FFmpeg with ordered per-clip fallbacks:
    1. hwaccel_args + codec + audio copy
    2. (audio-only error fast path, if hwaccel_args or codec != "libx264")
       same hwaccel_args + same codec + audio aac (preserves NVDEC & NVENC)
    3. (if hwaccel_args non-empty) CPU decode + same codec + (aac if tried_aac else copy)
       (does not mutate _CACHED_ENCODER or _CACHED_HWACCEL)
    4. (if codec != "libx264") CPU decode + libx264 + audio copy (skipped if tried_aac)
       (downgrades _CACHED_ENCODER to libx264 ONLY if a hardware encoder error was seen)
    5. CPU decode + current codec + audio aac (raises on failure)
    """
    global _CACHED_ENCODER
    saw_nvenc_error = False
    tried_aac = False
    session_retried = False
    err = ""

    def _run_with_session_retry(cmd_to_run: List[str], current_codec: str):
        nonlocal session_retried
        use_nvenc = current_codec == "h264_nvenc"
        try:
            _run_ffmpeg_cmd(cmd_to_run, use_nvenc_slot=use_nvenc)
        except subprocess.CalledProcessError as exc:
            if (
                current_codec == "h264_nvenc"
                and not session_retried
                and _is_nvenc_session_limit_error(exc.stderr)
                and (_CACHED_ENCODER is None or _CACHED_ENCODER[0] == "h264_nvenc")
            ):
                session_retried = True
                _run_ffmpeg_cmd(cmd_to_run, use_nvenc_slot=True, force_serial=True)
            else:
                raise

    cmd = build_cmd_fn(hwaccel_args, codec, preset, extra_args, "copy")
    try:
        _run_with_session_retry(cmd, codec)
        return codec, preset, extra_args
    except subprocess.CalledProcessError as exc:
        err = _decode_stderr(exc.stderr)
        saw_nvenc_error |= _is_nvenc_error(err)

    if (codec != "libx264" or hwaccel_args) and _is_audio_error(err) and not _is_nvenc_error(err):
        tried_aac = True
        cmd_hw_aac = build_cmd_fn(hwaccel_args, codec, preset, extra_args, "aac")
        try:
            _run_ffmpeg_cmd(cmd_hw_aac, use_nvenc_slot=(codec == "h264_nvenc"))
            return codec, preset, extra_args
        except subprocess.CalledProcessError as exc:
            err = _decode_stderr(exc.stderr)
            saw_nvenc_error |= _is_nvenc_error(err)

    if hwaccel_args:
        cmd_cpu_decode = build_cmd_fn([], codec, preset, extra_args, "aac" if tried_aac else "copy")
        try:
            _run_with_session_retry(cmd_cpu_decode, codec)
            return codec, preset, extra_args
        except subprocess.CalledProcessError as exc:
            if codec == "libx264" and tried_aac:
                raise
            err = _decode_stderr(exc.stderr)
            saw_nvenc_error |= _is_nvenc_error(err)

    if codec != "libx264":
        cpu_fallback = ("libx264", "ultrafast", ["-crf", "18"])
        if saw_nvenc_error:
            _CACHED_ENCODER = cpu_fallback
        codec, preset, extra_args = cpu_fallback
        if not tried_aac:
            cmd_cpu = build_cmd_fn([], codec, preset, extra_args, "copy")
            try:
                _run_ffmpeg_cmd(cmd_cpu, use_nvenc_slot=(codec == "h264_nvenc"))
                return codec, preset, extra_args
            except subprocess.CalledProcessError:
                pass

    cmd_aac = build_cmd_fn([], codec, preset, extra_args, "aac")
    _run_ffmpeg_cmd(cmd_aac, use_nvenc_slot=(codec == "h264_nvenc"))
    return codec, preset, extra_args

def render_gaming_split_clip(
    input_path: str,
    output_path: str,
    facecam_box: str = DEFAULT_FACECAM_BOX,
    gameplay_box: str = DEFAULT_GAMEPLAY_BOX,
    layout: str = "split_30_70",
    killfeed_box: Optional[str] = None,
    subtitle_ass_path: Optional[str] = None,
) -> RenderResult:
    """
    Renders input video into 1080x1920 gaming format via FFmpeg.
    Supports single-pass subtitle burning if subtitle_ass_path is provided.
    Falls back gracefully to rendering without subtitles if single-pass fails.
    """
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input video not found: {input_path}")

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    src_w, src_h = probe_video_dimensions(input_path)

    hwaccel_args = get_best_hwaccel()
    use_cuda_filters = bool(hwaccel_args) and bool(get_cuda_filters())

    def _build_cmd(filter_str: str, map_pad: str, hw_args, c, p, extra, a_codec):
        return [
            "ffmpeg", "-y",
            "-hide_banner", "-loglevel", "error",
            *hw_args,
            "-i", input_path,
            "-filter_complex", filter_str,
            "-map", map_pad,
            "-map", "0:a?",
            "-c:v", c,
            "-preset", p,
            *extra,
            "-pix_fmt", "yuv420p",
            "-c:a", a_codec,
            output_path
        ]

    def _render_once_cuda(filter_str: str, map_pad: str):
        codec, preset, extra_args = get_best_encoder()
        cmd = _build_cmd(filter_str, map_pad, hwaccel_args, codec, preset, extra_args, "copy")
        _run_ffmpeg_cmd(cmd, use_nvenc_slot=(codec == "h264_nvenc"))

    def _execute_ffmpeg(filter_str: str, map_pad: str):
        codec, preset, extra_args = get_best_encoder()
        _run_ffmpeg_with_fallbacks(
            lambda hw_args, c, p, extra, a_codec: _build_cmd(filter_str, map_pad, hw_args, c, p, extra, a_codec),
            hwaccel_args,
            codec,
            preset,
            extra_args,
        )

    if subtitle_ass_path and os.path.exists(subtitle_ass_path):
        if use_cuda_filters:
            try:
                filt_sub_cuda = build_gaming_split_filter(
                    facecam_box=facecam_box,
                    gameplay_box=gameplay_box,
                    src_w=src_w,
                    src_h=src_h,
                    layout=layout,
                    killfeed_box=killfeed_box,
                    subtitle_ass_path=subtitle_ass_path,
                    use_cuda=True,
                )
                _render_once_cuda(filt_sub_cuda, "[v_out]")
                return RenderResult(output_path, subtitles_burned=True)
            except subprocess.CalledProcessError:
                pass
        try:
            filt_sub_cpu = build_gaming_split_filter(
                facecam_box=facecam_box,
                gameplay_box=gameplay_box,
                src_w=src_w,
                src_h=src_h,
                layout=layout,
                killfeed_box=killfeed_box,
                subtitle_ass_path=subtitle_ass_path,
                use_cuda=False,
            )
            _execute_ffmpeg(filt_sub_cpu, "[v_out]")
            return RenderResult(output_path, subtitles_burned=True)
        except Exception:
            pass

    if use_cuda_filters:
        try:
            filt_no_sub_cuda = build_gaming_split_filter(
                facecam_box=facecam_box,
                gameplay_box=gameplay_box,
                src_w=src_w,
                src_h=src_h,
                layout=layout,
                killfeed_box=killfeed_box,
                subtitle_ass_path=None,
                use_cuda=True,
            )
            _render_once_cuda(filt_no_sub_cuda, "[stacked_v]")
            return RenderResult(output_path, subtitles_burned=False)
        except subprocess.CalledProcessError:
            pass

    filt_no_sub_cpu = build_gaming_split_filter(
        facecam_box=facecam_box,
        gameplay_box=gameplay_box,
        src_w=src_w,
        src_h=src_h,
        layout=layout,
        killfeed_box=killfeed_box,
        subtitle_ass_path=None,
        use_cuda=False,
    )
    _execute_ffmpeg(filt_no_sub_cpu, "[stacked_v]")
    return RenderResult(output_path, subtitles_burned=False)

def build_manual_crop_filter(
    crop_box: str,
    src_w: int,
    src_h: int,
    target_w: int = 1080,
    target_h: int = 1920,
    scale_flags: str = "bicubic"
) -> str:
    """
    Generates FFmpeg filter string to crop and scale source video to 9:16 (1080x1920).
    """
    px_x, px_y, px_w, px_h = to_pixel_box(crop_box or DEFAULT_MANUAL_CROP_BOX, src_w, src_h)
    return f"crop={px_w}:{px_h}:{px_x}:{px_y},scale={target_w}:{target_h}:flags={scale_flags}"

def render_manual_crop_clip(
    input_path: str,
    output_path: str,
    crop_box: str = DEFAULT_MANUAL_CROP_BOX
) -> str:
    """
    Renders input video directly into 1080x1920 9:16 using a manual bounding box.
    """
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input video not found: {input_path}")

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    src_w, src_h = probe_video_dimensions(input_path)
    vf = build_manual_crop_filter(crop_box, src_w, src_h)

    hwaccel_args = get_best_hwaccel()
    codec, preset, extra_args = get_best_encoder()

    def _build_cmd(hw_args, c, p, extra, a_codec):
        return [
            "ffmpeg", "-y",
            "-hide_banner", "-loglevel", "error",
            *hw_args,
            "-i", input_path,
            "-vf", vf,
            "-c:v", c,
            "-preset", p,
            *extra,
            "-pix_fmt", "yuv420p",
            "-c:a", a_codec,
            output_path
        ]

    _run_ffmpeg_with_fallbacks(_build_cmd, hwaccel_args, codec, preset, extra_args)
    return output_path


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Render gaming split video clip")
    parser.add_argument("-i", "--input", required=True, help="Input video file path")
    parser.add_argument("-o", "--output", required=True, help="Output video file path")
    parser.add_argument("--facecam", default=DEFAULT_FACECAM_BOX, help="Facecam crop box (x,y,w,h)")
    parser.add_argument("--gameplay", default=DEFAULT_GAMEPLAY_BOX, help="Gameplay crop box (x,y,w,h)")
    parser.add_argument("--layout", default="split_30_70", choices=VALID_GAMING_LAYOUTS, help="Gaming layout preset")
    parser.add_argument("--killfeed", default=None, help="Killfeed crop box (x,y,w,h)")
    args = parser.parse_args()

    render_gaming_split_clip(
        input_path=args.input,
        output_path=args.output,
        facecam_box=args.facecam,
        gameplay_box=args.gameplay,
        layout=args.layout,
        killfeed_box=args.killfeed
    )


