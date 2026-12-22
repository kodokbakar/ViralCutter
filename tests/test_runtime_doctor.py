import sys
from unittest.mock import MagicMock

import webui.runtime_doctor as rd


def test_check_onnxruntime_missing_warns(monkeypatch):
    monkeypatch.setattr(
        rd,
        "_import_module",
        lambda name: (False, "failed after 0.01s", "No module named 'onnxruntime'"),
    )

    lines = rd._check_onnxruntime()

    assert len(lines) == 1
    assert lines[0].startswith("⚠️ onnxruntime import:")


def test_check_onnxruntime_cpu_only_warns(monkeypatch):
    mock_ort = MagicMock()
    mock_ort.__version__ = "1.18.0"
    mock_ort.get_available_providers.return_value = ["CPUExecutionProvider"]
    monkeypatch.setitem(sys.modules, "onnxruntime", mock_ort)
    monkeypatch.setattr(rd, "_import_module", lambda name: (True, "1.18.0 imported in 0.01s", None))

    lines = rd._check_onnxruntime()

    assert any("✅ onnxruntime version: 1.18.0" in line for line in lines)
    assert any("✅ onnxruntime providers: CPUExecutionProvider" in line for line in lines)
    assert any(line.startswith("⚠️ onnxruntime CUDA:") for line in lines)


def test_check_onnxruntime_cuda_loads_ok(monkeypatch):
    mock_ort = MagicMock()
    mock_ort.__version__ = "1.18.0"
    mock_ort.get_available_providers.return_value = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    monkeypatch.setitem(sys.modules, "onnxruntime", mock_ort)
    monkeypatch.setattr(rd, "_import_module", lambda name: (True, "1.18.0 imported in 0.01s", None))
    monkeypatch.setattr("scripts.gaming_facecam_detector._has_cuda_onnxruntime", lambda: True)

    lines = rd._check_onnxruntime()

    assert any("✅ onnxruntime version: 1.18.0" in line for line in lines)
    assert any("✅ onnxruntime CUDA:" in line for line in lines)


def test_check_onnxruntime_cuda_listed_but_lib_fails_warns(monkeypatch):
    mock_ort = MagicMock()
    mock_ort.__version__ = "1.18.0"
    mock_ort.get_available_providers.return_value = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    monkeypatch.setitem(sys.modules, "onnxruntime", mock_ort)
    monkeypatch.setattr(rd, "_import_module", lambda name: (True, "1.18.0 imported in 0.01s", None))
    monkeypatch.setattr("scripts.gaming_facecam_detector._has_cuda_onnxruntime", lambda: False)

    lines = rd._check_onnxruntime()

    assert any(
        line.startswith("⚠️ onnxruntime CUDA:") and "failed to load" in line
        for line in lines
    )


def test_check_ffmpeg_encoder_nvenc_ok(monkeypatch):
    monkeypatch.setattr(
        "scripts.gaming_split.get_best_encoder",
        lambda: ("h264_nvenc", "p4", ["-rc", "vbr", "-cq", "23", "-b:v", "0"]),
    )

    lines = rd._check_ffmpeg_encoder()

    assert len(lines) == 1
    assert lines[0].startswith("✅ ffmpeg HW encoder:")
    assert "h264_nvenc" in lines[0]


def test_check_ffmpeg_encoder_libx264_warns(monkeypatch):
    monkeypatch.setattr(
        "scripts.gaming_split.get_best_encoder",
        lambda: ("libx264", "ultrafast", ["-crf", "23"]),
    )

    lines = rd._check_ffmpeg_encoder()

    assert len(lines) == 1
    assert lines[0].startswith("⚠️ ffmpeg HW encoder:")
    assert "libx264" in lines[0]


def test_check_ffmpeg_encoder_exception_warns(monkeypatch):
    def boom():
        raise RuntimeError("ffmpeg probe crashed")

    monkeypatch.setattr("scripts.gaming_split.get_best_encoder", boom)

    lines = rd._check_ffmpeg_encoder()

    assert len(lines) == 1
    assert lines[0].startswith("⚠️ ffmpeg HW encoder:")
    assert "ffmpeg probe crashed" in lines[0]


def test_check_rclone_absent_warns(monkeypatch):
    monkeypatch.setattr("scripts.rclone_client.is_rclone_available", lambda: False)

    lines = rd._check_rclone()

    assert len(lines) == 1
    assert lines[0].startswith("⚠️ rclone:")
    assert "not installed" in lines[0]


def test_check_rclone_installed_zero_remotes_warns(monkeypatch):
    monkeypatch.setattr("scripts.rclone_client.is_rclone_available", lambda: True)
    monkeypatch.setattr("scripts.rclone_client.list_remotes", lambda: [])

    lines = rd._check_rclone()

    assert len(lines) == 1
    assert lines[0].startswith("⚠️ rclone:")
    assert "0 remotes" in lines[0]
    assert "rclone config" in lines[0]


def test_check_rclone_installed_with_remotes_ok_without_leaking_names(monkeypatch):
    monkeypatch.setattr("scripts.rclone_client.is_rclone_available", lambda: True)
    monkeypatch.setattr("scripts.rclone_client.list_remotes", lambda: ["secret_a", "secret_b"])

    lines = rd._check_rclone()

    assert len(lines) == 1
    assert lines[0].startswith("✅ rclone:")
    assert "2 remotes configured" in lines[0]
    assert "secret_a" not in lines[0]
    assert "secret_b" not in lines[0]


def test_check_rclone_exception_warns(monkeypatch):
    monkeypatch.setattr("scripts.rclone_client.is_rclone_available", lambda: True)

    def boom():
        raise RuntimeError("rclone exploded")

    monkeypatch.setattr("scripts.rclone_client.list_remotes", boom)

    lines = rd._check_rclone()

    assert len(lines) == 1
    assert lines[0].startswith("⚠️ rclone:")
    assert "rclone exploded" in lines[0]


def test_check_runtime_optional_warnings_are_non_blocking(monkeypatch):
    monkeypatch.setattr(rd, "_check_python", lambda: [rd._ok("Python", "3.11")])
    monkeypatch.setattr(rd, "_check_torch", lambda: ([rd._ok("torch", "ok")], True))
    monkeypatch.setattr(rd, "_check_nvidia_smi", lambda: ([rd._ok("nvidia-smi", "ok")], True))
    monkeypatch.setattr(rd, "_check_module_imports", lambda: ([rd._ok("imports", "ok")], True))
    monkeypatch.setattr(rd, "_check_ffmpeg", lambda input_video_path=None: ([rd._ok("ffmpeg", "ok")], True))

    monkeypatch.setattr(rd, "_check_onnxruntime", lambda: [rd._warn("onnxruntime CUDA", "broken")])
    monkeypatch.setattr(rd, "_check_ffmpeg_encoder", lambda: [rd._warn("ffmpeg HW encoder", "libx264")])
    monkeypatch.setattr(rd, "_check_rclone", lambda: [rd._warn("rclone", "not installed")])

    report, ready = rd.check_runtime()

    assert ready is True
    assert "Optional runtime checks (non-blocking)" in report
    assert "⚠️ onnxruntime CUDA: broken" in report
    assert "⚠️ ffmpeg HW encoder: libx264" in report
    assert "⚠️ rclone: not installed" in report
    assert "✅ Runtime looks ready" in report
