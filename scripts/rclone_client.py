"""Pure-stdlib wrapper around the ``rclone`` CLI for safe Google Drive listing and transfers.

This module intentionally avoids importing ``scripts.gdrive_client`` (which eagerly
imports ``googleapiclient``) and never reads or logs ``rclone.conf`` or OAuth tokens.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple, Union

VIDEO_EXTENSIONS: Tuple[str, ...] = (".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v")

DEFAULT_CHUNK_SIZE = "64M"
DEFAULT_MULTI_THREAD_STREAMS = 4
DEFAULT_STATS_INTERVAL = "1s"
MIN_LIMIT = 1
MAX_LIMIT = 200
MIN_DEPTH = 1
MAX_DEPTH = 5
MIN_STREAMS = 1
MAX_STREAMS = 16

_REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CHUNK_SIZE_RE = re.compile(r"^\d+[KMG]$")
_STATS_INTERVAL_RE = re.compile(r"^\d+(?:\.\d+)?(?:ms|s|m|h)$")
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")

_UNIT_MULTIPLIERS: Dict[str, int] = {
    "B": 1,
    "K": 1024,
    "KI": 1024,
    "KIB": 1024,
    "KB": 1000,
    "M": 1024**2,
    "MI": 1024**2,
    "MIB": 1024**2,
    "MB": 1000**2,
    "G": 1024**3,
    "GI": 1024**3,
    "GIB": 1024**3,
    "GB": 1000**3,
    "T": 1024**4,
    "TI": 1024**4,
    "TIB": 1024**4,
    "TB": 1000**4,
    "P": 1024**5,
    "PI": 1024**5,
    "PIB": 1024**5,
    "PB": 1000**5,
}

# Match rclone --stats-one-line or multi-line "Transferred:" progress lines.
_SIZE_TOKEN = r"(\d+(?:\.\d+)?)\s*(PiB|TiB|GiB|MiB|KiB|PB|TB|GB|MB|KB|Pi|Ti|Gi|Mi|Ki|[KMGTPE]|B)"
_PROGRESS_RE = re.compile(
    rf"(?:Transferred:\s*)?"
    rf"{_SIZE_TOKEN}\s*/\s*(?:{_SIZE_TOKEN}|-|off)"
    rf"(?:\s*,\s*([0-9]+(?:\.[0-9]+)?)%\s*|(?:\s*,\s*-\s*))"
    rf"(?:,\s*([^,\r\n]+?))?"
    rf"(?:,\s*ETA\s*([^\r\n,]+?))?\s*$",
    re.IGNORECASE,
)

# Redact likely secrets/tokens from stderr snippets before returning/raising.
_SECRET_PATTERNS = (
    re.compile(
        r'("(?:access_token|refresh_token|client_secret|id_token|token|password|api_key)"\s*:\s*")[^"]*(")',
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(access_token|refresh_token|client_secret|id_token|token|password|api_key)\s*[=:]\s*\S+",
        re.IGNORECASE,
    ),
    re.compile(r"\b(Bearer)\s+[A-Za-z0-9._\-+/=]+", re.IGNORECASE),
    re.compile(r"\bya29\.[A-Za-z0-9._\-]+"),
    re.compile(r"\b1//[A-Za-z0-9._\-]+"),
)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def redact_stderr(text: Optional[str], max_len: int = 300) -> str:
    """Sanitize and truncate rclone stderr/output so credentials cannot leak."""
    if not text:
        return ""
    cleaned = str(text)
    cleaned = _SECRET_PATTERNS[0].sub(r'\1[REDACTED]\2', cleaned)
    cleaned = _SECRET_PATTERNS[1].sub(r"\1=[REDACTED]", cleaned)
    cleaned = _SECRET_PATTERNS[2].sub(r"\1 [REDACTED]", cleaned)
    cleaned = _SECRET_PATTERNS[3].sub("[REDACTED_TOKEN]", cleaned)
    cleaned = _SECRET_PATTERNS[4].sub("[REDACTED_TOKEN]", cleaned)
    cleaned = re.sub(r"[\r\n]+", " | ", cleaned).strip()
    if len(cleaned) > max_len:
        return cleaned[: max_len - 3] + "..."
    return cleaned


def format_size(size: Optional[Union[int, float]]) -> str:
    """Format byte size into a human-readable string matching gdrive_client."""
    if size is None or size == 0:
        return "unknown size" if size is None else "0 B"
    val = float(int(size))
    if val < 0:
        return "unknown size"
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024:
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


def find_rclone_binary() -> Optional[str]:
    """Return full path to the rclone executable if available on PATH."""
    return shutil.which("rclone")


def is_rclone_available() -> bool:
    """Return True if the rclone binary is installed and discoverable on PATH."""
    return find_rclone_binary() is not None


def validate_remote_name(remote: str) -> str:
    """Validate an rclone remote name and return it without a trailing colon.

    Blocks empty names, control chars, option injection (leading '-'), path
    separators, traversal sequences, and connection-string syntax like ':local:'.
    """
    if not isinstance(remote, str):
        raise ValueError("Invalid rclone remote name: must be a string")
    if "\0" in remote or _has_control_chars(remote):
        raise ValueError("Invalid rclone remote name: contains control or null characters")

    raw = remote.strip()
    if not raw:
        raise ValueError("Invalid rclone remote name: empty")

    if raw.endswith(":") and not raw.endswith("::"):
        raw = raw[:-1]

    if not raw or raw.startswith("-") or ":" in raw or "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError(f"Invalid rclone remote name: {remote!r}")

    if not _REMOTE_NAME_RE.match(raw):
        raise ValueError(f"Invalid rclone remote name: {remote!r}")

    return raw


def validate_remote_path(path: str) -> str:
    """Validate a relative path within an rclone remote.

    Rejects empty strings, null/control chars, leading '-' (option injection),
    leading slashes, Windows drive letters, and '..' traversal segments.
    """
    if not isinstance(path, str):
        raise ValueError("Invalid remote path: must be a string")
    if "\0" in path or _has_control_chars(path):
        raise ValueError("Invalid remote path: contains control or null characters")

    stripped = path.strip()
    if not stripped:
        raise ValueError("Invalid remote path: empty")
    if stripped.startswith("-"):
        raise ValueError("Invalid remote path: must not start with '-'")
    if _DRIVE_LETTER_RE.match(stripped):
        raise ValueError("Invalid remote path: drive letter prefix not allowed")

    normalized = stripped.replace("\\", "/")
    if normalized.startswith("/"):
        raise ValueError("Invalid remote path: absolute path not allowed")

    segments = normalized.split("/")
    if any(seg == ".." for seg in segments):
        raise ValueError("Invalid remote path: parent traversal '..' not allowed")

    clean_segments = [seg for seg in segments if seg and seg != "."]
    if not clean_segments:
        raise ValueError("Invalid remote path: empty after normalization")

    result = "/".join(clean_segments)
    if result.startswith("-"):
        raise ValueError("Invalid remote path: must not start with '-'")
    return result


def validate_dest_path(dest: Union[str, Path], allowed_root: Union[str, Path]) -> Path:
    """Validate that a local destination path resolves inside allowed_root."""
    dest_str = str(dest) if dest is not None else ""
    if not dest_str or "\0" in dest_str or _has_control_chars(dest_str):
        raise ValueError("Invalid destination path: empty, null, or control character")

    basename = os.path.basename(dest_str.replace("\\", "/"))
    if not basename or basename.startswith("-"):
        raise ValueError("Invalid destination path: empty or option-like filename")

    root_resolved = Path(allowed_root).resolve()
    dest_resolved = Path(dest_str).resolve()
    if dest_resolved != root_resolved and root_resolved not in dest_resolved.parents:
        raise ValueError("Invalid destination path: escapes allowed root directory")

    return dest_resolved


def list_remotes(timeout: float = 10.0) -> List[str]:
    """Return configured rclone remote names (without trailing colons).

    Returns an empty list if rclone is missing, times out, or exits non-zero.
    """
    rclone_bin = find_rclone_binary()
    if not rclone_bin:
        return []

    try:
        res = subprocess.run(
            [rclone_bin, "listremotes"],
            shell=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return []

    if res.returncode != 0 or not res.stdout:
        return []

    remotes: List[str] = []
    seen = set()
    for line in res.stdout.splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        if candidate.endswith(":"):
            candidate = candidate[:-1]
        if _REMOTE_NAME_RE.match(candidate) and candidate not in seen:
            seen.add(candidate)
            remotes.append(candidate)
    return remotes


def _ensure_remote_allowed(remote: str, timeout: float = 10.0) -> str:
    clean_remote = validate_remote_name(remote)
    configured = list_remotes(timeout=timeout)
    if clean_remote not in configured:
        raise ValueError(f"Remote '{clean_remote}' is not in configured rclone remotes")
    return clean_remote


def _run_capture_with_timeout(cmd: List[str], timeout: float) -> Tuple[int, str, str]:
    proc = subprocess.Popen(
        cmd,
        shell=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
        raise TimeoutError(f"rclone command timed out after {timeout}s")
    return proc.returncode, stdout or "", stderr or ""


def list_remote_videos(
    remote: str,
    search_query: str = "",
    limit: int = 50,
    max_depth: int = 3,
    base_path: str = "",
    timeout: float = 30.0,
) -> List[Dict[str, object]]:
    """List video files on a configured rclone remote using lsjson.

    Filters locally by VIDEO_EXTENSIONS and case-insensitive substring match on
    file Name/Path to avoid remote glob injection.
    """
    rclone_bin = find_rclone_binary()
    if not rclone_bin:
        raise FileNotFoundError("rclone binary is not installed or not found on PATH")

    clean_remote = _ensure_remote_allowed(remote)
    if base_path and str(base_path).strip():
        clean_base = validate_remote_path(base_path)
        target = f"{clean_remote}:{clean_base}"
    else:
        clean_base = ""
        target = f"{clean_remote}:"

    clamped_limit = max(MIN_LIMIT, min(int(limit), MAX_LIMIT))
    clamped_depth = max(MIN_DEPTH, min(int(max_depth), MAX_DEPTH))

    cmd = [
        rclone_bin,
        "lsjson",
        "--files-only",
        "--recursive",
        "--max-depth",
        str(clamped_depth),
        "--fast-list",
        target,
    ]

    returncode, stdout, stderr = _run_capture_with_timeout(cmd, timeout=timeout)
    if returncode != 0:
        detail = redact_stderr(stderr) or f"exit code {returncode}"
        raise RuntimeError(f"rclone lsjson failed: {detail}")

    try:
        entries = json.loads(stdout) if stdout.strip() else []
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"rclone lsjson returned invalid JSON: {exc}") from exc

    if not isinstance(entries, list):
        raise RuntimeError("rclone lsjson returned unexpected payload type")

    needle = (search_query or "").strip().lower()
    items: List[Dict[str, object]] = []

    for entry in entries:
        if not isinstance(entry, dict) or entry.get("IsDir"):
            continue
        name = str(entry.get("Name") or "")
        raw_path = str(entry.get("Path") or name).replace("\\", "/").lstrip("/")
        if not name:
            name = os.path.basename(raw_path)
        if not name.lower().endswith(VIDEO_EXTENSIONS):
            continue

        rel_path = f"{clean_base}/{raw_path}" if clean_base else raw_path
        if needle and needle not in name.lower() and needle not in rel_path.lower():
            continue

        raw_size = entry.get("Size")
        size_int: Optional[int] = None
        if raw_size is not None:
            try:
                parsed = int(raw_size)
                if parsed >= 0:
                    size_int = parsed
            except (ValueError, TypeError):
                size_int = None

        items.append(
            {
                "id": f"{clean_remote}:{rel_path}",
                "name": name,
                "size": size_int,
                "size_formatted": format_size(size_int),
                "modified_time": entry.get("ModTime"),
                "path": rel_path,
                "remote": clean_remote,
                "source_mode": "rclone",
            }
        )
        if len(items) >= clamped_limit:
            break

    return items


def get_remote_file_size(
    remote: str,
    remote_path: str,
    timeout: float = 15.0,
) -> Optional[int]:
    """Best-effort query for remote file size in bytes via ``rclone lsjson --stat``."""
    clean_remote = _ensure_remote_allowed(remote)
    clean_path = validate_remote_path(remote_path)

    rclone_bin = find_rclone_binary()
    if not rclone_bin:
        return None

    cmd = [rclone_bin, "lsjson", "--stat", f"{clean_remote}:{clean_path}"]
    try:
        returncode, stdout, _ = _run_capture_with_timeout(cmd, timeout=timeout)
    except (TimeoutError, OSError):
        return None

    if returncode != 0 or not stdout.strip():
        return None

    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return None

    if not isinstance(data, dict):
        return None

    raw_size = data.get("Size")
    if raw_size is None:
        return None
    try:
        parsed = int(raw_size)
        return parsed if parsed >= 0 else None
    except (ValueError, TypeError):
        return None


def _parse_size_to_bytes(number_str: str, unit_str: str) -> int:
    multiplier = _UNIT_MULTIPLIERS.get(unit_str.upper(), 1)
    return int(round(float(number_str) * multiplier))


def parse_rclone_progress(line: str) -> Optional[Dict[str, object]]:
    """Parse an rclone ``--stats-one-line`` or ``Transferred:`` progress line."""
    if not line or not isinstance(line, str):
        return None

    stripped = line.strip()
    if not stripped:
        return None

    match = _PROGRESS_RE.search(stripped)
    if not match:
        return None

    sent_num, sent_unit, total_num, total_unit, pct_str, speed_raw, eta_raw = match.groups()
    try:
        bytes_transferred = _parse_size_to_bytes(sent_num, sent_unit)
    except ValueError:
        return None

    total_bytes: Optional[int] = None
    if total_num and total_unit:
        try:
            parsed_total = _parse_size_to_bytes(total_num, total_unit)
            total_bytes = parsed_total if parsed_total > 0 else None
        except ValueError:
            total_bytes = None

    if pct_str is not None:
        try:
            percent = float(pct_str)
        except ValueError:
            percent = 0.0
    elif total_bytes:
        percent = (bytes_transferred / total_bytes) * 100.0
    else:
        percent = 0.0

    percent = round(max(0.0, min(100.0, percent)), 1)

    speed = speed_raw.strip() if speed_raw else None
    if speed == "-":
        speed = None

    eta = eta_raw.strip() if eta_raw else None
    if eta == "-":
        eta = None

    return {
        "bytes_transferred": bytes_transferred,
        "total_bytes": total_bytes,
        "percent": percent,
        "speed": speed,
        "eta": eta,
    }


def build_copyto_command(
    rclone_bin: str,
    remote: str,
    remote_path: str,
    part_dest_path: Union[str, Path],
    chunk_size: Optional[str] = None,
    multi_thread_streams: Optional[int] = None,
    stats_interval: str = DEFAULT_STATS_INTERVAL,
) -> List[str]:
    """Build a validated argv list for ``rclone copyto`` into a ``.part`` file."""
    if not rclone_bin or "\0" in rclone_bin or _has_control_chars(rclone_bin):
        raise ValueError("Invalid rclone binary path")

    clean_remote = validate_remote_name(remote)
    clean_remote_path = validate_remote_path(remote_path)

    part_str = str(part_dest_path) if part_dest_path is not None else ""
    if not part_str or "\0" in part_str or _has_control_chars(part_str):
        raise ValueError("Invalid destination path")
    if os.path.basename(part_str.replace("\\", "/")).startswith("-"):
        raise ValueError("Invalid destination path: filename must not start with '-'")

    effective_chunk = (
        chunk_size
        if chunk_size is not None
        else os.environ.get("VIRALCUTTER_RCLONE_CHUNK_SIZE", DEFAULT_CHUNK_SIZE)
    ).strip().upper()
    if not _CHUNK_SIZE_RE.match(effective_chunk):
        raise ValueError(f"Invalid rclone chunk size: {effective_chunk!r} (expected e.g. '64M')")

    if multi_thread_streams is None:
        env_streams = os.environ.get("VIRALCUTTER_RCLONE_STREAMS", str(DEFAULT_MULTI_THREAD_STREAMS))
        try:
            streams_raw = int(env_streams)
        except ValueError as exc:
            raise ValueError(f"Invalid VIRALCUTTER_RCLONE_STREAMS value: {env_streams!r}") from exc
    else:
        streams_raw = int(multi_thread_streams)
    effective_streams = max(MIN_STREAMS, min(streams_raw, MAX_STREAMS))

    interval_str = str(stats_interval).strip()
    if not _STATS_INTERVAL_RE.match(interval_str):
        raise ValueError(f"Invalid rclone stats interval: {stats_interval!r}")

    return [
        rclone_bin,
        "copyto",
        f"{clean_remote}:{clean_remote_path}",
        part_str,
        "--drive-chunk-size",
        effective_chunk,
        "--multi-thread-streams",
        str(effective_streams),
        "--stats",
        interval_str,
        "--stats-one-line",
        "--stats-log-level",
        "NOTICE",
        "--retries",
        "3",
        "--low-level-retries",
        "10",
    ]


def cleanup_part_file(part_path: Union[str, Path]) -> None:
    """Safely remove a temporary ``.part`` file if it exists."""
    try:
        Path(part_path).unlink(missing_ok=True)
    except OSError:
        pass


def finalize_partial_download(
    part_path: Union[str, Path],
    final_dest: Union[str, Path],
    expected_size: Optional[int] = None,
) -> Path:
    """Verify a completed ``.part`` download and atomically rename it into place.

    On missing, empty, or size-mismatched file, deletes ``.part`` and leaves any
    existing ``final_dest`` untouched.
    """
    part = Path(part_path)
    final = Path(final_dest)

    if not part.is_file():
        cleanup_part_file(part)
        raise RuntimeError("Downloaded rclone partial file is missing")

    actual_size = part.stat().st_size
    if actual_size <= 0:
        cleanup_part_file(part)
        raise RuntimeError("Downloaded rclone partial file is empty")

    if expected_size is not None and actual_size != expected_size:
        cleanup_part_file(part)
        raise RuntimeError(
            f"Downloaded file size mismatch: got {actual_size} bytes, expected {expected_size} bytes"
        )

    os.replace(part, final)
    return final


def copyto_atomic(
    remote: str,
    remote_path: str,
    dest_path: Union[str, Path],
    allowed_root: Union[str, Path],
    expected_size: Optional[int] = None,
    progress_callback: Optional[Callable[[Dict[str, object]], None]] = None,
    chunk_size: Optional[str] = None,
    multi_thread_streams: Optional[int] = None,
    stats_interval: str = DEFAULT_STATS_INTERVAL,
) -> Path:
    """Synchronously download a remote file via rclone into ``.part`` then atomically rename."""
    rclone_bin = find_rclone_binary()
    if not rclone_bin:
        raise FileNotFoundError("rclone binary is not installed or not found on PATH")

    clean_remote = _ensure_remote_allowed(remote)
    clean_remote_path = validate_remote_path(remote_path)
    final_dest = validate_dest_path(dest_path, allowed_root)
    final_dest.parent.mkdir(parents=True, exist_ok=True)
    part_path = Path(f"{final_dest}.part")

    cmd = build_copyto_command(
        rclone_bin=rclone_bin,
        remote=clean_remote,
        remote_path=clean_remote_path,
        part_dest_path=part_path,
        chunk_size=chunk_size,
        multi_thread_streams=multi_thread_streams,
        stats_interval=stats_interval,
    )

    last_lines: List[str] = []
    proc = subprocess.Popen(
        cmd,
        shell=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    try:
        if proc.stdout is not None:
            for raw_line in proc.stdout:
                clean = raw_line.strip()
                if not clean:
                    continue
                progress = parse_rclone_progress(clean)
                if progress is not None:
                    if progress_callback is not None:
                        progress_callback(progress)
                else:
                    last_lines.append(clean)
                    if len(last_lines) > 10:
                        last_lines.pop(0)
        returncode = proc.wait()
    except Exception:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        cleanup_part_file(part_path)
        raise

    if returncode != 0:
        cleanup_part_file(part_path)
        snippet = redact_stderr(" | ".join(last_lines))
        detail = f"rclone copyto failed (exit {returncode})"
        if snippet:
            detail = f"{detail}: {snippet}"
        raise RuntimeError(detail)

    return finalize_partial_download(part_path, final_dest, expected_size=expected_size)
