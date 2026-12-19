"""Security, path validation, origin/auth checks, and log redaction for ViralCutter MCP."""

import hmac
import os
import re
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent

ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
ALLOWED_SUBTITLE_EXTENSIONS = {".srt", ".vtt", ".ass", ".json"}
FORBIDDEN_FILENAMES = {"api_config.json", "credentials.json", "token_drive.json", ".env"}


class ValidationError(ValueError):
    """Raised when user-supplied parameters or filenames fail validation."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


class SecurityError(PermissionError):
    """Raised when an operation violates directory or auth boundaries."""

    def __init__(self, message: str, status_code: int = 403):
        super().__init__(message)
        self.status_code = status_code


def get_virals_dir() -> Path:
    env_dir = os.environ.get("VIRALCUTTER_OUTPUT_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return BASE_DIR / "VIRALS"


def get_uploads_dir() -> Path:
    return get_virals_dir() / "uploads"


def get_previews_dir() -> Path:
    return BASE_DIR / "webui" / "PREVIEW"


def get_default_allowed_roots() -> List[Path]:
    return [
        get_virals_dir(),
        get_uploads_dir(),
        get_previews_dir(),
        BASE_DIR / "models",
    ]


def is_drive_path(path: Any) -> bool:
    """Check if path resides within Google Drive mount boundary (/content/drive)."""
    if not path:
        return False
    try:
        p = Path(str(path)).resolve()
        drive_root = Path("/content/drive").resolve()
        return p == drive_root or drive_root in p.parents
    except Exception:
        return False


def sanitize_filename(filename: str) -> str:
    """Sanitize filename to prevent directory traversal and illegal characters."""
    if not filename or not isinstance(filename, str) or "\0" in filename:
        raise ValidationError("Invalid filename: null bytes or empty string")
    if ".." in filename or "/" in filename or "\\" in filename:
        raise ValidationError("Path traversal or separators in filename are not allowed")
    clean = filename.strip()
    clean = re.sub(r'[\\/*?:"<>|]', "", clean)
    clean = clean.replace("..", "").strip()
    if not clean or clean in {".", ".."}:
        raise ValidationError("Filename is invalid after sanitization")
    if clean.lower() in FORBIDDEN_FILENAMES:
        raise SecurityError(f"Access denied to protected file: {clean}")
    return clean


def sanitize_project_name(name: str) -> str:
    """Sanitize project folder name to prevent path traversal."""
    if not name or not isinstance(name, str) or "\0" in name:
        raise ValidationError("Invalid project name: null bytes or empty string")
    if ".." in name or "/" in name or "\\" in name:
        raise ValidationError("Path traversal or separators in project name are not allowed")
    clean = name.strip()
    clean = re.sub(r"[^a-zA-Z0-9_\-\.]", "_", clean)
    clean = clean.lstrip(".").strip("_")
    if not clean or clean in {".", ".."}:
        raise ValidationError("Project name is invalid")
    return clean


def is_protected_project_dir(target_dir: Path, name: str) -> bool:
    clean = name.strip().lower()
    if clean in {"uploads", ".", ".."}:
        return True
    try:
        resolved = target_dir.resolve()
        if resolved in {get_virals_dir().resolve(), get_uploads_dir().resolve()}:
            return True
    except Exception:
        pass
    return False


def resolve_project_dir(project_name: str, must_exist: bool = True) -> Path:
    """Resolve and validate a project directory strictly inside VIRALS_DIR."""
    if not project_name or not isinstance(project_name, str) or "\0" in project_name:
        raise ValidationError("Invalid project name: null bytes or empty string")
    if ".." in project_name or "/" in project_name or "\\" in project_name:
        raise ValidationError("Path traversal or separators in project name are not allowed")
    raw_clean = project_name.strip()
    if not raw_clean or raw_clean in {".", ".."}:
        raise ValidationError("Project name is invalid")

    virals_root = get_virals_dir().resolve()
    raw_candidate = (virals_root / raw_clean).resolve()
    if raw_candidate.parent != virals_root:
        raise SecurityError("Access denied: project path escapes VIRALS directory")
    if is_protected_project_dir(raw_candidate, raw_clean):
        raise SecurityError(f"Access denied: '{raw_clean}' is a protected directory")
    if raw_candidate.is_dir():
        return raw_candidate

    safe_name = sanitize_project_name(project_name)
    proj_dir = (virals_root / safe_name).resolve()

    if proj_dir != virals_root and virals_root not in proj_dir.parents:
        raise SecurityError("Access denied: project path escapes VIRALS directory")
    if is_protected_project_dir(proj_dir, safe_name):
        raise SecurityError(f"Access denied: '{safe_name}' is a protected directory")

    if must_exist and not proj_dir.is_dir():
        raise FileNotFoundError(f"Project '{safe_name}' not found")
    return proj_dir


def validate_safe_path(
    path_str: str,
    allowed_roots: Optional[List[Path]] = None,
    must_exist: bool = False,
) -> Path:
    """Validate that path resolves within allowed directory boundaries."""
    if not path_str or not isinstance(path_str, str) or "\0" in path_str:
        raise ValidationError("Invalid path: null bytes or empty string")

    using_default = allowed_roots is None
    roots = get_default_allowed_roots() if using_default else allowed_roots
    resolved_roots = [r.resolve() for r in roots]

    virals_dir = get_virals_dir()
    uploads_dir = get_uploads_dir()
    previews_dir = get_previews_dir()

    p = Path(path_str)
    if not p.is_absolute():
        candidate = (virals_dir / p).resolve()
        if not candidate.exists() and (uploads_dir / p).resolve().exists():
            candidate = (uploads_dir / p).resolve()
        elif not candidate.exists() and (previews_dir / p).resolve().exists():
            candidate = (previews_dir / p).resolve()
        target = candidate
    else:
        target = p.resolve()

    if target.name.lower() in FORBIDDEN_FILENAMES:
        raise SecurityError(f"Access denied to protected file: {target.name}")

    is_safe = any(target == root or root in target.parents for root in resolved_roots)
    if not is_safe and using_default and is_drive_path(target):
        is_safe = True
    if not is_safe:
        raise SecurityError("Access denied: path is outside allowed directories")

    if must_exist and not target.exists():
        raise FileNotFoundError(f"Path not found: {target.name}")

    return target


def resolve_input_video_path(video_path: str, transport_mode: str = "stdio") -> Path:
    """Validate an input video path according to active transport trust boundary."""
    if not video_path or not isinstance(video_path, str) or "\0" in video_path:
        raise ValidationError("Invalid video_path: null bytes or empty string")

    if transport_mode == "http":
        target = validate_safe_path(video_path, must_exist=True)
    else:
        target = Path(video_path).expanduser().resolve()
        if target.name.lower() in FORBIDDEN_FILENAMES:
            raise SecurityError(f"Access denied to protected file: {target.name}")
        if not target.exists():
            raise FileNotFoundError(f"Video path not found: {video_path}")

    if target.is_dir():
        raw_candidate = target / "input.mp4"
        if transport_mode == "http":
            candidate = validate_safe_path(str(raw_candidate), must_exist=True)
        else:
            candidate = raw_candidate.resolve()
            if candidate.name.lower() in FORBIDDEN_FILENAMES:
                raise SecurityError(f"Access denied to protected file: {candidate.name}")
        if not candidate.is_file():
            raise FileNotFoundError(f"No input.mp4 found in directory: {target}")
        return candidate

    if not target.is_file():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    if target.suffix.lower() not in ALLOWED_VIDEO_EXTENSIONS:
        raise ValidationError(
            f"Unsupported video extension '{target.suffix}'. Allowed: {sorted(ALLOWED_VIDEO_EXTENSIONS)}"
        )
    return target


def resolve_image_path(image_path: str, transport_mode: str = "stdio") -> Path:
    """Validate an image asset path (e.g. watermark image)."""
    if not image_path or not isinstance(image_path, str) or "\0" in image_path:
        raise ValidationError("Invalid image path: null bytes or empty string")

    if transport_mode == "http":
        target = validate_safe_path(image_path, must_exist=True)
    else:
        target = Path(image_path).expanduser().resolve()
        if not target.is_file():
            raise FileNotFoundError(f"Image file not found: {image_path}")

    if target.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValidationError(
            f"Unsupported image extension '{target.suffix}'. Allowed: {sorted(ALLOWED_IMAGE_EXTENSIONS)}"
        )
    return target


def redact_sensitive_text(text: str) -> str:
    """Scrub API keys, Bearer tokens, and active MCP tokens from logs/errors."""
    if not text:
        return text

    redacted = str(text)
    redacted = re.sub(
        r"(--api-key(?:\s+|=))([^\s\"']+)",
        r"\1[REDACTED]",
        redacted,
        flags=re.IGNORECASE,
    )
    redacted = re.sub(
        r"(Authorization\s*:\s*Bearer\s+)([^\s\"']+)",
        r"\1[REDACTED]",
        redacted,
        flags=re.IGNORECASE,
    )
    redacted = re.sub(r"\bAIza[0-9A-Za-z\-_]{10,}\b", "[REDACTED_GOOGLE_KEY]", redacted)
    redacted = re.sub(r"\bsk-[0-9A-Za-z\-_]{10,}\b", "[REDACTED_API_KEY]", redacted)

    active_token = os.environ.get("VIRALCUTTER_MCP_TOKEN", "").strip()
    if active_token:
        redacted = redacted.replace(active_token, "[REDACTED_MCP_TOKEN]")

    return redacted


def _get_header_ci(headers: Dict[str, str], name: str) -> str:
    target = name.lower()
    for k, v in (headers or {}).items():
        if str(k).lower() == target:
            return str(v)
    return ""


def _strip_port(host: str) -> str:
    val = (host or "").strip().lower()
    if val.startswith("["):
        end_idx = val.find("]")
        if end_idx != -1:
            return val[1:end_idx]
    if val.count(":") == 1:
        return val.split(":", 1)[0]
    return val


def is_loopback_host(client_host: str) -> bool:
    host = _strip_port(client_host)
    return host in {"127.0.0.1", "::1", "localhost"}


def is_proxied_request(headers: Dict[str, str]) -> bool:
    proxy_headers = {
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "cf-connecting-ip",
        "true-client-ip",
        "x-real-ip",
        "forwarded",
    }
    return any(str(k).lower() in proxy_headers and str(v).strip() for k, v in (headers or {}).items())


def authorize_http_request(headers: Dict[str, str], client_host: str = "") -> Tuple[bool, int, str]:
    """Verify Bearer token or loopback-only anonymous policy for Streamable HTTP."""
    token = os.environ.get("VIRALCUTTER_MCP_TOKEN", "").strip()
    allow_anon = os.environ.get("VIRALCUTTER_MCP_ALLOW_ANON", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    auth_header = _get_header_ci(headers, "authorization").strip()

    if token:
        if not auth_header:
            return False, 401, "Unauthorized: Bearer token required"
        parts = auth_header.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return False, 401, "Unauthorized: Authorization header must use Bearer scheme"
        if not hmac.compare_digest(parts[1].strip(), token):
            return False, 401, "Unauthorized: invalid Bearer token"
        return True, 200, ""

    if allow_anon:
        return True, 200, ""

    if is_loopback_host(client_host) and not is_proxied_request(headers):
        return True, 200, ""

    return False, 401, "Unauthorized: VIRALCUTTER_MCP_TOKEN is required for remote or proxied connections"


def _normalize_origin(raw_origin: str) -> Optional[str]:
    """Canonicalize an HTTP(S) origin to 'scheme://host[:port]', or None if invalid."""
    val = (raw_origin or "").strip()
    if not val:
        return None
    try:
        parsed = urllib.parse.urlparse(val)
        port = parsed.port
    except ValueError:
        return None
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.params:
        return None
    if parsed.path not in {"", "/"}:
        return None
    host = parsed.hostname.lower()
    host_fmt = f"[{host}]" if ":" in host else host
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    return f"{scheme}://{host_fmt}:{port}" if port is not None else f"{scheme}://{host_fmt}"


def _get_allowed_origins_and_hosts() -> Tuple[set, set]:
    """Build explicit allowed Origin URLs and Host hostnames from local defaults + env."""
    local_ports: set = {None, 7860, 5173}
    env_port_raw = os.environ.get("VIRALCUTTER_PORT", "").strip()
    if env_port_raw.isdigit():
        env_port = int(env_port_raw)
        if 1 <= env_port <= 65535:
            local_ports.add(None if env_port == 80 else env_port)

    allowed_origins: set = set()
    for lh in ("localhost", "127.0.0.1", "[::1]"):
        for port in local_ports:
            allowed_origins.add(f"http://{lh}" if port is None else f"http://{lh}:{port}")

    extra_raw = os.environ.get("VIRALCUTTER_MCP_ALLOWED_ORIGINS", "")
    for item in extra_raw.split(","):
        norm = _normalize_origin(item)
        if norm:
            allowed_origins.add(norm)

    allowed_hosts: set = {"localhost", "127.0.0.1", "::1"}
    for origin in allowed_origins:
        parsed = urllib.parse.urlparse(origin)
        if parsed.hostname:
            allowed_hosts.add(parsed.hostname.lower())

    extra_hosts = os.environ.get("VIRALCUTTER_MCP_ALLOWED_HOSTS", "")
    for item in extra_hosts.split(","):
        h = _strip_port(item)
        if h:
            allowed_hosts.add(h)

    return allowed_origins, allowed_hosts


def validate_origin_header(headers: Dict[str, str], host_header: str = "") -> Tuple[bool, str]:
    """Prevent DNS rebinding by validating Host and Origin headers against an explicit allowlist."""
    allowed_origins, allowed_hosts = _get_allowed_origins_and_hosts()

    raw_host = (host_header or _get_header_ci(headers, "host")).strip()
    if raw_host:
        if any(ch in raw_host for ch in (",", "@", "/", "\\")) or any(ch.isspace() for ch in raw_host):
            return False, "Forbidden: invalid Host header"
        host_only = _strip_port(raw_host)
        if not host_only or host_only not in allowed_hosts:
            return False, f"Forbidden: Host '{raw_host}' is not allowed"

    origin = _get_header_ci(headers, "origin").strip()
    if not origin:
        return True, ""

    norm_origin = _normalize_origin(origin)
    if norm_origin is None:
        return False, "Forbidden: invalid Origin header"

    if norm_origin in allowed_origins:
        return True, ""

    return False, f"Forbidden: Origin '{origin}' is not allowed"
