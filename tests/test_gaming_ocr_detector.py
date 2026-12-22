import builtins
import sys
import types
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from scripts import gaming_ocr_detector as ocr_mod


@pytest.fixture(autouse=True)
def _reset_ocr_engine():
    ocr_mod._OCR_ENGINE = None
    yield
    ocr_mod._OCR_ENGINE = None


def test_is_paddleocr_available_true_and_false():
    fake_pkg = types.ModuleType("paddleocr")
    with patch.dict(sys.modules, {"paddleocr": fake_pkg}):
        assert ocr_mod.is_paddleocr_available() is True

    real_import = builtins.__import__

    def _raise_for_paddle(name, *args, **kwargs):
        if name == "paddleocr" or name.startswith("paddleocr."):
            raise ImportError("No module named 'paddleocr'")
        return real_import(name, *args, **kwargs)

    with patch.dict(sys.modules, {"paddleocr": None}):
        with patch("builtins.__import__", side_effect=_raise_for_paddle):
            assert ocr_mod.is_paddleocr_available() is False


def test_detect_killfeed_events_missing_paddleocr_warns_and_returns_empty(caplog):
    with patch.object(ocr_mod, "is_paddleocr_available", return_value=False):
        with caplog.at_level("WARNING"):
            result = ocr_mod.detect_killfeed_events("video.mp4", "0.7,0.05,0.25,0.12")
    assert result == []
    assert any("PaddleOCR" in rec.message for rec in caplog.records)


def test_score_ocr_text_tiers_confidence_multimatch_and_custom_patterns():
    score_high, labels_high = ocr_mod.score_ocr_text("ACE", confidence=0.9)
    assert score_high == pytest.approx(85.5, abs=0.1)
    assert labels_high == ["ACE"]

    score_impact, labels_impact = ocr_mod.score_ocr_text("HEADSHOT!", confidence=1.0)
    assert score_impact == pytest.approx(80.0, abs=0.1)
    assert labels_impact == ["HEADSHOT"]

    score_generic, labels_generic = ocr_mod.score_ocr_text("MVP player", confidence=1.0)
    assert score_generic == pytest.approx(65.0, abs=0.1)
    assert labels_generic == ["MVP"]

    # Confidence below threshold -> ignored
    assert ocr_mod.score_ocr_text("ACE", confidence=0.49, min_confidence=0.5) == (0.0, [])

    # No matching pattern -> ignored
    assert ocr_mod.score_ocr_text("LOADING MAP", confidence=0.99) == (0.0, [])

    # Multiple hits add +10 bonus per extra match and cap at 100.0
    score_multi, labels_multi = ocr_mod.score_ocr_text("TRIPLE KILL HEADSHOT", confidence=1.0)
    # Matches TRIPLE KILL (82), HEADSHOT (80), KILL (60) -> min(100, 82 + 20) = 100.0
    assert score_multi == 100.0
    assert "TRIPLE KILL" in labels_multi
    assert "HEADSHOT" in labels_multi
    assert "KILL" in labels_multi

    # Custom patterns (mix of bare string and weighted tuple)
    score_custom, labels_custom = ocr_mod.score_ocr_text(
        "Goal! Hat trick!",
        confidence=0.8,
        patterns=["hat trick", (r"\bGOAL\b", 90.0)],
    )
    # max_weight=90*0.8=72 + 10*(2-1) = 82.0
    assert score_custom == pytest.approx(82.0, abs=0.1)
    assert labels_custom == ["GOAL", "HAT TRICK"]


def test_cluster_ocr_events_merges_and_separates_windows():
    raw = [
        {"timestamp": 10.0, "score": 60.0, "matched_patterns": ["KILL"], "raw_text": "kill 1"},
        {"timestamp": 12.0, "score": 95.0, "matched_patterns": ["ACE", "KILL"], "raw_text": "ACE!"},
        {"timestamp": 13.5, "score": 70.0, "matched_patterns": ["HEADSHOT"], "raw_text": "hs"},
        {"timestamp": 25.0, "score": 82.0, "matched_patterns": ["TRIPLE KILL"], "raw_text": "triple"},
    ]
    clustered = ocr_mod.cluster_ocr_events(raw, window_sec=4.0)
    assert len(clustered) == 2

    first = clustered[0]
    assert first["timestamp"] == 12.0
    assert first["hit_count"] == 3
    # 95.0 + 8.0 * (3 - 1) = 111 -> capped to 100.0
    assert first["score"] == 100.0
    assert first["matched_patterns"] == ["ACE", "HEADSHOT", "KILL"]
    assert first["raw_text"] == "ACE!"

    second = clustered[1]
    assert second["timestamp"] == 25.0
    assert second["hit_count"] == 1
    assert second["score"] == 82.0
    assert second["matched_patterns"] == ["TRIPLE KILL"]


def test_extract_ocr_lines_supports_v2_and_v3_shapes():
    v2_result = [
        [
            [[[0, 0], [10, 0], [10, 10], [0, 10]], ("TRIPLE KILL", 0.91)],
            [[[0, 12], [10, 12], [10, 22], [0, 22]], ("ACE", 0.97)],
        ]
    ]
    assert ocr_mod._extract_ocr_lines(v2_result) == [
        ("TRIPLE KILL", 0.91),
        ("ACE", 0.97),
    ]

    v3_result = [
        {
            "rec_texts": ["TEAM WIPE", "   ", "HEADSHOT"],
            "rec_scores": [0.88, 0.5, 0.77],
        }
    ]
    assert ocr_mod._extract_ocr_lines(v3_result) == [
        ("TEAM WIPE", 0.88),
        ("HEADSHOT", 0.77),
    ]

    class _FakeOCRResult:
        rec_texts = ["CLUTCH"]
        rec_scores = [0.95]

    assert ocr_mod._extract_ocr_lines([_FakeOCRResult()]) == [("CLUTCH", 0.95)]
    assert ocr_mod._extract_ocr_lines(None) == []


class _FakeVideoCapture:
    def __init__(self, frames, fps=2.0, opened=True):
        self._frames = frames
        self._fps = fps
        self._opened = opened
        self._idx = 0
        self.grab_calls = 0
        self.read_calls = 0
        self.released = False

    def isOpened(self):
        return self._opened

    def get(self, prop):
        # cv2.CAP_PROP_FPS == 5
        if prop == 5:
            return self._fps
        return 0.0

    def grab(self):
        self.grab_calls += 1
        if self._idx >= len(self._frames):
            return False
        self._idx += 1
        return True

    def read(self):
        self.read_calls += 1
        if self._idx >= len(self._frames):
            return False, None
        frame = self._frames[self._idx]
        self._idx += 1
        return True, frame

    def release(self):
        self.released = True


def _fake_cv2_module(cap_instance):
    mod = types.ModuleType("cv2")
    mod.CAP_PROP_FPS = 5
    mod.VideoCapture = MagicMock(return_value=cap_instance)
    return mod


def test_detect_killfeed_events_local_crop_stride_and_release():
    frames = [np.zeros((100, 200, 3), dtype=np.uint8) for _ in range(10)]
    cap = _FakeVideoCapture(frames, fps=2.0)  # stride 1.0s -> every 2 frames
    fake_cv2 = _fake_cv2_module(cap)

    engine = MagicMock()
    engine.ocr.side_effect = [
        [[[None, ("warmup", 0.9)]]],  # t=0.0 (frame 0)
        [[[None, ("ACE", 0.9)]]],     # t=1.0 (frame 2)
        [[[None, ("", 0.9)]]],        # t=2.0 (frame 4)
        [[[None, ("HEADSHOT", 0.8)]]],  # t=3.0 (frame 6)
        [[[None, ("nope", 0.9)]]],    # t=4.0 (frame 8)
    ]

    with patch.object(ocr_mod, "is_paddleocr_available", return_value=True), \
         patch.object(ocr_mod, "_get_ocr_engine", return_value=engine), \
         patch.object(ocr_mod, "release_ocr_engine") as mock_release, \
         patch.dict(sys.modules, {"cv2": fake_cv2}), \
         patch("scripts.gaming_facecam_detector.is_remote_or_fuse_path", return_value=False):
        events = ocr_mod.detect_killfeed_events(
            video_path="local.mp4",
            killfeed_box_str="0.5,0.0,0.5,0.5",
            sample_stride_sec=1.0,
            cluster_window_sec=1.5,
            keep_engine=False,
        )

    assert cap.released is True
    assert cap.read_calls == 6  # 5 sampled frames + 1 EOF read
    assert cap.grab_calls == 5
    assert engine.ocr.call_count == 5
    # Verify ROI crop dimensions: 0.5*200=100w, 0.5*100=50h
    first_roi = engine.ocr.call_args_list[0].args[0]
    assert first_roi.shape == (50, 100, 3)
    mock_release.assert_called_once()
    assert len(events) == 2
    assert events[0]["timestamp"] == 1.0
    assert events[0]["matched_patterns"] == ["ACE"]
    assert events[1]["timestamp"] == 3.0
    assert events[1]["matched_patterns"] == ["HEADSHOT"]


def test_detect_killfeed_events_fuse_scratch_extraction_and_cleanup():
    frames = [np.zeros((64, 128, 3), dtype=np.uint8) for _ in range(2)]
    cap = _FakeVideoCapture(frames, fps=1.0)
    fake_cv2 = _fake_cv2_module(cap)

    engine = MagicMock()
    engine.ocr.return_value = [[[[0, 0], ("VICTORY", 0.95)]]]

    with patch.object(ocr_mod, "is_paddleocr_available", return_value=True), \
         patch.object(ocr_mod, "_get_ocr_engine", return_value=engine), \
         patch.dict(sys.modules, {"cv2": fake_cv2}), \
         patch("scripts.gaming_facecam_detector.is_remote_or_fuse_path", return_value=True), \
         patch("scripts.gaming_facecam_detector.extract_facecam_scratch_video", return_value="/tmp/kf_scratch.mp4") as mock_extract, \
         patch("scripts.gaming_facecam_detector._unlink_quietly") as mock_unlink:
        events = ocr_mod.detect_killfeed_events(
            video_path="/content/drive/MyDrive/vod.mp4",
            killfeed_box_str="0.7,0.05,0.25,0.12",
            sample_stride_sec=1.0,
            max_timestamp=10.0,
            keep_engine=True,
        )

    mock_extract.assert_called_once_with(
        "/content/drive/MyDrive/vod.mp4",
        "0.7,0.05,0.25,0.12",
        max_timestamp=10.0,
    )
    fake_cv2.VideoCapture.assert_called_once_with("/tmp/kf_scratch.mp4")
    # already_cropped=True -> full scratch frame passed uncropped
    assert engine.ocr.call_args_list[0].args[0].shape == (64, 128, 3)
    mock_unlink.assert_called_once_with("/tmp/kf_scratch.mp4")
    assert len(events) == 1
    assert events[0]["matched_patterns"] == ["VICTORY"]


def test_detect_killfeed_events_fuse_scratch_none_aborts_no_fuse_read(caplog, capsys):
    fake_cv2 = MagicMock()
    engine = MagicMock()

    with patch.object(ocr_mod, "is_paddleocr_available", return_value=True), \
         patch.object(ocr_mod, "_get_ocr_engine", return_value=engine), \
         patch.object(ocr_mod, "release_ocr_engine") as mock_release, \
         patch.dict(sys.modules, {"cv2": fake_cv2}), \
         patch("scripts.gaming_facecam_detector.is_remote_or_fuse_path", return_value=True), \
         patch("scripts.gaming_facecam_detector.extract_facecam_scratch_video", return_value=None) as mock_extract:
        with caplog.at_level("WARNING"):
            events = ocr_mod.detect_killfeed_events(
                video_path="/content/drive/MyDrive/vod.mp4",
                killfeed_box_str="0.7,0.05,0.25,0.12",
                max_timestamp=10.0,
                keep_engine=False,
            )

    assert events == []
    mock_extract.assert_called_once_with(
        "/content/drive/MyDrive/vod.mp4",
        "0.7,0.05,0.25,0.12",
        max_timestamp=10.0,
    )
    fake_cv2.VideoCapture.assert_not_called()
    mock_release.assert_called_once()
    captured = capsys.readouterr()
    assert "[OCR] Warning:" in captured.out
    assert "skipping killfeed OCR" in captured.out
    assert any("skipping killfeed OCR" in rec.message for rec in caplog.records)


def test_detect_killfeed_events_handles_ocr_runtime_error_and_releases(caplog):
    frames = [np.zeros((32, 32, 3), dtype=np.uint8)]
    cap = _FakeVideoCapture(frames, fps=1.0)
    fake_cv2 = _fake_cv2_module(cap)

    engine = MagicMock()
    engine.ocr.side_effect = RuntimeError("CUDA out of memory")

    with patch.object(ocr_mod, "is_paddleocr_available", return_value=True), \
         patch.object(ocr_mod, "_get_ocr_engine", return_value=engine), \
         patch.object(ocr_mod, "release_ocr_engine") as mock_release, \
         patch.dict(sys.modules, {"cv2": fake_cv2}), \
         patch("scripts.gaming_facecam_detector.is_remote_or_fuse_path", return_value=False):
        with caplog.at_level("WARNING"):
            events = ocr_mod.detect_killfeed_events(
                video_path="local.mp4",
                killfeed_box_str="0.7,0.05,0.25,0.12",
                keep_engine=False,
            )

    assert events == []
    assert cap.released is True
    mock_release.assert_called_once()
    assert any("CUDA out of memory" in rec.message for rec in caplog.records)


def test_get_ocr_engine_v3_typeerror_fallback():
    calls = []

    def _fake_paddle_ocr(**kwargs):
        calls.append(kwargs)
        if "use_gpu" in kwargs:
            raise TypeError("unexpected keyword argument 'use_gpu'")
        return "v3_engine"

    fake_pkg = types.ModuleType("paddleocr")
    fake_pkg.PaddleOCR = _fake_paddle_ocr

    with patch.dict(sys.modules, {"paddleocr": fake_pkg}), \
         patch.object(ocr_mod, "_has_cuda", return_value=True):
        engine = ocr_mod._get_ocr_engine()

    assert engine == "v3_engine"
    assert "use_gpu" in calls[0]
    assert calls[1] == {"lang": "en", "device": "gpu"}
