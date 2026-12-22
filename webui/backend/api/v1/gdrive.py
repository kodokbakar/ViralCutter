import asyncio
import os
import shutil
from pathlib import Path
from typing import List, Optional, Tuple
from fastapi import APIRouter, HTTPException, Query, Response, status

try:
    from scripts.gdrive_client import (
        CREDENTIALS_PATH,
        TOKEN_PATH,
        download_drive_video,
        format_size,
        is_colab_runtime,
        list_drive_videos as list_oauth_drive_videos,
    )
except ImportError:
    from webui.backend.config import BASE_DIR
    CREDENTIALS_PATH = str(BASE_DIR / "credentials.json")
    TOKEN_PATH = str(BASE_DIR / "token_drive.json")
    download_drive_video = None
    list_oauth_drive_videos = None

    def format_size(size):
        if not size:
            return "unknown size"
        size = int(size)
        for unit in ["B", "KB", "MB", "GB"]:
            if size < 1024:
                return f"{size:.1f} {unit}" if unit != "B" else f"{size} {unit}"
            size /= 1024
        return f"{size:.1f} TB"

import scripts.rclone_client as rclone_client
from webui.backend.config import ALLOWED_VIDEO_EXTENSIONS, UPLOADS_DIR, VIRALS_DIR
from webui.backend.core.gdrive_transfer_manager import (
    TransferConflictError,
    transfer_manager,
)
from webui.backend.core.security import sanitize_filename, sanitize_project_name
from webui.backend.schemas.gdrive import (
    GDriveExportRequest,
    GDriveExportResponse,
    GDriveImportRequest,
    GDriveImportResponse,
    GDriveStatusResponse,
    GDriveTransferCancelResponse,
    GDriveTransferStatusResponse,
    GDriveVideoItem,
)
import webui.drive_browser as drive_browser
from webui.drive_browser import (
    DRIVE_ROOT,
    is_colab_drive_available,
    list_drive_videos as list_colab_drive_videos,
)
from webui.project_export import build_project_zip

router = APIRouter()

MIN_DISK_MARGIN_BYTES = 512 * 1024 * 1024  # 512 MiB
UNKNOWN_SIZE_WARN_BYTES = 1024 * 1024 * 1024  # 1 GiB
VALID_LIST_MODES = {"colab_mount", "oauth", "rclone"}
VALID_TRANSFER_MODES = {"symlink", "rclone", "oauth"}


def _validate_drive_path(path_str: str) -> Path:
    if not path_str or "\0" in path_str:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid drive path: empty string or null byte",
        )
    target = Path(path_str).resolve()
    current_drive_root = Path(getattr(drive_browser, "DRIVE_ROOT", DRIVE_ROOT)).resolve()
    allowed_roots = [current_drive_root, Path("/content/drive").resolve()]
    if not any(target == r or r in target.parents for r in allowed_roots):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: path is outside allowed Google Drive mount boundary",
        )
    return target


def _get_disk_usage_for_path(target_path: Path) -> Tuple[Optional[int], Optional[int]]:
    """Measure (free_bytes, total_bytes) on the nearest existing parent of target_path."""
    probe = Path(target_path)
    try:
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        if not probe.exists():
            probe = Path.cwd()
        usage = shutil.disk_usage(probe)
        return int(usage.free), int(usage.total)
    except OSError:
        return None, None


def _probe_rclone() -> Tuple[bool, List[str]]:
    available = rclone_client.is_rclone_available()
    if not available:
        return False, []
    return True, rclone_client.list_remotes()


def _oauth_configured() -> bool:
    return os.path.exists(TOKEN_PATH) or os.path.exists(CREDENTIALS_PATH)


@router.get("/status", response_model=GDriveStatusResponse)
async def get_gdrive_status():
    """
    Check availability and mode of Google Drive integration (Colab FUSE mount, OAuth API, or rclone).
    """
    colab_ok = is_colab_drive_available()
    oauth_ok = _oauth_configured()
    rclone_ok, rclone_remotes = await asyncio.to_thread(_probe_rclone)
    disk_free_bytes, disk_total_bytes = await asyncio.to_thread(_get_disk_usage_for_path, VIRALS_DIR)
    disk_free_formatted = format_size(disk_free_bytes) if disk_free_bytes is not None else None

    available_modes: List[str] = []
    if colab_ok:
        available_modes.append("colab_mount")
    if oauth_ok:
        available_modes.append("oauth")
    if rclone_ok:
        available_modes.append("rclone")

    if colab_ok:
        mode = "colab_mount"
        message = "Google Drive mounted via Colab (/content/drive/MyDrive)"
    elif oauth_ok:
        mode = "oauth"
        message = "Google Drive API credentials configured"
    elif rclone_ok:
        mode = "rclone"
        if rclone_remotes:
            message = f"rclone available with {len(rclone_remotes)} configured remote(s)"
        else:
            message = "rclone is installed, but no remotes are configured yet"
    else:
        mode = "unconfigured"
        message = "Google Drive is not mounted, rclone is unavailable, and no credentials.json / token_drive.json was found"

    return GDriveStatusResponse(
        available=bool(available_modes),
        mode=mode,
        message=message,
        rclone_available=rclone_ok,
        rclone_remotes=rclone_remotes,
        available_modes=available_modes,
        disk_free_bytes=disk_free_bytes,
        disk_free_formatted=disk_free_formatted,
        disk_total_bytes=disk_total_bytes,
    )


def _list_colab_items(query: str, limit: int, force_refresh: bool) -> List[GDriveVideoItem]:
    try:
        pairs = list_colab_drive_videos(search_query=query, limit=limit, force_refresh=force_refresh)
        items = []
        for _label, full_path in pairs:
            fname = os.path.basename(full_path)
            try:
                sz = os.path.getsize(full_path)
            except OSError:
                sz = None
            items.append(
                GDriveVideoItem(
                    id=full_path,
                    name=fname,
                    size=sz,
                    size_formatted=format_size(sz) if sz else "unknown size",
                    path=full_path,
                    source_mode="colab_mount",
                )
            )
        return items
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to scan Colab Drive: {e}",
        )


def _list_oauth_items(query: str, limit: int) -> List[GDriveVideoItem]:
    if list_oauth_drive_videos is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google Drive client library (google-api-python-client) is not installed",
        )
    try:
        files = list_oauth_drive_videos(search_query=query, page_size=limit)
        items = []
        for f in files:
            sz = int(f.get("size")) if f.get("size") else None
            items.append(
                GDriveVideoItem(
                    id=f["id"],
                    name=f.get("name", "Untitled"),
                    size=sz,
                    size_formatted=format_size(sz),
                    modified_time=f.get("modifiedTime"),
                    path=None,
                    source_mode="oauth",
                )
            )
        return items
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to query Drive API: {e}",
        )


def _list_rclone_items(query: str, limit: int, remote: Optional[str]) -> List[GDriveVideoItem]:
    if not rclone_client.is_rclone_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="rclone binary is not installed or not available on PATH",
        )

    target_remote = remote
    if not target_remote:
        remotes = rclone_client.list_remotes()
        if not remotes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No rclone remotes are configured",
            )
        target_remote = remotes[0]

    try:
        raw_items = rclone_client.list_remote_videos(
            remote=target_remote,
            search_query=query,
            limit=limit,
        )
        return [GDriveVideoItem(**item) for item in raw_items]
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e))
    except TimeoutError as e:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=str(e))
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list rclone remote videos: {rclone_client.redact_stderr(str(e))}",
        )


@router.get("/videos", response_model=List[GDriveVideoItem])
async def list_videos(
    query: str = Query("", description="Optional search filter for video filename"),
    limit: int = Query(50, ge=1, le=200, description="Max videos to return"),
    force_refresh: bool = Query(False, description="Bypass cache and force rescanning"),
    mode: Optional[str] = Query(None, description="Optional source mode: colab_mount, oauth, or rclone"),
    remote: Optional[str] = Query(None, description="Optional rclone remote name when mode=rclone"),
):
    """
    List video files available on Google Drive.
    """
    if mode is not None:
        normalized_mode = mode.strip().lower()
        if normalized_mode not in VALID_LIST_MODES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid mode '{mode}'. Expected one of: {', '.join(sorted(VALID_LIST_MODES))}",
            )
        if normalized_mode == "rclone":
            return await asyncio.to_thread(_list_rclone_items, query, limit, remote)
        if normalized_mode == "colab_mount":
            if not is_colab_drive_available():
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Google Drive is not mounted via Colab",
                )
            return await asyncio.to_thread(_list_colab_items, query, limit, force_refresh)
        if normalized_mode == "oauth":
            if not _oauth_configured():
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Google Drive OAuth credentials are not configured",
                )
            return await asyncio.to_thread(_list_oauth_items, query, limit)

    # Default precedence: colab_mount -> oauth -> rclone -> []
    if is_colab_drive_available():
        return await asyncio.to_thread(_list_colab_items, query, limit, force_refresh)

    if _oauth_configured():
        return await asyncio.to_thread(_list_oauth_items, query, limit)

    rclone_ok, rclone_remotes = await asyncio.to_thread(_probe_rclone)
    if rclone_ok and (remote or rclone_remotes):
        return await asyncio.to_thread(_list_rclone_items, query, limit, remote or rclone_remotes[0])

    # Not configured
    return []


def _looks_like_local_path(value: Optional[str]) -> bool:
    if not value:
        return False
    stripped = value.strip()
    if not stripped:
        return False
    if stripped.startswith(("/", "\\")):
        return True
    normalized = stripped.replace("\\", "/")
    if len(normalized) >= 3 and normalized[0].isalpha() and normalized[1] == ":" and normalized[2] == "/":
        return True
    current_drive_root = str(getattr(drive_browser, "DRIVE_ROOT", DRIVE_ROOT)).replace("\\", "/").rstrip("/")
    if current_drive_root and (normalized == current_drive_root or normalized.startswith(current_drive_root + "/")):
        return True
    return normalized == "/content/drive" or normalized.startswith("/content/drive/")


def _resolve_rclone_source(request: GDriveImportRequest) -> Tuple[str, str]:
    configured = rclone_client.list_remotes()
    if not configured:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No rclone remotes are configured yet. Run 'rclone config' in Colab or use Symlink import mode.",
        )

    raw_remote = request.remote
    raw_path = request.remote_path

    if (
        not raw_remote
        and request.file_id
        and ":" in request.file_id
        and not request.file_id.startswith(":")
        and not _looks_like_local_path(request.file_id)
    ):
        split_remote, split_path = request.file_id.split(":", 1)
        if split_remote and split_path:
            raw_remote = split_remote
            raw_path = raw_path or split_path

    if not raw_remote:
        if (
            _looks_like_local_path(request.remote_path)
            or _looks_like_local_path(request.file_path)
            or _looks_like_local_path(request.file_id)
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Selected item is not from an rclone remote (local mount path cannot be imported via rclone). "
                    "Switch to Symlink mode or select a video from an rclone remote."
                ),
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="rclone import requires 'remote' and 'remote_path' (or 'remote:path' in file_id)",
        )

    if not raw_path:
        raw_path = request.file_path or request.file_id

    if not raw_path:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="rclone import requires 'remote_path'",
        )

    if _looks_like_local_path(raw_path):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Selected item is not from an rclone remote: 'remote_path' must be a relative path on the remote, "
                "not a local mount path."
            ),
        )

    try:
        clean_remote = rclone_client.validate_remote_name(raw_remote)
        if clean_remote not in configured:
            raise ValueError(f"Remote '{clean_remote}' is not in configured rclone remotes")
        clean_remote_path = rclone_client.validate_remote_path(raw_path)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    return clean_remote, clean_remote_path


@router.post("/import", response_model=GDriveImportResponse)
async def import_drive_video(request: GDriveImportRequest, response: Response):
    """
    Import video from Google Drive into project directory or uploads folder.
    Symlink and OAuth modes return HTTP 200 synchronously.
    rclone mode checks disk space and returns HTTP 202 with a pollable transfer_id.
    """
    if request.transfer_mode is not None:
        transfer_mode = request.transfer_mode.strip().lower()
        if transfer_mode not in VALID_TRANSFER_MODES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid transfer_mode '{request.transfer_mode}'. Expected one of: symlink, rclone, oauth",
            )
    elif request.remote or request.remote_path:
        transfer_mode = "rclone"
    elif request.file_path:
        transfer_mode = "symlink"
    elif request.file_id:
        transfer_mode = "oauth"
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Either file_id, file_path, or remote/remote_path must be provided",
        )

    # Async rclone download mode (returns 202 Accepted)
    if transfer_mode == "rclone":
        if not rclone_client.is_rclone_available():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="rclone binary is not installed or not available on PATH",
            )

        clean_remote, clean_remote_path = await asyncio.to_thread(_resolve_rclone_source, request)
        filename_raw = os.path.basename(clean_remote_path.replace("\\", "/"))
        if os.path.splitext(filename_raw)[1].lower() not in ALLOWED_VIDEO_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported video file extension for '{filename_raw}'",
            )

        safe_name = sanitize_filename(filename_raw)
        if request.project_name:
            safe_proj = sanitize_project_name(request.project_name)
            target_dir = VIRALS_DIR / safe_proj
        else:
            target_dir = UPLOADS_DIR

        dest_path = target_dir / safe_name
        try:
            rclone_client.validate_dest_path(dest_path, target_dir)
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

        expected_size = request.expected_size
        if expected_size is None:
            try:
                expected_size = await asyncio.to_thread(
                    rclone_client.get_remote_file_size,
                    clean_remote,
                    clean_remote_path,
                )
            except ValueError as e:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

        free_bytes, _total_bytes = await asyncio.to_thread(_get_disk_usage_for_path, target_dir)
        disk_warning: Optional[str] = None
        if free_bytes is not None:
            if expected_size is not None and free_bytes < expected_size:
                raise HTTPException(
                    status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
                    detail=(
                        f"Insufficient disk space for rclone download: "
                        f"need {format_size(expected_size)}, only {format_size(free_bytes)} free"
                    ),
                )
            if expected_size is not None:
                margin = max(MIN_DISK_MARGIN_BYTES, int(expected_size * 0.05))
                if free_bytes < expected_size + margin:
                    disk_warning = (
                        f"Low disk space: {format_size(free_bytes)} free for "
                        f"{format_size(expected_size)} download"
                    )
            elif free_bytes < UNKNOWN_SIZE_WARN_BYTES:
                disk_warning = (
                    f"Low disk space ({format_size(free_bytes)} free) and remote file size is unknown"
                )

        try:
            transfer = transfer_manager.start_rclone_transfer(
                remote=clean_remote,
                remote_path=clean_remote_path,
                dest_path=dest_path,
                project_folder=target_dir,
                expected_size=expected_size,
                disk_warning=disk_warning,
            )
        except TransferConflictError as e:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
        except FileNotFoundError as e:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

        response.status_code = status.HTTP_202_ACCEPTED
        return GDriveImportResponse(
            status="queued",
            video_path=str(dest_path),
            project_folder=str(target_dir),
            transfer_id=transfer.transfer_id,
            mode="rclone",
            bytes_total=expected_size,
            disk_free_bytes=free_bytes,
            disk_warning=disk_warning,
        )

    # Colab filesystem path import (symlink #10)
    if transfer_mode == "symlink":
        if not request.file_path:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="file_path must be provided for symlink import mode",
            )
        src_path = _validate_drive_path(request.file_path)
        if not src_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"File not found on drive mount: {src_path.name}",
            )

        safe_name = sanitize_filename(src_path.name)
        if request.project_name:
            safe_proj = sanitize_project_name(request.project_name)
            target_dir = VIRALS_DIR / safe_proj
        else:
            target_dir = UPLOADS_DIR

        await asyncio.to_thread(target_dir.mkdir, parents=True, exist_ok=True)
        dest_path = target_dir / safe_name

        def _import_sync():
            if dest_path.is_symlink() or dest_path.exists():
                try:
                    dest_path.unlink()
                except OSError:
                    pass
            try:
                os.symlink(src_path, dest_path)
            except OSError:
                shutil.copy2(src_path, dest_path)

        await asyncio.to_thread(_import_sync)
        return GDriveImportResponse(
            status="imported",
            video_path=str(dest_path),
            project_folder=str(target_dir),
            mode="symlink",
        )

    # OAuth file download
    if not request.file_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="file_id must be provided for oauth import mode",
        )
    if download_drive_video is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google Drive client library (google-api-python-client) is not installed",
        )
    try:
        video_path, project_folder = await asyncio.to_thread(
            download_drive_video,
            file_id=request.file_id,
            base_root=str(VIRALS_DIR),
        )
        return GDriveImportResponse(
            status="imported",
            video_path=video_path,
            project_folder=project_folder,
            mode="oauth",
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Drive download failed: {e}",
        )


@router.get("/transfers/{transfer_id}", response_model=GDriveTransferStatusResponse)
async def get_transfer_status(transfer_id: str):
    """
    Poll status and progress of an asynchronous rclone transfer.
    """
    status_resp = transfer_manager.get_status(transfer_id)
    if status_resp is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Transfer '{transfer_id}' not found",
        )
    return status_resp


@router.post("/transfers/{transfer_id}/cancel", response_model=GDriveTransferCancelResponse)
async def cancel_transfer(transfer_id: str):
    """
    Cancel an active rclone transfer and clean up its partial file.
    Idempotent for transfers already in a terminal state.
    """
    result = await transfer_manager.cancel_transfer(transfer_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Transfer '{transfer_id}' not found",
        )
    status_resp, cancelled_now = result
    message = (
        "Transfer cancelled"
        if cancelled_now
        else f"Transfer already in terminal state: {status_resp.status}"
    )
    return GDriveTransferCancelResponse(
        transfer_id=status_resp.transfer_id,
        status=status_resp.status,
        message=message,
    )


@router.post("/export", response_model=GDriveExportResponse)
async def export_to_drive(request: GDriveExportRequest):
    """
    Export project artifacts to Google Drive directory.
    """
    safe_proj = sanitize_project_name(request.project_name)
    proj_dir = VIRALS_DIR / safe_proj

    if not proj_dir.is_dir():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project '{safe_proj}' not found",
        )

    # Build zip export
    zip_path_str = await asyncio.to_thread(build_project_zip, str(proj_dir))
    zip_path = Path(zip_path_str)

    # If Colab drive available, copy to destination
    if is_colab_drive_available():
        dest_folder_str = request.destination_folder or "/content/drive/MyDrive/ViralCutter_Exports"
        dest_dir = _validate_drive_path(dest_folder_str)
        await asyncio.to_thread(dest_dir.mkdir, parents=True, exist_ok=True)
        dest_file = dest_dir / zip_path.name
        await asyncio.to_thread(shutil.copy2, zip_path, dest_file)
        return GDriveExportResponse(
            status="exported",
            destination=str(dest_file.resolve()),
        )

    # Otherwise return local export path
    return GDriveExportResponse(
        status="exported_local",
        destination=str(zip_path.resolve()),
    )
