import io
import os
import threading
import time
from collections import namedtuple
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from webui.backend.api.v1 import gdrive as gdrive_api
from webui.backend.core.gdrive_transfer_manager import (
    GDriveTransferManager,
    transfer_manager,
)
from webui.backend.main import app

client = TestClient(app)
_DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])


def _reset_manager():
    with transfer_manager._registry_lock:
        transfer_manager._transfers.clear()
        transfer_manager._order.clear()


@pytest.fixture(autouse=True)
def _clean_transfers():
    _reset_manager()
    yield
    _reset_manager()


def test_status_reports_rclone_and_disk_fields():
    with patch.object(gdrive_api, "is_colab_drive_available", return_value=False), patch.object(
        gdrive_api, "_oauth_configured", return_value=False
    ), patch("scripts.rclone_client.is_rclone_available", return_value=True), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive", "teamdrive"]
    ), patch.object(
        gdrive_api.shutil, "disk_usage", return_value=_DiskUsage(100 * 1024**3, 60 * 1024**3, 40 * 1024**3)
    ):
        res = client.get("/api/v1/gdrive/status")

    assert res.status_code == 200
    data = res.json()
    assert data["available"] is True
    assert data["mode"] == "rclone"
    assert data["rclone_available"] is True
    assert data["rclone_remotes"] == ["gdrive", "teamdrive"]
    assert data["available_modes"] == ["rclone"]
    assert data["disk_free_bytes"] == 40 * 1024**3
    assert data["disk_total_bytes"] == 100 * 1024**3
    assert data["disk_free_formatted"]


def test_status_graceful_when_rclone_absent():
    with patch.object(gdrive_api, "is_colab_drive_available", return_value=False), patch.object(
        gdrive_api, "_oauth_configured", return_value=False
    ), patch("scripts.rclone_client.is_rclone_available", return_value=False):
        res = client.get("/api/v1/gdrive/status")

    assert res.status_code == 200
    data = res.json()
    assert data["available"] is False
    assert data["mode"] == "unconfigured"
    assert data["rclone_available"] is False
    assert data["rclone_remotes"] == []
    assert data["available_modes"] == []


def test_list_videos_rclone_modes_and_errors():
    sample = [
        {
            "id": "gdrive:clips/ep1.mp4",
            "name": "ep1.mp4",
            "size": 5000,
            "size_formatted": "4.9 KB",
            "modified_time": "2026-01-01T00:00:00Z",
            "path": "clips/ep1.mp4",
            "remote": "gdrive",
            "source_mode": "rclone",
        }
    ]
    with patch("scripts.rclone_client.is_rclone_available", return_value=True), patch(
        "scripts.rclone_client.list_remote_videos", return_value=sample
    ):
        res = client.get("/api/v1/gdrive/videos?mode=rclone&remote=gdrive&query=ep1")
    assert res.status_code == 200
    assert res.json()[0]["source_mode"] == "rclone"

    with patch("scripts.rclone_client.is_rclone_available", return_value=False):
        res_503 = client.get("/api/v1/gdrive/videos?mode=rclone&remote=gdrive")
    assert res_503.status_code == 503

    with patch("scripts.rclone_client.is_rclone_available", return_value=True), patch(
        "scripts.rclone_client.list_remote_videos", side_effect=ValueError("Remote 'bad' not configured")
    ):
        res_400 = client.get("/api/v1/gdrive/videos?mode=rclone&remote=bad")
    assert res_400.status_code == 400

    with patch("scripts.rclone_client.is_rclone_available", return_value=True), patch(
        "scripts.rclone_client.list_remote_videos", side_effect=TimeoutError("timed out")
    ):
        res_504 = client.get("/api/v1/gdrive/videos?mode=rclone&remote=gdrive")
    assert res_504.status_code == 504

    res_bad_mode = client.get("/api/v1/gdrive/videos?mode=ftp")
    assert res_bad_mode.status_code == 400


def test_import_rclone_async_202_and_polling_complete(tmp_path, monkeypatch):
    monkeypatch.setattr(gdrive_api, "VIRALS_DIR", tmp_path)
    monkeypatch.setattr(gdrive_api, "UPLOADS_DIR", tmp_path / "uploads")
    payload = b"V" * 2048

    def _fake_popen(cmd, **kwargs):
        part = Path(cmd[3])
        proc = MagicMock()
        proc.pid = 99999
        proc.poll.return_value = None
        proc.stdout = io.StringIO(
            "1024 B / 2048 B, 50%, 1024 B/s, ETA 1s\r2048 B / 2048 B, 100%, 2048 B/s, ETA 0s\n"
        )
        part.write_bytes(payload)
        proc.wait.return_value = 0
        return proc

    with patch("scripts.rclone_client.is_rclone_available", return_value=True), patch(
        "scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"
    ), patch("scripts.rclone_client.list_remotes", return_value=["gdrive"]), patch.object(
        gdrive_api.shutil, "disk_usage", return_value=_DiskUsage(10 * 1024**3, 0, 10 * 1024**3)
    ), patch("webui.backend.core.gdrive_transfer_manager.subprocess.Popen", side_effect=_fake_popen):
        res = client.post(
            "/api/v1/gdrive/import",
            json={
                "transfer_mode": "rclone",
                "remote": "gdrive",
                "remote_path": "videos/sample.mp4",
                "project_name": "Proj_Rclone",
                "expected_size": len(payload),
            },
        )
        assert res.status_code == 202
        body = res.json()
        assert body["status"] == "queued"
        assert body["mode"] == "rclone"
        tid = body["transfer_id"]
        assert tid

        # Wait briefly for background worker thread to complete
        deadline = time.time() + 3.0
        final = None
        while time.time() < deadline:
            poll = client.get(f"/api/v1/gdrive/transfers/{tid}")
            assert poll.status_code == 200
            final = poll.json()
            if final["status"] == "completed":
                break
            time.sleep(0.05)

    assert final is not None
    assert final["status"] == "completed"
    assert final["percent"] == 100.0
    assert Path(final["video_path"]).read_bytes() == payload
    assert not Path(f"{final['video_path']}.part").exists()


def test_import_rclone_disk_507_and_warning(tmp_path, monkeypatch):
    monkeypatch.setattr(gdrive_api, "VIRALS_DIR", tmp_path)
    monkeypatch.setattr(gdrive_api, "UPLOADS_DIR", tmp_path / "uploads")

    with patch("scripts.rclone_client.is_rclone_available", return_value=True), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive"]
    ), patch.object(
        gdrive_api.shutil, "disk_usage", return_value=_DiskUsage(10_000, 9_500, 500)
    ):
        res_507 = client.post(
            "/api/v1/gdrive/import",
            json={
                "transfer_mode": "rclone",
                "remote": "gdrive",
                "remote_path": "big.mp4",
                "expected_size": 1000,
            },
        )
    assert res_507.status_code == 507

    # Tight space (free >= expected_size but < expected_size + 512 MiB) -> 202 with disk_warning
    fake_proc = MagicMock()
    fake_proc.stdout = io.StringIO("")
    fake_proc.wait.return_value = 0
    with patch("scripts.rclone_client.is_rclone_available", return_value=True), patch(
        "scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"
    ), patch("scripts.rclone_client.list_remotes", return_value=["gdrive"]), patch.object(
        gdrive_api.shutil, "disk_usage", return_value=_DiskUsage(1024**3, 900 * 1024**2, 100 * 1024**2)
    ), patch("webui.backend.core.gdrive_transfer_manager.subprocess.Popen", return_value=fake_proc):
        res_warn = client.post(
            "/api/v1/gdrive/import",
            json={
                "transfer_mode": "rclone",
                "remote": "gdrive",
                "remote_path": "tight.mp4",
                "expected_size": 1024,
            },
        )
    assert res_warn.status_code == 202
    assert res_warn.json()["disk_warning"]


def test_import_rclone_409_duplicate_and_400_injection(tmp_path, monkeypatch):
    monkeypatch.setattr(gdrive_api, "VIRALS_DIR", tmp_path)
    monkeypatch.setattr(gdrive_api, "UPLOADS_DIR", tmp_path / "uploads")

    release = threading.Event()
    started = threading.Event()

    class _BlockingStream:
        def read(self, _n=1024):
            started.set()
            release.wait(timeout=5)
            return b""

        def close(self):
            pass

    proc = MagicMock()
    proc.pid = 424242
    proc.poll.return_value = None
    proc.stdout = _BlockingStream()
    proc.wait.return_value = 0

    with patch("scripts.rclone_client.is_rclone_available", return_value=True), patch(
        "scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"
    ), patch("scripts.rclone_client.list_remotes", return_value=["gdrive"]), patch.object(
        gdrive_api.shutil, "disk_usage", return_value=_DiskUsage(10 * 1024**3, 0, 10 * 1024**3)
    ), patch("webui.backend.core.gdrive_transfer_manager.subprocess.Popen", return_value=proc), patch(
        "webui.backend.core.gdrive_transfer_manager._terminate_proc_group"
    ) as mock_kill:
        res1 = client.post(
            "/api/v1/gdrive/import",
            json={
                "transfer_mode": "rclone",
                "remote": "gdrive",
                "remote_path": "dup.mp4",
                "project_name": "ProjDup",
                "expected_size": 2048,
            },
        )
        assert res1.status_code == 202
        tid = res1.json()["transfer_id"]
        assert started.wait(timeout=2)

        # Duplicate active destination -> 409
        res_dup = client.post(
            "/api/v1/gdrive/import",
            json={
                "transfer_mode": "rclone",
                "remote": "gdrive",
                "remote_path": "dup.mp4",
                "project_name": "ProjDup",
                "expected_size": 2048,
            },
        )
        assert res_dup.status_code == 409

        # Cancel active transfer
        part_file = tmp_path / "ProjDup" / "dup.mp4.part"
        part_file.write_bytes(b"partial")
        proc.poll.side_effect = [None, 0, 0]
        res_cancel = client.post(f"/api/v1/gdrive/transfers/{tid}/cancel")
        assert res_cancel.status_code == 200
        assert res_cancel.json()["status"] == "cancelled"
        assert mock_kill.called
        assert not part_file.exists()

        # Idempotent second cancel
        res_cancel2 = client.post(f"/api/v1/gdrive/transfers/{tid}/cancel")
        assert res_cancel2.status_code == 200
        assert res_cancel2.json()["status"] == "cancelled"
        release.set()

    # Unknown transfer ID -> 404
    assert client.get("/api/v1/gdrive/transfers/doesnotexist").status_code == 404
    assert client.post("/api/v1/gdrive/transfers/doesnotexist/cancel").status_code == 404

    # Security 400s
    with patch("scripts.rclone_client.is_rclone_available", return_value=True), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive"]
    ):
        assert client.post(
            "/api/v1/gdrive/import",
            json={"transfer_mode": "rclone", "remote": ":local:/etc", "remote_path": "passwd"},
        ).status_code == 400
        assert client.post(
            "/api/v1/gdrive/import",
            json={"transfer_mode": "rclone", "remote": "gdrive", "remote_path": "../secret.mp4"},
        ).status_code == 400
        assert client.post(
            "/api/v1/gdrive/import",
            json={"transfer_mode": "rclone", "remote": "gdrive", "remote_path": "-flag.mp4"},
        ).status_code == 400
        assert client.post(
            "/api/v1/gdrive/import",
            json={"transfer_mode": "rclone", "remote": "gdrive", "remote_path": "notes.txt"},
        ).status_code == 400


def test_import_symlink_and_oauth_regressions(tmp_path, monkeypatch):
    import webui.drive_browser as drive_browser

    drive_root = tmp_path / "drive"
    drive_root.mkdir()
    src_video = drive_root / "mounted.mp4"
    src_video.write_bytes(b"MOUNTED_DATA")

    monkeypatch.setattr(drive_browser, "DRIVE_ROOT", str(drive_root))
    monkeypatch.setattr(gdrive_api, "DRIVE_ROOT", str(drive_root))
    monkeypatch.setattr(gdrive_api, "VIRALS_DIR", tmp_path / "virals")
    monkeypatch.setattr(gdrive_api, "UPLOADS_DIR", tmp_path / "virals" / "uploads")

    res_sym = client.post(
        "/api/v1/gdrive/import",
        json={"file_path": str(src_video), "project_name": "MountedProj"},
    )
    assert res_sym.status_code == 200
    dest = Path(res_sym.json()["video_path"])
    assert dest.exists()
    assert os.path.lexists(dest)

    with patch.object(
        gdrive_api,
        "download_drive_video",
        return_value=(str(tmp_path / "virals" / "oauth" / "input.mp4"), str(tmp_path / "virals" / "oauth")),
    ) as mock_dl:
        res_oauth = client.post("/api/v1/gdrive/import", json={"file_id": "1abcDEF234"})
    assert res_oauth.status_code == 200
    assert res_oauth.json()["mode"] == "oauth"
    mock_dl.assert_called_once()


def test_transfer_manager_bounded_history(tmp_path):
    mgr = GDriveTransferManager(max_history=2)
    fake_proc = MagicMock()
    fake_proc.stdout = io.StringIO("")
    fake_proc.wait.return_value = 0

    with patch("webui.backend.core.gdrive_transfer_manager.subprocess.Popen", return_value=fake_proc):
        tids = []
        for idx in range(4):
            dest = tmp_path / f"v{idx}.mp4"
            t = mgr.start_rclone_transfer(
                remote="gdrive",
                remote_path=f"v{idx}.mp4",
                dest_path=dest,
                project_folder=tmp_path,
                rclone_bin="/usr/bin/rclone",
            )
            tids.append(t.transfer_id)
            # Wait briefly so transfer reaches terminal state
            deadline = time.time() + 2
            while time.time() < deadline:
                if t.to_status_response().status in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.02)

    with mgr._registry_lock:
        assert len(mgr._transfers) <= 2


def test_terminate_proc_group_and_cancel_timeout_without_sigkill(tmp_path):
    """Regression: Windows has no signal.SIGKILL; cancel must still terminate/kill."""
    import asyncio
    import signal

    from webui.backend.core.gdrive_transfer_manager import (
        GDriveTransfer,
        _terminate_proc_group,
    )

    proc = MagicMock()
    proc.pid = 999999
    proc.poll.return_value = None

    _terminate_proc_group(proc, signal.SIGTERM)
    assert proc.terminate.called

    mgr = GDriveTransferManager()
    tx = GDriveTransfer(
        transfer_id="tx_hang",
        mode="rclone",
        remote="gdrive",
        remote_path="hang.mp4",
        dest_path=tmp_path / "hang.mp4",
        project_folder=tmp_path,
    )
    tx.process = proc
    tx.status = "running"
    with mgr._registry_lock:
        mgr._transfers[tx.transfer_id] = tx
        mgr._order.append(tx.transfer_id)

    res = asyncio.run(mgr.cancel_transfer("tx_hang", timeout=0.05))
    assert res is not None
    status_resp, cancelled_now = res
    assert cancelled_now is True
    assert status_resp.status == "cancelled"
    assert proc.kill.called


def test_cancel_before_spawn_prevents_popen(tmp_path):
    """Cancelling a queued transfer before the worker spawns must skip Popen."""
    import asyncio

    from webui.backend.core.gdrive_transfer_manager import GDriveTransfer

    mgr = GDriveTransferManager()
    tx = GDriveTransfer(
        transfer_id="tx_pre_cancel",
        mode="rclone",
        remote="gdrive",
        remote_path="early.mp4",
        dest_path=tmp_path / "early.mp4",
        project_folder=tmp_path,
    )
    with mgr._registry_lock:
        mgr._transfers[tx.transfer_id] = tx
        mgr._order.append(tx.transfer_id)

    res = asyncio.run(mgr.cancel_transfer("tx_pre_cancel"))
    assert res is not None
    status_resp, cancelled_now = res
    assert cancelled_now is True
    assert status_resp.status == "cancelled"

    with patch("webui.backend.core.gdrive_transfer_manager.subprocess.Popen") as mock_popen:
        mgr._run_transfer_worker(tx, ["rclone", "copyto", "gdrive:early.mp4", str(tx.part_path)])

    mock_popen.assert_not_called()
    assert tx.to_status_response().status == "cancelled"
    assert not tx.part_path.exists()


def test_import_rclone_distinct_400_errors_and_valid_file_id_source(tmp_path, monkeypatch):
    """Distinguish no configured remotes vs non-rclone/local mount item vs missing remote."""
    monkeypatch.setattr(gdrive_api, "VIRALS_DIR", tmp_path)
    monkeypatch.setattr(gdrive_api, "UPLOADS_DIR", tmp_path / "uploads")

    # (a) No remotes configured -> actionable 400 mentioning rclone config / Symlink
    with patch("scripts.rclone_client.is_rclone_available", return_value=True), patch(
        "scripts.rclone_client.list_remotes", return_value=[]
    ):
        res_no_remotes = client.post(
            "/api/v1/gdrive/import",
            json={
                "transfer_mode": "rclone",
                "file_id": "/content/drive/MyDrive/mounted.mp4",
                "file_path": "/content/drive/MyDrive/mounted.mp4",
            },
        )
    assert res_no_remotes.status_code == 400
    detail_no_remotes = res_no_remotes.json()["detail"].lower()
    assert "no rclone remotes" in detail_no_remotes
    assert "rclone config" in detail_no_remotes

    # (b) Remotes configured, but selected item is a local mount path without remote
    with patch("scripts.rclone_client.is_rclone_available", return_value=True), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive"]
    ):
        res_local_item = client.post(
            "/api/v1/gdrive/import",
            json={
                "transfer_mode": "rclone",
                "file_id": "/content/drive/MyDrive/mounted.mp4",
                "file_path": "/content/drive/MyDrive/mounted.mp4",
            },
        )
        res_win_local = client.post(
            "/api/v1/gdrive/import",
            json={
                "transfer_mode": "rclone",
                "file_id": "C:\\drive\\mounted.mp4",
                "file_path": "C:\\drive\\mounted.mp4",
            },
        )
        res_abs_remote_path = client.post(
            "/api/v1/gdrive/import",
            json={
                "transfer_mode": "rclone",
                "remote": "gdrive",
                "remote_path": "/content/drive/MyDrive/mounted.mp4",
            },
        )
        res_missing_remote = client.post(
            "/api/v1/gdrive/import",
            json={
                "transfer_mode": "rclone",
                "file_id": "1abcDEF234",
            },
        )

    assert res_local_item.status_code == 400
    assert "not from an rclone remote" in res_local_item.json()["detail"].lower()
    assert res_win_local.status_code == 400
    assert "not from an rclone remote" in res_win_local.json()["detail"].lower()
    assert res_abs_remote_path.status_code == 400
    assert "relative" in res_abs_remote_path.json()["detail"].lower()
    assert res_missing_remote.status_code == 400
    assert "requires 'remote'" in res_missing_remote.json()["detail"].lower()

    # (c) Valid rclone source via remote:path in file_id -> 202 Accepted
    fake_proc = MagicMock()
    fake_proc.stdout = io.StringIO("")
    fake_proc.wait.return_value = 0
    with patch("scripts.rclone_client.is_rclone_available", return_value=True), patch(
        "scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"
    ), patch("scripts.rclone_client.list_remotes", return_value=["gdrive"]), patch.object(
        gdrive_api.shutil, "disk_usage", return_value=_DiskUsage(10 * 1024**3, 0, 10 * 1024**3)
    ), patch("webui.backend.core.gdrive_transfer_manager.subprocess.Popen", return_value=fake_proc):
        res_valid = client.post(
            "/api/v1/gdrive/import",
            json={
                "transfer_mode": "rclone",
                "file_id": "gdrive:clips/ep1.mp4",
                "expected_size": 1024,
            },
        )
    assert res_valid.status_code == 202
    assert res_valid.json()["mode"] == "rclone"
    assert res_valid.json()["status"] == "queued"
