import importlib
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def _load_gdrive_client():
    """Import scripts.gdrive_client, stubbing googleapiclient if unavailable."""
    try:
        import scripts.gdrive_client as mod
        return mod
    except ImportError:
        fake_pkg = types.ModuleType("googleapiclient")
        fake_discovery = types.ModuleType("googleapiclient.discovery")
        fake_discovery.build = MagicMock()
        fake_http = types.ModuleType("googleapiclient.http")
        fake_http.MediaIoBaseDownload = MagicMock()
        sys.modules.setdefault("googleapiclient", fake_pkg)
        sys.modules["googleapiclient.discovery"] = fake_discovery
        sys.modules["googleapiclient.http"] = fake_http
        if "scripts.gdrive_client" in sys.modules:
            del sys.modules["scripts.gdrive_client"]
        return importlib.import_module("scripts.gdrive_client")


class _FakeDownloader:
    def __init__(self, payload: bytes, fail_after: bool = False):
        self.payload = payload
        self.fail_after = fail_after

    def factory(self, file_obj, _request):
        downloader = MagicMock()

        def _next_chunk():
            file_obj.write(self.payload)
            if self.fail_after:
                raise RuntimeError("network dropped")
            status = MagicMock()
            status.progress.return_value = 1.0
            return status, True

        downloader.next_chunk.side_effect = _next_chunk
        return downloader


def test_reuses_existing_file_when_size_matches(tmp_path):
    mod = _load_gdrive_client()
    payload = b"A" * 4096
    proj = tmp_path / "sample.mp4_12345678"
    proj.mkdir()
    out_file = proj / "input.mp4"
    out_file.write_bytes(payload)

    meta = {"id": "1234567890", "name": "sample.mp4", "mimeType": "video/mp4", "size": str(len(payload))}
    with patch.object(mod, "get_file_metadata", return_value=meta), patch.object(
        mod, "get_drive_service"
    ) as mock_service:
        result_path, result_folder = mod.download_drive_video("1234567890", base_root=str(tmp_path))

    assert Path(result_path) == out_file
    assert Path(result_folder) == proj
    mock_service.assert_not_called()


def test_rejects_mismatched_existing_file_and_redownloads_atomically(tmp_path):
    mod = _load_gdrive_client()
    good_payload = b"B" * 4096
    proj = tmp_path / "sample.mp4_12345678"
    proj.mkdir()
    out_file = proj / "input.mp4"
    # Existing file is >1024 bytes but truncated relative to metadata size.
    out_file.write_bytes(b"X" * 2048)

    meta = {"id": "1234567890", "name": "sample.mp4", "mimeType": "video/mp4", "size": str(len(good_payload))}
    fake_dl = _FakeDownloader(good_payload)
    with patch.object(mod, "get_file_metadata", return_value=meta), patch.object(
        mod, "get_drive_service", return_value=MagicMock()
    ), patch.object(mod, "MediaIoBaseDownload", side_effect=fake_dl.factory):
        result_path, _ = mod.download_drive_video("1234567890", base_root=str(tmp_path))

    assert Path(result_path) == out_file
    assert out_file.read_bytes() == good_payload
    assert not (proj / "input.mp4.part").exists()


def test_removes_part_file_on_download_error(tmp_path):
    mod = _load_gdrive_client()
    proj = tmp_path / "broken.mp4_abcdef12"
    meta = {"id": "abcdef12345", "name": "broken.mp4", "mimeType": "video/mp4", "size": "4096"}
    fake_dl = _FakeDownloader(b"Z" * 2048, fail_after=True)

    with patch.object(mod, "get_file_metadata", return_value=meta), patch.object(
        mod, "get_drive_service", return_value=MagicMock()
    ), patch.object(mod, "MediaIoBaseDownload", side_effect=fake_dl.factory):
        with pytest.raises(RuntimeError, match="network dropped"):
            mod.download_drive_video("abcdef12345", base_root=str(tmp_path))

    assert not (proj / "input.mp4").exists()
    assert not (proj / "input.mp4.part").exists()


def test_removes_part_file_on_downloaded_size_mismatch(tmp_path):
    mod = _load_gdrive_client()
    proj = tmp_path / "short.mp4_abcdef12"
    meta = {"id": "abcdef12345", "name": "short.mp4", "mimeType": "video/mp4", "size": "8192"}
    fake_dl = _FakeDownloader(b"S" * 2048)

    with patch.object(mod, "get_file_metadata", return_value=meta), patch.object(
        mod, "get_drive_service", return_value=MagicMock()
    ), patch.object(mod, "MediaIoBaseDownload", side_effect=fake_dl.factory):
        with pytest.raises(RuntimeError, match="size mismatch"):
            mod.download_drive_video("abcdef12345", base_root=str(tmp_path))

    assert not (proj / "input.mp4").exists()
    assert not (proj / "input.mp4.part").exists()


def test_handles_missing_metadata_size(tmp_path):
    mod = _load_gdrive_client()
    payload = b"M" * 3000
    proj = tmp_path / "nosize.mp4_99999999"
    meta = {"id": "999999999", "name": "nosize.mp4", "mimeType": "video/mp4"}
    fake_dl = _FakeDownloader(payload)

    with patch.object(mod, "get_file_metadata", return_value=meta), patch.object(
        mod, "get_drive_service", return_value=MagicMock()
    ), patch.object(mod, "MediaIoBaseDownload", side_effect=fake_dl.factory):
        result_path, _ = mod.download_drive_video("999999999", base_root=str(tmp_path))

    assert Path(result_path).read_bytes() == payload
    assert not (proj / "input.mp4.part").exists()

    # Reuse when size is unknown and existing file > 1024 B
    with patch.object(mod, "get_file_metadata", return_value=meta), patch.object(
        mod, "get_drive_service"
    ) as mock_service:
        mod.download_drive_video("999999999", base_root=str(tmp_path))
    mock_service.assert_not_called()
