from __future__ import annotations

import asyncio
import datetime
import os
import signal
import subprocess
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import scripts.rclone_client as rclone_client
from webui.backend.core.job_manager import _iter_proc_lines
from webui.backend.schemas.gdrive import GDriveTransferStatusResponse

ACTIVE_STATUSES = ("queued", "running")
TERMINAL_STATUSES = ("completed", "failed", "cancelled")
DEFAULT_MAX_HISTORY = 100


class TransferConflictError(Exception):
    """Raised when an active transfer already targets the same destination path."""


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


_FORCE_KILL_SIG: Optional[int] = getattr(signal, "SIGKILL", None)


def _terminate_proc_group(
    proc: subprocess.Popen,
    sig: Optional[int],
    force: bool = False,
) -> None:
    is_force = force or (_FORCE_KILL_SIG is not None and sig == _FORCE_KILL_SIG)
    try:
        import psutil

        parent = psutil.Process(proc.pid)
        for child in parent.children(recursive=True):
            try:
                if is_force:
                    child.kill()
                else:
                    child.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
    except Exception:
        pass

    try:
        if sig is not None and hasattr(os, "killpg") and hasattr(os, "getpgid"):
            os.killpg(os.getpgid(proc.pid), sig)
        else:
            if is_force:
                proc.kill()
            else:
                proc.terminate()
    except (ProcessLookupError, PermissionError, AttributeError, OSError):
        try:
            if is_force:
                proc.kill()
            else:
                proc.terminate()
        except Exception:
            pass


class GDriveTransfer:
    def __init__(
        self,
        transfer_id: str,
        mode: str,
        remote: str,
        remote_path: str,
        dest_path: Path,
        project_folder: Path,
        expected_size: Optional[int] = None,
        disk_warning: Optional[str] = None,
    ) -> None:
        self.transfer_id = transfer_id
        self.mode = mode
        self.remote = remote
        self.remote_path = remote_path
        self.dest_path = dest_path.resolve()
        self.part_path = Path(f"{self.dest_path}.part")
        self.project_folder = project_folder.resolve()
        self.filename = self.dest_path.name
        self.expected_size = expected_size
        self.disk_warning = disk_warning

        self.status = "queued"
        self.bytes_transferred = 0
        self.total_bytes: Optional[int] = expected_size
        self.percent = 0.0
        self.speed: Optional[str] = None
        self.eta: Optional[str] = None
        self.video_path: Optional[str] = None
        self.error: Optional[str] = None
        self.started_at: str = _now_iso()
        self.ended_at: Optional[str] = None
        self.process: Optional[subprocess.Popen] = None
        self.lock = threading.RLock()

    def to_status_response(self) -> GDriveTransferStatusResponse:
        with self.lock:
            return GDriveTransferStatusResponse(
                transfer_id=self.transfer_id,
                status=self.status,
                mode=self.mode,
                remote=self.remote,
                remote_path=self.remote_path,
                filename=self.filename,
                bytes_transferred=self.bytes_transferred,
                total_bytes=self.total_bytes,
                percent=self.percent,
                speed=self.speed,
                eta=self.eta,
                video_path=self.video_path,
                project_folder=str(self.project_folder),
                error=self.error,
                started_at=self.started_at,
                ended_at=self.ended_at,
                disk_warning=self.disk_warning,
            )


class GDriveTransferManager:
    """Thread-safe manager for asynchronous rclone Google Drive transfers."""

    def __init__(self, max_history: int = DEFAULT_MAX_HISTORY) -> None:
        self._registry_lock = threading.RLock()
        self._transfers: Dict[str, GDriveTransfer] = {}
        self._order: List[str] = []
        self._max_history = max(1, int(max_history))

    def _prune_terminal_locked(self) -> None:
        terminal_ids = [
            tid
            for tid in self._order
            if tid in self._transfers and self._transfers[tid].status in TERMINAL_STATUSES
        ]
        while len(terminal_ids) > self._max_history:
            oldest_id = terminal_ids.pop(0)
            self._transfers.pop(oldest_id, None)
            if oldest_id in self._order:
                self._order.remove(oldest_id)

    def start_rclone_transfer(
        self,
        remote: str,
        remote_path: str,
        dest_path: Path,
        project_folder: Path,
        expected_size: Optional[int] = None,
        disk_warning: Optional[str] = None,
        rclone_bin: Optional[str] = None,
        chunk_size: Optional[str] = None,
        multi_thread_streams: Optional[int] = None,
    ) -> GDriveTransfer:
        resolved_dest = Path(dest_path).resolve()
        dest_key = str(resolved_dest)
        binary = rclone_bin or rclone_client.find_rclone_binary()
        if not binary:
            raise FileNotFoundError("rclone binary is not installed or not found on PATH")

        transfer_id = uuid.uuid4().hex[:12]
        transfer = GDriveTransfer(
            transfer_id=transfer_id,
            mode="rclone",
            remote=remote,
            remote_path=remote_path,
            dest_path=resolved_dest,
            project_folder=project_folder,
            expected_size=expected_size,
            disk_warning=disk_warning,
        )

        # Build & validate command before registering transfer.
        cmd = rclone_client.build_copyto_command(
            rclone_bin=binary,
            remote=remote,
            remote_path=remote_path,
            part_dest_path=transfer.part_path,
            chunk_size=chunk_size,
            multi_thread_streams=multi_thread_streams,
        )

        with self._registry_lock:
            for existing in self._transfers.values():
                with existing.lock:
                    if existing.status in ACTIVE_STATUSES and str(existing.dest_path) == dest_key:
                        raise TransferConflictError(
                            f"An active transfer ({existing.transfer_id}) is already writing to {resolved_dest.name}"
                        )
            self._transfers[transfer_id] = transfer
            self._order.append(transfer_id)
            self._prune_terminal_locked()

        worker = threading.Thread(
            target=self._run_transfer_worker,
            args=(transfer, cmd),
            daemon=True,
            name=f"gdrive-transfer-{transfer_id}",
        )
        worker.start()
        return transfer

    def _prune_after_terminal(self) -> None:
        with self._registry_lock:
            self._prune_terminal_locked()

    def _run_transfer_worker(self, transfer: GDriveTransfer, cmd: List[str]) -> None:
        try:
            transfer.dest_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            with transfer.lock:
                if transfer.status != "cancelled":
                    transfer.status = "failed"
                    transfer.error = rclone_client.redact_stderr(
                        f"Failed to create destination directory: {exc}"
                    )
                    transfer.ended_at = _now_iso()
            self._prune_after_terminal()
            return

        # Cancel-before-spawn guard under per-transfer lock.
        with transfer.lock:
            if transfer.status == "cancelled":
                rclone_client.cleanup_part_file(transfer.part_path)
                return
            try:
                proc = subprocess.Popen(
                    cmd,
                    shell=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    universal_newlines=True,
                    errors="replace",
                    bufsize=1,
                    start_new_session=True,
                )
            except Exception as exc:
                transfer.status = "failed"
                transfer.error = rclone_client.redact_stderr(f"Failed to launch rclone: {exc}")
                transfer.ended_at = _now_iso()
                rclone_client.cleanup_part_file(transfer.part_path)
                proc = None

            if proc is None:
                pass
            else:
                transfer.process = proc
                transfer.status = "running"

        if proc is None:
            self._prune_after_terminal()
            return

        recent_lines: deque = deque(maxlen=10)
        try:
            if proc.stdout is not None:
                for line in _iter_proc_lines(proc.stdout):
                    progress = rclone_client.parse_rclone_progress(line)
                    if progress is not None:
                        with transfer.lock:
                            if transfer.status == "cancelled":
                                continue
                            transfer.bytes_transferred = int(progress["bytes_transferred"])
                            if progress["total_bytes"] is not None:
                                transfer.total_bytes = int(progress["total_bytes"])
                            transfer.percent = float(progress["percent"])
                            if progress["speed"] is not None:
                                transfer.speed = str(progress["speed"])
                            if progress["eta"] is not None:
                                transfer.eta = str(progress["eta"])
                    else:
                        recent_lines.append(line)

            returncode = proc.wait()
        except Exception as exc:
            rclone_client.cleanup_part_file(transfer.part_path)
            with transfer.lock:
                if transfer.status != "cancelled":
                    transfer.status = "failed"
                    transfer.error = rclone_client.redact_stderr(f"Transfer failed: {exc}")
                    transfer.ended_at = _now_iso()
                transfer.process = None
            self._prune_after_terminal()
            return
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except Exception:
                    pass

        with transfer.lock:
            cancelled = transfer.status == "cancelled"
            transfer.process = None

        if cancelled:
            rclone_client.cleanup_part_file(transfer.part_path)
            self._prune_after_terminal()
            return

        if returncode != 0:
            rclone_client.cleanup_part_file(transfer.part_path)
            snippet = rclone_client.redact_stderr(" | ".join(recent_lines))
            err_msg = f"rclone copyto failed (exit {returncode})"
            if snippet:
                err_msg = f"{err_msg}: {snippet}"
            with transfer.lock:
                if transfer.status != "cancelled":
                    transfer.status = "failed"
                    transfer.error = err_msg
                    transfer.ended_at = _now_iso()
            self._prune_after_terminal()
            return

        try:
            final_path = rclone_client.finalize_partial_download(
                transfer.part_path,
                transfer.dest_path,
                expected_size=transfer.expected_size,
            )
            final_size = final_path.stat().st_size
        except Exception as exc:
            rclone_client.cleanup_part_file(transfer.part_path)
            with transfer.lock:
                if transfer.status != "cancelled":
                    transfer.status = "failed"
                    transfer.error = rclone_client.redact_stderr(str(exc))
                    transfer.ended_at = _now_iso()
            self._prune_after_terminal()
            return

        with transfer.lock:
            if transfer.status == "cancelled":
                return
            transfer.status = "completed"
            transfer.video_path = str(final_path)
            transfer.bytes_transferred = final_size
            transfer.total_bytes = final_size
            transfer.percent = 100.0
            transfer.eta = "0s"
            transfer.ended_at = _now_iso()
        self._prune_after_terminal()

    def get_transfer(self, transfer_id: str) -> Optional[GDriveTransfer]:
        with self._registry_lock:
            return self._transfers.get(transfer_id)

    def get_status(self, transfer_id: str) -> Optional[GDriveTransferStatusResponse]:
        transfer = self.get_transfer(transfer_id)
        if transfer is None:
            return None
        return transfer.to_status_response()

    async def cancel_transfer(
        self,
        transfer_id: str,
        timeout: float = 5.0,
    ) -> Optional[Tuple[GDriveTransferStatusResponse, bool]]:
        transfer = self.get_transfer(transfer_id)
        if transfer is None:
            return None

        with transfer.lock:
            if transfer.status in TERMINAL_STATUSES:
                return transfer.to_status_response(), False
            proc = transfer.process
            transfer.status = "cancelled"
            transfer.error = "Transfer was cancelled by user"
            transfer.ended_at = _now_iso()

        if proc is not None and proc.poll() is None:
            _terminate_proc_group(proc, signal.SIGTERM)
            deadline = time.time() + timeout
            while time.time() < deadline:
                if proc.poll() is not None:
                    break
                await asyncio.sleep(0.05)
            if proc.poll() is None:
                _terminate_proc_group(proc, _FORCE_KILL_SIG, force=True)
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass

        rclone_client.cleanup_part_file(transfer.part_path)
        self._prune_after_terminal()
        return transfer.to_status_response(), True


transfer_manager = GDriveTransferManager()
