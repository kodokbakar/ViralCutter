import io
import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from scripts import rclone_client


def test_binary_detection():
    with patch("scripts.rclone_client.shutil.which", return_value="/usr/bin/rclone"):
        assert rclone_client.find_rclone_binary() == "/usr/bin/rclone"
        assert rclone_client.is_rclone_available() is True

    with patch("scripts.rclone_client.shutil.which", return_value=None):
        assert rclone_client.find_rclone_binary() is None
        assert rclone_client.is_rclone_available() is False


def test_list_remotes_parsing_and_filtering():
    completed = subprocess.CompletedProcess(
        args=["rclone", "listremotes"],
        returncode=0,
        stdout="gdrive:\nbackup_1:\ngdrive:\n-badremote:\n:local:\ninvalid/name:\n\n",
        stderr="",
    )
    with patch("scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"), patch(
        "scripts.rclone_client.subprocess.run", return_value=completed
    ) as mock_run:
        remotes = rclone_client.list_remotes()
        assert remotes == ["gdrive", "backup_1"]
        _, kwargs = mock_run.call_args
        assert kwargs.get("shell") is False


def test_list_remotes_missing_error_and_timeout():
    with patch("scripts.rclone_client.find_rclone_binary", return_value=None):
        assert rclone_client.list_remotes() == []

    err_res = subprocess.CompletedProcess(args=["rclone", "listremotes"], returncode=1, stdout="", stderr="boom")
    with patch("scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"), patch(
        "scripts.rclone_client.subprocess.run", return_value=err_res
    ):
        assert rclone_client.list_remotes() == []

    with patch("scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"), patch(
        "scripts.rclone_client.subprocess.run", side_effect=subprocess.TimeoutExpired("rclone", 10)
    ):
        assert rclone_client.list_remotes() == []


@pytest.mark.parametrize(
    "bad_remote",
    [
        "",
        "   ",
        "gdrive\x00evil",
        "gdrive\nfoo",
        "-flag",
        "--config=/etc/passwd",
        ":local:/etc",
        "remote:sub",
        "remote::",
        "a/b",
        "a\\b",
        "..",
        "a..b",
    ],
)
def test_validate_remote_name_rejects_bad_inputs(bad_remote):
    with pytest.raises(ValueError):
        rclone_client.validate_remote_name(bad_remote)


def test_validate_remote_name_accepts_valid():
    assert rclone_client.validate_remote_name("gdrive") == "gdrive"
    assert rclone_client.validate_remote_name("gdrive:") == "gdrive"
    assert rclone_client.validate_remote_name("my_drive-2.0:") == "my_drive-2.0"


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        "video.mp4\x00",
        "dir\r\nfile.mp4",
        "-flag.mp4",
        "--include=*",
        "/etc/passwd",
        "\\windows\\system32\\cmd.exe",
        "C:\\Users\\video.mp4",
        "../secret.mp4",
        "folder/../../secret.mp4",
        "..",
        ".",
    ],
)
def test_validate_remote_path_rejects_bad_inputs(bad_path):
    with pytest.raises(ValueError):
        rclone_client.validate_remote_path(bad_path)


def test_validate_remote_path_accepts_valid():
    assert rclone_client.validate_remote_path("videos/podcast.mp4") == "videos/podcast.mp4"
    assert rclone_client.validate_remote_path("clips\\ep1.mkv") == "clips/ep1.mkv"


def test_validate_dest_path(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    ok = rclone_client.validate_dest_path(root / "sub" / "video.mp4", root)
    assert ok == (root / "sub" / "video.mp4").resolve()

    with pytest.raises(ValueError):
        rclone_client.validate_dest_path(tmp_path / "outside.mp4", root)
    with pytest.raises(ValueError):
        rclone_client.validate_dest_path(root / "-option.mp4", root)
    with pytest.raises(ValueError):
        rclone_client.validate_dest_path(f"{root}/bad\x00.mp4", root)


def test_redact_stderr_scrubs_tokens():
    raw = 'ERROR access_token=secret123 Bearer abc.def.ghi ya29.a0AfH6SMBx "refresh_token": "tok999" 1//0gXYZ'
    cleaned = rclone_client.redact_stderr(raw)
    assert "secret123" not in cleaned
    assert "abc.def.ghi" not in cleaned
    assert "ya29.a0AfH6SMBx" not in cleaned
    assert "tok999" not in cleaned
    assert "1//0gXYZ" not in cleaned
    assert "[REDACTED" in cleaned


def test_list_remote_videos_filtering_clamping_and_shell_false():
    entries = [
        {"Name": "notes.txt", "Path": "notes.txt", "Size": 100, "IsDir": False},
        {"Name": "sub", "Path": "sub", "Size": 0, "IsDir": True},
        {"Name": "Podcast_01.mp4", "Path": "shows/Podcast_01.mp4", "Size": 2048, "ModTime": "2026-01-01T00:00:00Z", "IsDir": False},
        {"Name": "Other.mkv", "Path": "shows/Other.mkv", "Size": 4096, "IsDir": False},
    ]
    fake_proc = MagicMock()
    fake_proc.returncode = 0
    fake_proc.communicate.return_value = (json.dumps(entries), "")

    with patch("scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive"]
    ), patch("scripts.rclone_client.subprocess.Popen", return_value=fake_proc) as mock_popen:
        res = rclone_client.list_remote_videos(
            remote="gdrive:",
            search_query="podcast",
            limit=500,
            max_depth=99,
            base_path="Media",
        )

    cmd = mock_popen.call_args[0][0]
    kwargs = mock_popen.call_args[1]
    assert kwargs["shell"] is False
    assert cmd[0] == "/usr/bin/rclone"
    assert cmd[1] == "lsjson"
    assert "--max-depth" in cmd
    assert cmd[cmd.index("--max-depth") + 1] == "5"
    assert cmd[-1] == "gdrive:Media"

    assert len(res) == 1
    assert res[0]["id"] == "gdrive:Media/shows/Podcast_01.mp4"
    assert res[0]["name"] == "Podcast_01.mp4"
    assert res[0]["size"] == 2048
    assert res[0]["remote"] == "gdrive"
    assert res[0]["source_mode"] == "rclone"


def test_list_remote_videos_rejects_unlisted_remote_and_handles_timeout():
    with patch("scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive"]
    ):
        with pytest.raises(ValueError, match="not in configured"):
            rclone_client.list_remote_videos(remote="other")

    timeout_proc = MagicMock()
    timeout_proc.communicate.side_effect = subprocess.TimeoutExpired("rclone", 1)
    with patch("scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive"]
    ), patch("scripts.rclone_client.subprocess.Popen", return_value=timeout_proc):
        with pytest.raises(TimeoutError):
            rclone_client.list_remote_videos(remote="gdrive", timeout=1)
    timeout_proc.terminate.assert_called_once()


def test_list_remote_videos_redacts_stderr_on_error():
    fake_proc = MagicMock()
    fake_proc.returncode = 1
    fake_proc.communicate.return_value = ("", "auth failed token=supersecret ya29.abc123")
    with patch("scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive"]
    ), patch("scripts.rclone_client.subprocess.Popen", return_value=fake_proc):
        with pytest.raises(RuntimeError) as exc_info:
            rclone_client.list_remote_videos(remote="gdrive")
    assert "supersecret" not in str(exc_info.value)
    assert "ya29.abc123" not in str(exc_info.value)


def test_get_remote_file_size():
    fake_proc = MagicMock()
    fake_proc.returncode = 0
    fake_proc.communicate.return_value = (json.dumps({"Name": "v.mp4", "Size": 123456}), "")
    with patch("scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive"]
    ), patch("scripts.rclone_client.subprocess.Popen", return_value=fake_proc):
        assert rclone_client.get_remote_file_size("gdrive", "v.mp4") == 123456

    fake_proc_bad = MagicMock()
    fake_proc_bad.returncode = 0
    fake_proc_bad.communicate.return_value = ("not json", "")
    with patch("scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive"]
    ), patch("scripts.rclone_client.subprocess.Popen", return_value=fake_proc_bad):
        assert rclone_client.get_remote_file_size("gdrive", "v.mp4") is None


def test_parse_rclone_progress_variants():
    p1 = rclone_client.parse_rclone_progress("12.5 MiB / 100 MiB, 12%, 5.2 MiB/s, ETA 17s")
    assert p1 is not None
    assert p1["bytes_transferred"] == int(round(12.5 * 1024 * 1024))
    assert p1["total_bytes"] == 100 * 1024 * 1024
    assert p1["percent"] == 12.0
    assert p1["speed"] == "5.2 MiB/s"
    assert p1["eta"] == "17s"

    p2 = rclone_client.parse_rclone_progress("Transferred:   250 KB / 1 MB, 25%, 50 KB/s, ETA 15s")
    assert p2 is not None
    assert p2["bytes_transferred"] == 250_000
    assert p2["total_bytes"] == 1_000_000
    assert p2["percent"] == 25.0

    p3 = rclone_client.parse_rclone_progress("512 B / 1024 B, 50%, 512 B/s, ETA 1s")
    assert p3 is not None
    assert p3["bytes_transferred"] == 512
    assert p3["total_bytes"] == 1024

    p4 = rclone_client.parse_rclone_progress("15 MiB / -, -, 2 MiB/s, ETA -")
    assert p4 is not None
    assert p4["total_bytes"] is None
    assert p4["eta"] is None

    p5 = rclone_client.parse_rclone_progress("10 MiB / 10 MiB, 145%, 10 MiB/s, ETA 0s")
    assert p5 is not None
    assert p5["percent"] == 100.0

    assert rclone_client.parse_rclone_progress("2026/01/01 INFO : Starting copy") is None
    assert rclone_client.parse_rclone_progress("") is None


def test_build_copyto_command_flags_and_env(monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_RCLONE_CHUNK_SIZE", "32M")
    monkeypatch.setenv("VIRALCUTTER_RCLONE_STREAMS", "99")
    cmd = rclone_client.build_copyto_command(
        "/usr/bin/rclone",
        "gdrive:",
        "folder/vid.mp4",
        "/tmp/vid.mp4.part",
    )
    assert cmd[:4] == ["/usr/bin/rclone", "copyto", "gdrive:folder/vid.mp4", "/tmp/vid.mp4.part"]
    assert cmd[cmd.index("--drive-chunk-size") + 1] == "32M"
    assert cmd[cmd.index("--multi-thread-streams") + 1] == "16"
    assert "--stats-one-line" in cmd
    assert cmd[cmd.index("--stats-log-level") + 1] == "NOTICE"
    assert cmd[cmd.index("--retries") + 1] == "3"
    assert cmd[cmd.index("--low-level-retries") + 1] == "10"

    with pytest.raises(ValueError):
        rclone_client.build_copyto_command("/usr/bin/rclone", "gdrive", "a.mp4", "/tmp/a.mp4.part", chunk_size="bad")
    with pytest.raises(ValueError):
        rclone_client.build_copyto_command("/usr/bin/rclone", "gdrive", "a.mp4", "/tmp/-bad.part")


def test_copyto_atomic_success_and_failure_cleanup(tmp_path):
    dest = tmp_path / "out.mp4"
    part = tmp_path / "out.mp4.part"
    payload = b"VIDEO_BYTES" * 100

    # Success case
    def _fake_popen_ok(cmd, **kwargs):
        Path(cmd[3]).write_bytes(payload)
        proc = MagicMock()
        proc.stdout = io.StringIO("500 B / 1100 B, 45%, 500 B/s, ETA 1s\n")
        proc.wait.return_value = 0
        return proc

    updates = []
    with patch("scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive"]
    ), patch("scripts.rclone_client.subprocess.Popen", side_effect=_fake_popen_ok):
        final = rclone_client.copyto_atomic(
            "gdrive",
            "clip.mp4",
            dest,
            allowed_root=tmp_path,
            expected_size=len(payload),
            progress_callback=updates.append,
        )
    assert final == dest.resolve()
    assert dest.read_bytes() == payload
    assert not part.exists()
    assert len(updates) == 1
    assert updates[0]["percent"] == 45.0

    # Size mismatch leaves existing dest untouched and removes .part
    def _fake_popen_mismatch(cmd, **kwargs):
        Path(cmd[3]).write_bytes(b"SHORT")
        proc = MagicMock()
        proc.stdout = io.StringIO("")
        proc.wait.return_value = 0
        return proc

    with patch("scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive"]
    ), patch("scripts.rclone_client.subprocess.Popen", side_effect=_fake_popen_mismatch):
        with pytest.raises(RuntimeError, match="size mismatch"):
            rclone_client.copyto_atomic(
                "gdrive", "clip.mp4", dest, allowed_root=tmp_path, expected_size=len(payload)
            )
    assert dest.read_bytes() == payload
    assert not part.exists()

    # Non-zero exit leaves existing dest untouched and removes .part
    def _fake_popen_fail(cmd, **kwargs):
        Path(cmd[3]).write_bytes(b"PARTIAL")
        proc = MagicMock()
        proc.stdout = io.StringIO("ERROR token=secretval failed\n")
        proc.wait.return_value = 2
        return proc

    with patch("scripts.rclone_client.find_rclone_binary", return_value="/usr/bin/rclone"), patch(
        "scripts.rclone_client.list_remotes", return_value=["gdrive"]
    ), patch("scripts.rclone_client.subprocess.Popen", side_effect=_fake_popen_fail):
        with pytest.raises(RuntimeError) as exc_info:
            rclone_client.copyto_atomic("gdrive", "clip.mp4", dest, allowed_root=tmp_path)
    assert "secretval" not in str(exc_info.value)
    assert dest.read_bytes() == payload
    assert not part.exists()
