import os
import tempfile
import pytest
from scripts.gaming_facecam_detector import (
    compute_mouth_aspect_ratio,
    score_facecam_reaction,
    detect_facecam_reactions,
    auto_detect_facecam_quadrant,
    auto_detect_facecam_box,
    is_remote_or_fuse_path,
    extract_facecam_scratch_video,
    _merge_facecam_windows,
    _extract_facecam_window_clip,
    _run_ffmpeg_scratch_crop,
    FACECAM_QUADRANTS,
)


def test_compute_mouth_aspect_ratio_closed_mouth():
    # 4/5 landmarks standard or custom points
    # p0: left corner, p1: right corner, p2: top lip, p3: bottom lip
    landmarks = [(10.0, 50.0), (90.0, 50.0), (50.0, 48.0), (50.0, 52.0)]
    mar = compute_mouth_aspect_ratio(landmarks)
    assert mar < 0.08


def test_compute_mouth_aspect_ratio_open_mouth():
    landmarks = [(10.0, 50.0), (90.0, 50.0), (50.0, 30.0), (50.0, 70.0)]
    mar = compute_mouth_aspect_ratio(landmarks)
    assert mar > 0.25


def test_compute_mouth_aspect_ratio_edge_cases():
    # Empty or insufficient landmarks
    assert compute_mouth_aspect_ratio([]) == 0.0
    assert compute_mouth_aspect_ratio([(10.0, 20.0), (30.0, 40.0)]) == 0.0
    assert compute_mouth_aspect_ratio(None) == 0.0

    # Zero width / degenerate points
    degenerate = [(50.0, 50.0), (50.0, 50.0), (50.0, 40.0), (50.0, 60.0)]
    assert compute_mouth_aspect_ratio(degenerate) == 0.0

    # NaN / Inf coordinates
    nan_landmarks = [(float("nan"), 50.0), (90.0, 50.0), (50.0, 30.0), (50.0, 70.0)]
    assert compute_mouth_aspect_ratio(nan_landmarks) == 0.0

    # Invalid items
    invalid_landmarks = ["not", "valid", "tuples", "here"]
    assert compute_mouth_aspect_ratio(invalid_landmarks) == 0.0


def test_score_facecam_reaction():
    # Normal talking
    score_norm = score_facecam_reaction(mar=0.05, motion_velocity=2.0)
    assert score_norm < 50.0

    # Screaming / Laughing / Jumping
    score_hype = score_facecam_reaction(mar=0.18, motion_velocity=25.0)
    assert score_hype >= 80.0


def test_score_facecam_reaction_edge_cases():
    # Extreme values clamp to 100.0
    score_extreme = score_facecam_reaction(mar=1.0, motion_velocity=500.0)
    assert score_extreme == 100.0

    # Negative values clamp to 0.0
    score_neg = score_facecam_reaction(mar=-0.5, motion_velocity=-10.0)
    assert score_neg == 0.0

    # NaN / Inf handling
    score_nan = score_facecam_reaction(mar=float("nan"), motion_velocity=float("inf"))
    assert 0.0 <= score_nan <= 100.0

    # String parameter casting
    score_str = score_facecam_reaction(mar="0.18", motion_velocity="25.0")
    assert score_str >= 80.0

    # Low motion velocity (<= 3.0 gives 0 motion score)
    score_low_motion = score_facecam_reaction(mar=0.0, motion_velocity=2.5)
    assert score_low_motion == 0.0


def test_detect_facecam_reactions_empty_or_missing_file():
    events = detect_facecam_reactions("nonexistent_video.mp4")
    assert events == []
    assert detect_facecam_reactions("") == []
    assert detect_facecam_reactions(None) == []


def test_detect_facecam_reactions_empty_candidates(tmp_path):
    dummy_video = tmp_path / "test.mp4"
    dummy_video.write_bytes(b"dummy video data")

    assert detect_facecam_reactions(str(dummy_video), candidate_timestamps=[]) == []
    assert detect_facecam_reactions(str(dummy_video), candidate_timestamps=None) == []


def test_detect_facecam_reactions_fallback(tmp_path):
    dummy_video = tmp_path / "test.mp4"
    dummy_video.write_bytes(b"dummy video data")

    # When facecam is not specified and auto-detection finds nothing, returns [] immediately
    events_none = detect_facecam_reactions(
        str(dummy_video),
        facecam_box_str=None,
        candidate_timestamps=[10.0, 25.5]
    )
    assert events_none == []

    # When facecam box is explicitly provided but CV cannot open/read frames, returns neutral fallback with score 0.0
    events = detect_facecam_reactions(
        str(dummy_video),
        facecam_box_str="0.68,0.05,0.28,0.22",
        candidate_timestamps=[10.0, 25.5]
    )
    assert len(events) == 2
    assert events[0]["timestamp"] == 10.0
    assert events[0]["score"] == 0.0
    assert events[1]["timestamp"] == 25.5
    assert events[1]["score"] == 0.0
    assert "mar" in events[0]
    assert "motion_velocity" in events[0]


def test_detect_facecam_reactions_sanitizes_timestamps(tmp_path):
    dummy_video = tmp_path / "test.mp4"
    dummy_video.write_bytes(b"dummy video data")

    # Mixed valid and invalid timestamps
    events = detect_facecam_reactions(
        str(dummy_video),
        facecam_box_str="0.68,0.05,0.28,0.1493",
        candidate_timestamps=[5.0, float("nan"), -10.0, 15.25]
    )
    assert len(events) == 2
    assert events[0]["timestamp"] == 5.0
    assert events[1]["timestamp"] == 15.25


def test_compute_mouth_aspect_ratio_numpy_ndarray():
    import numpy as np

    arr_closed = np.array([(10.0, 50.0), (90.0, 50.0), (50.0, 48.0), (50.0, 52.0)])
    assert compute_mouth_aspect_ratio(arr_closed) < 0.08

    arr_open = np.array([(10.0, 50.0), (90.0, 50.0), (50.0, 30.0), (50.0, 70.0)])
    assert compute_mouth_aspect_ratio(arr_open) > 0.25

    arr_empty = np.zeros((0, 2))
    assert compute_mouth_aspect_ratio(arr_empty) == 0.0


def test_score_facecam_reaction_boolean_inputs():
    assert score_facecam_reaction(mar=True, motion_velocity=False) == 0.0
    assert score_facecam_reaction(mar=False, motion_velocity=True) == 0.0
    assert score_facecam_reaction(mar=True, motion_velocity=True) == 0.0


def test_detect_facecam_reactions_numpy_and_tuples(tmp_path):
    import numpy as np

    dummy_video = tmp_path / "test.mp4"
    dummy_video.write_bytes(b"dummy video data")

    # candidate_timestamps as numpy array
    events_np = detect_facecam_reactions(
        str(dummy_video),
        facecam_box_str="0.68,0.05,0.28,0.22",
        candidate_timestamps=np.array([10.0, 20.0, 30.0])
    )
    assert len(events_np) == 3
    assert [e["timestamp"] for e in events_np] == [10.0, 20.0, 30.0]

    # candidate_timestamps as tuple
    events_tuple = detect_facecam_reactions(
        str(dummy_video),
        facecam_box_str="0.68,0.05,0.28,0.22",
        candidate_timestamps=(15.0, 5.0)
    )
    assert len(events_tuple) == 2
    assert [e["timestamp"] for e in events_tuple] == [5.0, 15.0]


def test_detect_facecam_reactions_deduplicates_and_sorts(tmp_path):
    dummy_video = tmp_path / "test.mp4"
    dummy_video.write_bytes(b"dummy video data")

    events = detect_facecam_reactions(
        str(dummy_video),
        facecam_box_str="0.68,0.05,0.28,0.22",
        candidate_timestamps=[30.0, 10.0, 30.0, 20.0, 10.0]
    )
    assert len(events) == 3
    assert [e["timestamp"] for e in events] == [10.0, 20.0, 30.0]

def test_detect_facecam_reactions_frame_sampling_mocked(tmp_path):
    import sys
    import numpy as np
    from unittest.mock import MagicMock, patch

    dummy_video = tmp_path / "stream.mp4"
    dummy_video.write_bytes(b"dummy")

    # Create mock cv2 and capture
    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FPS: 30.0,
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1280,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 720,
        mock_cv2.CAP_PROP_FRAME_COUNT: 600,
    }.get(prop, 0)

    # 720x1280 mock frame
    dummy_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, dummy_frame)
    mock_cv2.VideoCapture.return_value = mock_cap

    # Mock face with landmarks
    mock_face = MagicMock()
    mock_face.bbox = [100.0, 100.0, 300.0, 300.0]
    # Open mouth landmarks: MAR ~ 0.5
    mock_face.landmarks = [(10.0, 50.0), (90.0, 50.0), (50.0, 30.0), (50.0, 70.0)]

    mock_insight_app = MagicMock()
    mock_insight_app.get.return_value = [mock_face]

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("scripts.face_detection_insightface.init_insightface", return_value=mock_insight_app):
        events = detect_facecam_reactions(
            str(dummy_video),
            facecam_box_str="0.68,0.05,0.28,0.30",
            candidate_timestamps=[10.0]
        )

    assert len(events) == 1
    ev = events[0]
    assert ev["timestamp"] == 10.0
    assert ev["mar"] > 0.2
    assert ev["score"] > 50.0
    assert mock_cap.release.called


def test_auto_detect_facecam_quadrant_nonexistent():
    quadrant, box = auto_detect_facecam_quadrant("/nonexistent/video.mp4")
    assert quadrant is None
    assert box is None


def test_auto_detect_facecam_box_nonexistent():
    box = auto_detect_facecam_box("/nonexistent/video.mp4")
    assert box is None


def test_auto_detect_facecam_quadrant_synthetic_top_left(tmp_path):
    import sys
    import numpy as np
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "stream_tl.mp4"
    dummy_video.write_text("fake video")

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1000,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 1000,
        mock_cv2.CAP_PROP_FRAME_COUNT: 100,
    }.get(prop, 0)

    dummy_frame = np.zeros((1000, 1000, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, dummy_frame)
    mock_cv2.VideoCapture.return_value = mock_cap

    # Face located in top-left: cx = 100/1000 = 0.1, cy = 100/1000 = 0.1 (<0.5, <0.5)
    mock_cascade = MagicMock()
    mock_cascade.detectMultiScale.return_value = [[50, 50, 100, 100]]
    mock_cv2.CascadeClassifier.return_value = mock_cascade
    mock_cv2.data.haarcascades = "/dummy/cascades"

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("scripts.gaming_facecam_detector._has_cuda_onnxruntime", return_value=False), \
         patch("os.path.exists", return_value=True):
        quadrant, box = auto_detect_facecam_quadrant(str(dummy_video))

    assert quadrant == "top-left"
    assert box == FACECAM_QUADRANTS["top-left"]


def test_auto_detect_facecam_quadrant_synthetic_bottom_right(tmp_path):
    import sys
    import numpy as np
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "stream_br.mp4"
    dummy_video.write_text("fake video")

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1000,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 1000,
        mock_cv2.CAP_PROP_FRAME_COUNT: 100,
    }.get(prop, 0)

    dummy_frame = np.zeros((1000, 1000, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, dummy_frame)
    mock_cv2.VideoCapture.return_value = mock_cap

    # Face located in bottom-right: cx = 850/1000 = 0.85, cy = 850/1000 = 0.85 (>=0.5, >=0.5)
    mock_cascade = MagicMock()
    mock_cascade.detectMultiScale.return_value = [[800, 800, 100, 100]]
    mock_cv2.CascadeClassifier.return_value = mock_cascade
    mock_cv2.data.haarcascades = "/dummy/cascades"

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("scripts.gaming_facecam_detector._has_cuda_onnxruntime", return_value=False), \
         patch("os.path.exists", return_value=True):
        quadrant, box = auto_detect_facecam_quadrant(str(dummy_video))

    assert quadrant == "bottom-right"
    assert box == FACECAM_QUADRANTS["bottom-right"]


def test_auto_detect_facecam_quadrant_no_faces_fallback(tmp_path):
    import sys
    import numpy as np
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "stream_none.mp4"
    dummy_video.write_text("fake video")

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1000,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 1000,
        mock_cv2.CAP_PROP_FRAME_COUNT: 100,
    }.get(prop, 0)

    mock_cap.read.return_value = (True, np.zeros((1000, 1000, 3), dtype=np.uint8))
    mock_cv2.VideoCapture.return_value = mock_cap

    # No faces detected by cascade
    mock_cascade = MagicMock()
    mock_cascade.detectMultiScale.return_value = []
    mock_cv2.CascadeClassifier.return_value = mock_cascade
    mock_cv2.data.haarcascades = "/dummy/cascades"

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("scripts.gaming_facecam_detector._has_cuda_onnxruntime", return_value=False), \
         patch("os.path.exists", return_value=True):
        quadrant, box = auto_detect_facecam_quadrant(str(dummy_video))

    assert quadrant is None
    assert box is None


def test_detect_facecam_reactions_disabled_early_exit(tmp_path):
    import sys
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "stream_disabled.mp4"
    dummy_video.write_bytes(b"dummy video")

    mock_cv2 = MagicMock()
    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("scripts.gaming_facecam_detector.auto_detect_facecam_box") as mock_auto:
        for disabled_val in ["none", "None", "off", "OFF", "no", "false", "False"]:
            res = detect_facecam_reactions(
                str(dummy_video),
                facecam_box_str=disabled_val,
                candidate_timestamps=[10.0, 20.0]
            )
            assert res == []

    # Neither cv2.VideoCapture nor auto_detect_facecam_box was invoked
    assert not mock_cv2.VideoCapture.called
    assert not mock_auto.called


def test_detect_facecam_reactions_zero_votes_early_exit(tmp_path):
    import sys
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "stream_zero_votes.mp4"
    dummy_video.write_bytes(b"dummy video")

    mock_cv2 = MagicMock()
    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("scripts.gaming_facecam_detector.auto_detect_facecam_box", return_value=None):
        res = detect_facecam_reactions(
            str(dummy_video),
            facecam_box_str="auto",
            candidate_timestamps=[15.0, 30.0]
        )
        assert res == []

    # Reaction frame capture was never opened
    assert not mock_cv2.VideoCapture.called


def test_auto_detect_facecam_quadrant_min_votes(tmp_path):
    import sys
    import numpy as np
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "stream_min_votes.mp4"
    dummy_video.write_text("fake video")

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1000,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 1000,
        mock_cv2.CAP_PROP_FRAME_COUNT: 100,
    }.get(prop, 0)

    mock_cap.read.return_value = (True, np.zeros((1000, 1000, 3), dtype=np.uint8))
    mock_cv2.VideoCapture.return_value = mock_cap

    # Exactly 1 detection in top-left
    mock_cascade = MagicMock()
    mock_cascade.detectMultiScale.side_effect = [
        [[50, 50, 100, 100]],  # 1st sample frame: face detected
        [], [], [], [],         # subsequent samples: no face
    ]
    mock_cv2.CascadeClassifier.return_value = mock_cascade
    mock_cv2.data.haarcascades = "/dummy/cascades"

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("scripts.gaming_facecam_detector._has_cuda_onnxruntime", return_value=False), \
         patch("os.path.exists", return_value=True):
        # min_votes=1 -> winner is top-left
        q1, b1 = auto_detect_facecam_quadrant(str(dummy_video), min_votes=1)
        assert q1 == "top-left"
        assert b1 == FACECAM_QUADRANTS["top-left"]

        # Reset side_effect for second run
        mock_cascade.detectMultiScale.side_effect = [
            [[50, 50, 100, 100]],
            [], [], [], [],
        ]
        # min_votes=2 -> 1 vote is not enough, returns (None, None)
        q2, b2 = auto_detect_facecam_quadrant(str(dummy_video), min_votes=2)
        assert q2 is None
        assert b2 is None


def test_detect_facecam_reactions_edge_cases(tmp_path):
    dummy_video = tmp_path / "edge_case.mp4"
    dummy_video.write_bytes(b"dummy video")

    # None video path
    assert detect_facecam_reactions(None) == []
    assert detect_facecam_reactions("") == []
    assert detect_facecam_reactions(12345) == []

    # Empty candidate timestamps or malformed candidates
    assert detect_facecam_reactions(str(dummy_video), candidate_timestamps=[]) == []
    assert detect_facecam_reactions(str(dummy_video), candidate_timestamps=None) == []
    assert detect_facecam_reactions(str(dummy_video), candidate_timestamps=[-5.0, "invalid", None, float("nan")]) == []

    # Whitespace variations in disabled facecam_box_str
    for disabled_val in [" none ", " OFF \n", "\tno\t", "False", " FALSE "]:
        assert detect_facecam_reactions(
            str(dummy_video),
            facecam_box_str=disabled_val,
            candidate_timestamps=[10.0, 20.0]
        ) == []

    # Malformed facecam crop string fallback (when box is not disabled)
    # OpenCV won't open dummy video bytes, so it falls back to neutral reactions
    events = detect_facecam_reactions(
        str(dummy_video),
        facecam_box_str="malformed,box,not,floats",
        candidate_timestamps=[5.0]
    )
    assert len(events) == 1
    assert events[0]["score"] == 0.0
    assert events[0]["timestamp"] == 5.0


def test_is_remote_or_fuse_path():
    assert is_remote_or_fuse_path("/content/drive/MyDrive/game.mp4") is True
    assert is_remote_or_fuse_path("/content/drive") is True
    assert is_remote_or_fuse_path("/mnt/drive/test.mp4") is True
    assert is_remote_or_fuse_path(r"\content\drive\video.mp4") is True
    assert is_remote_or_fuse_path(r"/content\drive/sub/video.mp4") is True
    assert is_remote_or_fuse_path("/mnt/drive\\video.mp4") is True
    assert is_remote_or_fuse_path("/tmp/local.mp4") is False
    assert is_remote_or_fuse_path("relative/path/test.mp4") is False
    assert is_remote_or_fuse_path("") is False
    assert is_remote_or_fuse_path(None) is False
    assert is_remote_or_fuse_path(12345) is False


def test_extract_facecam_scratch_disk_space_fallback():
    import collections
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    with patch("shutil.disk_usage", return_value=Usage(100 * 1024 * 1024, 95 * 1024 * 1024, 5 * 1024 * 1024)):
        result = extract_facecam_scratch_video("any_video.mp4", "0.68,0.05,0.28,0.22")
        assert result is None


def test_extract_facecam_scratch_ffmpeg_failure_fallback():
    import collections
    import subprocess
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    real_named_temp = tempfile.NamedTemporaryFile

    def tracking_temp_file(*args, **kwargs):
        f = real_named_temp(*args, **kwargs)
        created_files.append(f.name)
        return f

    with patch("shutil.disk_usage", return_value=Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)), \
         patch("tempfile.NamedTemporaryFile", side_effect=tracking_temp_file), \
         patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "ffmpeg")):
        result = extract_facecam_scratch_video("any_video.mp4", "0.68,0.05,0.28,0.22")
        assert result is None

    assert len(created_files) == 1
    assert not os.path.exists(created_files[0])


def test_detect_facecam_reactions_fuse_scratch_lifecycle(tmp_path):
    import sys
    import numpy as np
    from unittest.mock import patch, MagicMock, call

    fuse_video = "/content/drive/MyDrive/gaming.mp4"
    win1 = tmp_path / "facecam_win_1.mp4"
    win2 = tmp_path / "facecam_win_2.mp4"
    win1.write_bytes(b"window 1 data")
    win2.write_bytes(b"window 2 data")
    real_exists = os.path.exists

    mock_cv2 = MagicMock()
    caps = []

    def _make_cap(path):
        cap = MagicMock()
        cap.path = path
        cap.isOpened.return_value = True
        cap.get.side_effect = lambda prop: {
            mock_cv2.CAP_PROP_FRAME_WIDTH: 640,
            mock_cv2.CAP_PROP_FRAME_HEIGHT: 360,
            mock_cv2.CAP_PROP_FPS: 30.0,
            mock_cv2.CAP_PROP_FRAME_COUNT: 100,
        }.get(prop, 0)
        cap.read.return_value = (True, np.zeros((360, 640, 3), dtype=np.uint8))
        caps.append(cap)
        return cap

    mock_cv2.VideoCapture.side_effect = _make_cap

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("os.path.exists", side_effect=lambda p: True if p in (fuse_video, str(win1), str(win2)) else real_exists(p)), \
         patch("scripts.gaming_facecam_detector._extract_facecam_window_clip", side_effect=[str(win1), str(win2)]) as mock_win_extract, \
         patch("scripts.gaming_facecam_detector.extract_facecam_scratch_video") as mock_full_extract:

        reactions = detect_facecam_reactions(
            fuse_video,
            facecam_box_str="0.68,0.05,0.28,0.22",
            candidate_timestamps=[5.0, 10.0],
        )

    mock_full_extract.assert_not_called()
    assert mock_win_extract.call_count == 2
    assert mock_win_extract.call_args_list[0].kwargs["start_sec"] == 4.5
    assert mock_win_extract.call_args_list[0].kwargs["duration_sec"] == 1.5
    assert mock_win_extract.call_args_list[1].kwargs["start_sec"] == 9.5
    assert mock_win_extract.call_args_list[1].kwargs["duration_sec"] == 1.5

    assert mock_cv2.VideoCapture.call_args_list == [call(str(win1)), call(str(win2))]
    # Local offset ts - win_start = 0.5s -> center_frame = 15, offsets [-2, -1, 0, 1, 2] -> [13, 14, 15, 16, 17]
    for cap in caps:
        pos_calls = [c.args[1] for c in cap.set.call_args_list if c.args[0] == mock_cv2.CAP_PROP_POS_FRAMES]
        assert pos_calls == [13, 14, 15, 16, 17]
        assert cap.release.called

    assert not win1.exists()
    assert not win2.exists()
    assert len(reactions) == 2
    assert [r["timestamp"] for r in reactions] == [5.0, 10.0]


def test_detect_facecam_reactions_fuse_cleanup_on_error(tmp_path):
    import sys
    from unittest.mock import patch, MagicMock

    fuse_video = "/content/drive/MyDrive/gaming.mp4"
    dummy_win = tmp_path / "facecam_win_err.mp4"
    dummy_win.write_bytes(b"window data")
    real_exists = os.path.exists

    mock_cv2 = MagicMock()
    mock_cv2.VideoCapture.side_effect = RuntimeError("OpenCV decoder error")

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("os.path.exists", side_effect=lambda p: True if p in (fuse_video, str(dummy_win)) else real_exists(p)), \
         patch("scripts.gaming_facecam_detector._extract_facecam_window_clip", return_value=str(dummy_win)) as mock_win_extract, \
         patch("scripts.gaming_facecam_detector.extract_facecam_scratch_video") as mock_full_extract:

        res = detect_facecam_reactions(
            fuse_video,
            facecam_box_str="0.68,0.05,0.28,0.22",
            candidate_timestamps=[5.0],
        )
        assert len(res) == 1
        assert res[0]["score"] == 0.0

    mock_full_extract.assert_not_called()
    mock_win_extract.assert_called_once()
    mock_cv2.VideoCapture.assert_called_once_with(str(dummy_win))
    assert not dummy_win.exists()


def test_detect_facecam_reactions_local_path_bypasses_scratch(tmp_path):
    import sys
    from unittest.mock import patch, MagicMock

    local_video = tmp_path / "local_stream.mp4"
    local_video.write_bytes(b"fake data")

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = False
    mock_cv2.VideoCapture.return_value = mock_cap

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("scripts.gaming_facecam_detector._extract_facecam_window_clip") as mock_win_extract, \
         patch("scripts.gaming_facecam_detector.extract_facecam_scratch_video") as mock_extract:

        detect_facecam_reactions(
            str(local_video),
            facecam_box_str="0.68,0.05,0.28,0.22",
            candidate_timestamps=[5.0]
        )

        assert not mock_win_extract.called
        assert not mock_extract.called
        mock_cv2.VideoCapture.assert_called_once_with(str(local_video))


def test_extract_facecam_scratch_zero_byte_output_cleanup():
    import collections
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    real_named_temp = tempfile.NamedTemporaryFile

    def tracking_temp_file(*args, **kwargs):
        f = real_named_temp(*args, **kwargs)
        created_files.append(f.name)
        return f

    with patch("shutil.disk_usage", return_value=Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)), \
         patch("tempfile.NamedTemporaryFile", side_effect=tracking_temp_file), \
         patch("subprocess.run") as mock_run:
        result = extract_facecam_scratch_video("any_video.mp4", "0.68,0.05,0.28,0.22")
        assert result is None
        mock_run.assert_called_once()

    assert len(created_files) == 1
    assert not os.path.exists(created_files[0])


def test_extract_facecam_scratch_timeout_expired_cleanup():
    import collections
    import subprocess
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    real_named_temp = tempfile.NamedTemporaryFile

    def tracking_temp_file(*args, **kwargs):
        f = real_named_temp(*args, **kwargs)
        created_files.append(f.name)
        return f

    with patch("shutil.disk_usage", return_value=Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)), \
         patch("tempfile.NamedTemporaryFile", side_effect=tracking_temp_file), \
         patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd=["ffmpeg"], timeout=60)):
        result = extract_facecam_scratch_video("any_video.mp4", "0.68,0.05,0.28,0.22")
        assert result is None

    assert len(created_files) == 1
    assert not os.path.exists(created_files[0])


def test_extract_facecam_scratch_timestamp_handling():
    import collections
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    real_named_temp = tempfile.NamedTemporaryFile

    def fake_temp_file(*args, **kwargs):
        f = real_named_temp(*args, **kwargs)
        with open(f.name, "wb") as w:
            w.write(b"0123456789")
        return f

    # max_timestamp is None -> "-to" not in cmd
    with patch("shutil.disk_usage", return_value=Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)), \
         patch("tempfile.NamedTemporaryFile", side_effect=fake_temp_file), \
         patch("subprocess.run") as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22", max_timestamp=None)
        assert res is not None
        if os.path.exists(res):
            os.remove(res)
        called_cmd = mock_run.call_args[0][0]
        assert "-to" not in called_cmd

    # max_timestamp is negative -> "-to" not in cmd
    with patch("shutil.disk_usage", return_value=Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)), \
         patch("tempfile.NamedTemporaryFile", side_effect=fake_temp_file), \
         patch("subprocess.run") as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22", max_timestamp=-5.0)
        assert res is not None
        if os.path.exists(res):
            os.remove(res)
        called_cmd = mock_run.call_args[0][0]
        assert "-to" not in called_cmd

    # max_timestamp is 15.2 -> "-to", "17.2" in cmd
    with patch("shutil.disk_usage", return_value=Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)), \
         patch("tempfile.NamedTemporaryFile", side_effect=fake_temp_file), \
         patch("subprocess.run") as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22", max_timestamp=15.2)
        assert res is not None
        if os.path.exists(res):
            os.remove(res)
        called_cmd = mock_run.call_args[0][0]
        assert "-to" in called_cmd
        to_idx = called_cmd.index("-to")
        assert called_cmd[to_idx + 1] == "17.2"


def test_detect_facecam_reactions_with_auto_detected_box_on_fuse_path(tmp_path):
    import sys
    import numpy as np
    from unittest.mock import patch, MagicMock

    fuse_video = "/content/drive/MyDrive/stream_clip.mp4"
    dummy_win = tmp_path / "win_tl.mp4"
    dummy_win.write_bytes(b"data")
    real_exists = os.path.exists

    mock_box = FACECAM_QUADRANTS["top-left"]

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FRAME_WIDTH: 320,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 180,
        mock_cv2.CAP_PROP_FPS: 30.0,
        mock_cv2.CAP_PROP_FRAME_COUNT: 60,
    }.get(prop, 0)
    mock_cap.read.return_value = (True, np.zeros((180, 320, 3), dtype=np.uint8))
    mock_cv2.VideoCapture.return_value = mock_cap

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("os.path.exists", side_effect=lambda p: True if p in (fuse_video, str(dummy_win)) else real_exists(p)), \
         patch("scripts.gaming_facecam_detector._extract_facecam_window_clip", return_value=str(dummy_win)) as mock_win_extract, \
         patch("scripts.gaming_facecam_detector.extract_facecam_scratch_video") as mock_full_extract:

        reactions = detect_facecam_reactions(
            fuse_video,
            facecam_box_str=mock_box,
            candidate_timestamps=[3.0],
        )

    mock_full_extract.assert_not_called()
    mock_win_extract.assert_called_once()
    assert mock_win_extract.call_args.args == (fuse_video, mock_box)
    assert mock_win_extract.call_args.kwargs["start_sec"] == 2.5
    assert mock_win_extract.call_args.kwargs["duration_sec"] == 1.5
    mock_cv2.VideoCapture.assert_called_once_with(str(dummy_win))
    assert not dummy_win.exists()
    assert len(reactions) == 1


def test_detect_facecam_reactions_lazy_insightface_not_called_when_haar_detects(tmp_path):
    import sys
    import numpy as np
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "stream_haar.mp4"
    dummy_video.write_bytes(b"dummy")

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FPS: 30.0,
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1280,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 720,
        mock_cv2.CAP_PROP_FRAME_COUNT: 600,
    }.get(prop, 0)

    dummy_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, dummy_frame)
    mock_cv2.VideoCapture.return_value = mock_cap

    mock_cascade = MagicMock()
    mock_cascade.detectMultiScale.return_value = [[50, 50, 100, 100]]
    mock_cv2.CascadeClassifier.return_value = mock_cascade
    mock_cv2.data.haarcascades = "/dummy/cascades"

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("os.path.exists", return_value=True), \
         patch("scripts.face_detection_insightface.init_insightface") as mock_init_insight:
        events = detect_facecam_reactions(
            str(dummy_video),
            facecam_box_str="0.68,0.05,0.28,0.30",
            candidate_timestamps=[10.0]
        )

    assert len(events) == 1
    assert mock_init_insight.call_count == 0
    assert events[0]["timestamp"] == 10.0


def test_detect_facecam_reactions_mediapipe_landmarks_and_mar(tmp_path):
    import sys
    import numpy as np
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "stream_mp.mp4"
    dummy_video.write_bytes(b"dummy")

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FPS: 30.0,
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1280,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 720,
        mock_cv2.CAP_PROP_FRAME_COUNT: 600,
    }.get(prop, 0)

    dummy_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, dummy_frame)
    mock_cv2.VideoCapture.return_value = mock_cap

    # Set up mock mediapipe FaceMesh
    mock_mp = MagicMock()
    mock_face_mesh_inst = MagicMock()
    mock_mp.solutions.face_mesh.FaceMesh.return_value = mock_face_mesh_inst

    # 468 landmarks: 61 (left corner), 291 (right corner), 13 (top lip), 14 (bottom lip)
    mock_lms = [MagicMock(x=0.5, y=0.5) for _ in range(468)]
    mock_lms[61] = MagicMock(x=0.3, y=0.5)
    mock_lms[291] = MagicMock(x=0.7, y=0.5)
    mock_lms[13] = MagicMock(x=0.5, y=0.3)
    mock_lms[14] = MagicMock(x=0.5, y=0.5)

    mock_result = MagicMock()
    mock_result.multi_face_landmarks = [MagicMock(landmark=mock_lms)]
    mock_face_mesh_inst.process.return_value = mock_result

    with patch.dict(sys.modules, {"cv2": mock_cv2, "mediapipe": mock_mp}), \
         patch("scripts.face_detection_insightface.init_insightface") as mock_init_insight:
        events = detect_facecam_reactions(
            str(dummy_video),
            facecam_box_str="0.68,0.05,0.28,0.30",
            candidate_timestamps=[10.0]
        )

    assert len(events) == 1
    ev = events[0]
    assert mock_init_insight.call_count == 0
    assert ev["mar"] > 0.2
    assert ev["score"] > 0
    assert mock_face_mesh_inst.close.called


def test_detect_facecam_reactions_temporal_roi_caching_motion_velocity(tmp_path):
    import sys
    import numpy as np
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "stream_roi.mp4"
    dummy_video.write_bytes(b"dummy")

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FPS: 30.0,
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1280,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 720,
        mock_cv2.CAP_PROP_FRAME_COUNT: 600,
    }.get(prop, 0)

    dummy_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, dummy_frame)
    mock_cv2.VideoCapture.return_value = mock_cap

    mock_cv2.cvtColor.side_effect = lambda img, code: img if len(img.shape) == 2 else img[:, :, 0]

    detected_calls = []

    def fake_detect(gray, *args, **kwargs):
        h, w = gray.shape[:2]
        detected_calls.append((w, h))
        idx = len(detected_calls) - 1
        target_cx = 100.0 + idx * 10.0
        target_cy = 100.0 + idx * 10.0
        if w == 358 and h == 216:
            fx = int(target_cx - 30)
            fy = int(target_cy - 30)
            return [[fx, fy, 60, 60]]
        else:
            prev_cx = target_cx - 10.0
            prev_cy = target_cy - 10.0
            pad = 60.0 * 0.30
            roi_x1 = max(0, int(round((prev_cx - 30.0) - pad)))
            roi_y1 = max(0, int(round((prev_cy - 30.0) - pad)))
            rx = int(round((target_cx - 30.0) - roi_x1))
            ry = int(round((target_cy - 30.0) - roi_y1))
            return [[rx, ry, 60, 60]]

    mock_cascade = MagicMock()
    mock_cascade.detectMultiScale.side_effect = fake_detect
    mock_cv2.CascadeClassifier.return_value = mock_cascade
    mock_cv2.data.haarcascades = "/dummy/cascades"

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("os.path.exists", return_value=True), \
         patch("scripts.face_detection_insightface.init_insightface") as mock_init_insight:
        events = detect_facecam_reactions(
            str(dummy_video),
            facecam_box_str="0.68,0.05,0.28,0.30",
            candidate_timestamps=[10.0]
        )

    assert len(events) == 1
    ev = events[0]
    assert mock_init_insight.call_count == 0
    # First frame tested full crop, subsequent 4 frames tested ROI window
    assert len(detected_calls) == 5
    assert detected_calls[0] == (358, 216)
    assert all(w < 358 and h < 216 for w, h in detected_calls[1:])
    # Displacement should be ~14.14 px per step, motion_velocity > 0
    assert ev["motion_velocity"] == pytest.approx(14.14, rel=0.1)
    assert ev["motion_velocity"] > 0



def test_detect_face_in_region_detector_priority_hierarchy():
    import sys
    import numpy as np
    from unittest.mock import MagicMock, patch
    from scripts.gaming_facecam_detector import _detect_face_in_region

    dummy_img = np.zeros((100, 100, 3), dtype=np.uint8)
    mock_cv2 = MagicMock()

    # 1. Edge cases: invalid image inputs
    assert _detect_face_in_region(None, None, None, {}) is None
    assert _detect_face_in_region("not an image", None, None, {}) is None
    assert _detect_face_in_region(np.zeros((0, 0, 3), dtype=np.uint8), None, None, {}) is None

    # 2. Priority 1 (MediaPipe Face Mesh) succeeds: Haar and InsightFace are NEVER queried
    mock_mesh = MagicMock()
    mock_lms = [MagicMock(x=0.5, y=0.5) for _ in range(468)]
    mock_lms[61] = MagicMock(x=0.4, y=0.5)
    mock_lms[291] = MagicMock(x=0.6, y=0.5)
    mock_lms[13] = MagicMock(x=0.5, y=0.4)
    mock_lms[14] = MagicMock(x=0.5, y=0.6)
    mock_mesh.process.return_value = MagicMock(multi_face_landmarks=[MagicMock(landmark=mock_lms)])

    mock_cascade = MagicMock()
    insight_state = {"app": MagicMock(), "attempted": True}

    with patch.dict(sys.modules, {"cv2": mock_cv2}):
        res = _detect_face_in_region(dummy_img, mock_mesh, mock_cascade, insight_state)
    assert res is not None
    assert "bbox" in res and "center" in res and "mar" in res
    assert mock_mesh.process.called
    assert not mock_cascade.detectMultiScale.called
    assert not insight_state["app"].get.called

    # 3. Priority 2 (Haar cascade) succeeds when MediaPipe is None / fails: InsightFace is NEVER queried
    mock_cascade.reset_mock()
    insight_state["app"].reset_mock()
    mock_cascade.detectMultiScale.return_value = [[10, 10, 40, 40]]

    with patch.dict(sys.modules, {"cv2": mock_cv2}):
        # MediaPipe returns None
        res_haar = _detect_face_in_region(dummy_img, None, mock_cascade, insight_state)
    assert res_haar is not None
    assert res_haar["bbox"] == (10.0, 10.0, 50.0, 50.0)
    assert res_haar["center"] == (30.0, 30.0)
    assert mock_cascade.detectMultiScale.called
    assert not insight_state["app"].get.called

    # 4. Priority 3 (InsightFace) is invoked only when MediaPipe and Haar both fail
    mock_cascade.detectMultiScale.return_value = []
    mock_face = MagicMock()
    mock_face.bbox = [20.0, 20.0, 60.0, 60.0]
    mock_face.landmarks = [(10.0, 50.0), (90.0, 50.0), (50.0, 30.0), (50.0, 70.0)]
    insight_state["app"].get.return_value = [mock_face]

    with patch.dict(sys.modules, {"cv2": mock_cv2}):
        res_insight = _detect_face_in_region(dummy_img, None, mock_cascade, insight_state)
    assert res_insight is not None
    assert res_insight["bbox"] == (20.0, 20.0, 60.0, 60.0)
    assert res_insight["center"] == (40.0, 40.0)
    assert res_insight["mar"] is not None
    assert insight_state["app"].get.called


def test_detect_facecam_reactions_roi_fallback_to_full_crop(tmp_path):
    import sys
    import numpy as np
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "stream_fallback_roi.mp4"
    dummy_video.write_bytes(b"dummy")

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FPS: 30.0,
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1280,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 720,
        mock_cv2.CAP_PROP_FRAME_COUNT: 600,
    }.get(prop, 0)

    dummy_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, dummy_frame)
    mock_cv2.VideoCapture.return_value = mock_cap
    mock_cv2.cvtColor.side_effect = lambda img, code: img if len(img.shape) == 2 else img[:, :, 0]

    # Track frames queried to test ROI miss followed by full crop hit
    query_sizes = []
    def fake_detect(gray, *args, **kwargs):
        h, w = gray.shape[:2]
        query_sizes.append((w, h))
        # If it is a sub-ROI (w < 300), simulate face moved out of window -> return []
        if w < 300:
            return []
        # Full crop: face detected at (180, 130, 40, 40)
        return [[180, 130, 40, 40]]

    mock_cascade = MagicMock()
    mock_cascade.detectMultiScale.side_effect = fake_detect
    mock_cv2.CascadeClassifier.return_value = mock_cascade
    mock_cv2.data.haarcascades = "/dummy/cascades"

    mock_insight_app = MagicMock()
    # InsightFace also finds nothing in ROI window, forcing full crop search
    mock_insight_app.get.return_value = []

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("os.path.exists", return_value=True), \
         patch("scripts.face_detection_insightface.init_insightface", return_value=mock_insight_app):
        events = detect_facecam_reactions(
            str(dummy_video),
            facecam_box_str="0.68,0.05,0.28,0.30",
            candidate_timestamps=[10.0]
        )

    assert len(events) == 1
    ev = events[0]
    assert ev["timestamp"] == 10.0
    # Initial full crop search + subsequent sub-ROI search + fallback full crop searches occurred
    assert any(w < 300 for w, h in query_sizes)
    assert any(w >= 300 for w, h in query_sizes)
    assert len(query_sizes) == 9  # 1 initial + 4 * (1 ROI miss + 1 full crop hit)


def test_detect_facecam_reactions_continuity_fallback_when_missed(tmp_path):
    import sys
    import numpy as np
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "stream_continuity.mp4"
    dummy_video.write_bytes(b"dummy")

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FPS: 30.0,
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1280,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 720,
        mock_cv2.CAP_PROP_FRAME_COUNT: 600,
    }.get(prop, 0)

    dummy_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    mock_cap.read.return_value = (True, dummy_frame)
    mock_cv2.VideoCapture.return_value = mock_cap
    mock_cv2.cvtColor.side_effect = lambda img, code: img if len(img.shape) == 2 else img[:, :, 0]

    # Frame 0 detects face, subsequent frames return empty (misses detection due to motion blur)
    call_count = {"count": 0}
    def fake_detect(gray, *args, **kwargs):
        call_count["count"] += 1
        if call_count["count"] == 1:
            return [[100, 100, 50, 50]]
        return []

    mock_cascade = MagicMock()
    mock_cascade.detectMultiScale.side_effect = fake_detect
    mock_cv2.CascadeClassifier.return_value = mock_cascade
    mock_cv2.data.haarcascades = "/dummy/cascades"

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("os.path.exists", return_value=True), \
         patch("scripts.face_detection_insightface.init_insightface") as mock_init_insight:
        events = detect_facecam_reactions(
            str(dummy_video),
            facecam_box_str="0.68,0.05,0.28,0.30",
            candidate_timestamps=[10.0]
        )

    assert len(events) == 1
    ev = events[0]
    # Continuity fallback preserves face_centers from frame 0 across all 5 sample offsets
    assert ev["timestamp"] == 10.0
    # Motion velocity will be 0.0 since last_center was held constant across frames
    assert ev["motion_velocity"] == 0.0


def test_detect_facecam_reactions_mediapipe_cleanup_on_error(tmp_path):
    import sys
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "stream_error.mp4"
    dummy_video.write_bytes(b"dummy")

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FPS: 30.0,
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1280,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 720,
        mock_cv2.CAP_PROP_FRAME_COUNT: 600,
    }.get(prop, 0)
    # Simulate decoder error midway through reading
    mock_cap.read.side_effect = RuntimeError("Simulated read crash")
    mock_cv2.VideoCapture.return_value = mock_cap

    mock_mp = MagicMock()
    mock_face_mesh_inst = MagicMock()
    mock_mp.solutions.face_mesh.FaceMesh.return_value = mock_face_mesh_inst

    with patch.dict(sys.modules, {"cv2": mock_cv2, "mediapipe": mock_mp}):
        events = detect_facecam_reactions(
            str(dummy_video),
            facecam_box_str="0.68,0.05,0.28,0.30",
            candidate_timestamps=[10.0]
        )

    # In finally: face_mesh.close() and cap.release() must be called despite the exception
    assert mock_face_mesh_inst.close.called
    assert mock_cap.release.called
    assert len(events) == 1
    assert events[0]["score"] == 0.0


def _make_fake_temp_factory(created_files, write_bytes=b"0123456789"):
    real_named_temp = tempfile.NamedTemporaryFile

    def factory(*args, **kwargs):
        f = real_named_temp(*args, **kwargs)
        created_files.append(f.name)
        if write_bytes:
            with open(f.name, "wb") as w:
                w.write(write_bytes)
        return f

    return factory


def test_extract_facecam_scratch_nvdec_nvenc_cmd():
    import collections
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)

    with patch("shutil.disk_usage", return_value=usage), \
         patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files)), \
         patch("scripts.gaming_split.get_best_hwaccel", return_value=["-hwaccel", "cuda"]), \
         patch("scripts.gaming_split.get_best_encoder", return_value=("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("subprocess.run") as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22", max_timestamp=600.0)

    try:
        assert res is not None
        assert mock_run.call_count == 1
        cmd = mock_run.call_args[0][0]
        assert cmd.index("-hwaccel") < cmd.index("-i")
        assert cmd[cmd.index("-hwaccel") + 1] == "cuda"
        assert "-hwaccel_output_format" not in cmd
        assert cmd[cmd.index("-c:v") + 1] == "h264_nvenc"
        assert cmd[cmd.index("-preset") + 1] == "p1"
        assert cmd[cmd.index("-b:v") + 1] == "1M"
        assert "-an" in cmd and "-sn" in cmd and "-dn" in cmd
        assert cmd[cmd.index("-to") + 1] == "602.0"
        assert mock_run.call_args.kwargs["timeout"] == 150
    finally:
        for p in created_files:
            if os.path.exists(p):
                os.remove(p)


def test_extract_facecam_scratch_nvenc_only_cmd():
    import collections
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)

    with patch("shutil.disk_usage", return_value=usage), \
         patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files)), \
         patch("scripts.gaming_split.get_best_hwaccel", return_value=[]), \
         patch("scripts.gaming_split.get_best_encoder", return_value=("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("subprocess.run") as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22")

    try:
        assert res is not None
        assert mock_run.call_count == 1
        cmd = mock_run.call_args[0][0]
        assert "-hwaccel" not in cmd
        assert cmd[cmd.index("-c:v") + 1] == "h264_nvenc"
        assert cmd[cmd.index("-preset") + 1] == "p1"
        assert cmd[cmd.index("-b:v") + 1] == "1M"
    finally:
        for p in created_files:
            if os.path.exists(p):
                os.remove(p)


def test_extract_facecam_scratch_cpu_only_cmd():
    import collections
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)

    with patch("shutil.disk_usage", return_value=usage), \
         patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files)), \
         patch("scripts.gaming_split.get_best_hwaccel", return_value=[]), \
         patch("scripts.gaming_split.get_best_encoder", return_value=("libx264", "ultrafast", ["-crf", "18"])), \
         patch("subprocess.run") as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22")

    try:
        assert res is not None
        assert mock_run.call_count == 1
        cmd = mock_run.call_args[0][0]
        assert "-hwaccel" not in cmd
        assert cmd[cmd.index("-c:v") + 1] == "libx264"
        assert cmd[cmd.index("-preset") + 1] == "ultrafast"
        assert cmd[cmd.index("-crf") + 1] == "28"
    finally:
        for p in created_files:
            if os.path.exists(p):
                os.remove(p)


def test_extract_facecam_scratch_fallback_nvdec_to_cpu_keeps_nvenc():
    import collections
    import subprocess
    from unittest.mock import patch
    import scripts.gaming_split as gs

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)
    nvenc_tuple = ("h264_nvenc", "p1", ["-b:v", "5M"])
    orig_encoder = gs._CACHED_ENCODER
    orig_hwaccel = gs._CACHED_HWACCEL
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if len(calls) == 1:
            raise subprocess.CalledProcessError(1, cmd)
        with open(cmd[-1], "wb") as w:
            w.write(b"ok")

    try:
        gs._CACHED_ENCODER = nvenc_tuple
        gs._CACHED_HWACCEL = ("-hwaccel", "cuda")
        with patch("shutil.disk_usage", return_value=usage), \
             patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files, write_bytes=b"")), \
             patch("subprocess.run", side_effect=fake_run):
            res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22")

        assert res is not None
        assert len(calls) == 2
        assert "-hwaccel" in calls[0] and calls[0][calls[0].index("-c:v") + 1] == "h264_nvenc"
        assert "-hwaccel" not in calls[1] and calls[1][calls[1].index("-c:v") + 1] == "h264_nvenc"
        assert gs._CACHED_ENCODER == nvenc_tuple
        assert gs._CACHED_HWACCEL == ("-hwaccel", "cuda")
    finally:
        gs._CACHED_ENCODER = orig_encoder
        gs._CACHED_HWACCEL = orig_hwaccel
        for p in created_files:
            if os.path.exists(p):
                os.remove(p)


def test_extract_facecam_scratch_fallback_chain_to_libx264():
    import collections
    import subprocess
    from unittest.mock import patch
    import scripts.gaming_split as gs

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)
    nvenc_tuple = ("h264_nvenc", "p1", ["-b:v", "5M"])
    orig_encoder = gs._CACHED_ENCODER
    orig_hwaccel = gs._CACHED_HWACCEL
    calls = []
    existed_after_fail = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        out_path = cmd[-1]
        if len(calls) in (1, 2):
            with open(out_path, "wb") as w:
                w.write(b"partial")
            raise subprocess.CalledProcessError(1, cmd)
        with open(out_path, "wb") as w:
            w.write(b"final")

    class CheckingRun:
        def __call__(self, cmd, **kwargs):
            if calls:
                existed_after_fail.append(os.path.exists(cmd[-1]))
            return fake_run(cmd, **kwargs)

    try:
        gs._CACHED_ENCODER = nvenc_tuple
        gs._CACHED_HWACCEL = ("-hwaccel", "cuda")
        with patch("shutil.disk_usage", return_value=usage), \
             patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files, write_bytes=b"")), \
             patch("subprocess.run", side_effect=CheckingRun()):
            res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22")

        assert res is not None
        assert len(calls) == 3
        assert existed_after_fail == [False, False]
        assert "-hwaccel" in calls[0] and calls[0][calls[0].index("-c:v") + 1] == "h264_nvenc"
        assert "-hwaccel" not in calls[1] and calls[1][calls[1].index("-c:v") + 1] == "h264_nvenc"
        assert "-hwaccel" not in calls[2]
        assert calls[2][calls[2].index("-c:v") + 1] == "libx264"
        assert calls[2][calls[2].index("-preset") + 1] == "ultrafast"
        assert calls[2][calls[2].index("-crf") + 1] == "28"
        assert gs._CACHED_ENCODER == nvenc_tuple
        assert gs._CACHED_HWACCEL == ("-hwaccel", "cuda")
    finally:
        gs._CACHED_ENCODER = orig_encoder
        gs._CACHED_HWACCEL = orig_hwaccel
        for p in created_files:
            if os.path.exists(p):
                os.remove(p)


def test_extract_facecam_scratch_all_attempts_fail_cleanup():
    import collections
    import subprocess
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)

    def fake_run(cmd, **kwargs):
        with open(cmd[-1], "wb") as w:
            w.write(b"partial")
        raise subprocess.CalledProcessError(1, cmd)

    with patch("shutil.disk_usage", return_value=usage), \
         patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files, write_bytes=b"")), \
         patch("scripts.gaming_split.get_best_hwaccel", return_value=["-hwaccel", "cuda"]), \
         patch("scripts.gaming_split.get_best_encoder", return_value=("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("subprocess.run", side_effect=fake_run) as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22")

    assert res is None
    assert mock_run.call_count == 3
    assert len(created_files) == 1
    assert not os.path.exists(created_files[0])


def test_extract_facecam_scratch_timeout_fails_fast_no_retry():
    import collections
    import subprocess
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)

    with patch("shutil.disk_usage", return_value=usage), \
         patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files)), \
         patch("scripts.gaming_split.get_best_hwaccel", return_value=["-hwaccel", "cuda"]), \
         patch("scripts.gaming_split.get_best_encoder", return_value=("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd=["ffmpeg"], timeout=300)) as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22")

    assert res is None
    assert mock_run.call_count == 1
    assert len(created_files) == 1
    assert not os.path.exists(created_files[0])


@pytest.mark.parametrize(
    "max_ts,expected_timeout",
    [
        (None, 300),
        (-5.0, 300),
        (15.0, 120),
        (600.0, 150),
        (1800.0, 330),
        (5000.0, 600),
    ],
)
def test_extract_facecam_scratch_dynamic_timeout(max_ts, expected_timeout):
    import collections
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)

    with patch("shutil.disk_usage", return_value=usage), \
         patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files)), \
         patch("subprocess.run") as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22", max_timestamp=max_ts)

    try:
        assert res is not None
        assert mock_run.call_args.kwargs["timeout"] == expected_timeout
    finally:
        for p in created_files:
            if os.path.exists(p):
                os.remove(p)


def test_extract_facecam_scratch_nvdec_helper_error_degrades_to_cpu():
    import collections
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)

    with patch("shutil.disk_usage", return_value=usage), \
         patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files)), \
         patch("scripts.gaming_split.get_best_hwaccel", side_effect=RuntimeError("probe boom")), \
         patch("scripts.gaming_split.get_best_encoder", return_value=("libx264", "ultrafast", ["-crf", "18"])), \
         patch("subprocess.run") as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22")

    try:
        assert res is not None
        assert mock_run.call_count == 1
        cmd = mock_run.call_args[0][0]
        assert "-hwaccel" not in cmd
        assert cmd[cmd.index("-c:v") + 1] == "libx264"
    finally:
        for p in created_files:
            if os.path.exists(p):
                os.remove(p)


def test_extract_facecam_scratch_disk_usage_exception_returns_none():
    from unittest.mock import patch

    with patch("shutil.disk_usage", side_effect=OSError("disk error")), \
         patch("subprocess.run") as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22")

    assert res is None
    assert not mock_run.called


def test_extract_facecam_scratch_encoder_helper_error_uses_nvdec_then_cpu_libx264():
    import collections
    import subprocess
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if len(calls) == 1:
            with open(cmd[-1], "wb") as w:
                w.write(b"partial")
            raise subprocess.CalledProcessError(1, cmd)
        with open(cmd[-1], "wb") as w:
            w.write(b"ok")

    with patch("shutil.disk_usage", return_value=usage), \
         patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files, write_bytes=b"")), \
         patch("scripts.gaming_split.get_best_hwaccel", return_value=["-hwaccel", "cuda"]), \
         patch("scripts.gaming_split.get_best_encoder", side_effect=RuntimeError("encoder boom")), \
         patch("subprocess.run", side_effect=fake_run):
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22")

    try:
        assert res is not None
        assert len(calls) == 2
        assert calls[0].index("-hwaccel") < calls[0].index("-i")
        assert "-hwaccel_output_format" not in calls[0]
        assert calls[0][calls[0].index("-c:v") + 1] == "libx264"
        assert calls[0][calls[0].index("-crf") + 1] == "28"
        assert "-hwaccel" not in calls[1]
        assert calls[1][calls[1].index("-c:v") + 1] == "libx264"
        assert calls[1][calls[1].index("-crf") + 1] == "28"
    finally:
        for p in created_files:
            if os.path.exists(p):
                os.remove(p)


@pytest.mark.parametrize("exc", [FileNotFoundError("ffmpeg missing"), OSError("io error")])
def test_extract_facecam_scratch_os_errors_fail_fast_no_retry(exc):
    import collections
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)

    with patch("shutil.disk_usage", return_value=usage), \
         patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files)), \
         patch("scripts.gaming_split.get_best_hwaccel", return_value=["-hwaccel", "cuda"]), \
         patch("scripts.gaming_split.get_best_encoder", return_value=("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("subprocess.run", side_effect=exc) as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22")

    assert res is None
    assert mock_run.call_count == 1
    assert len(created_files) == 1
    assert not os.path.exists(created_files[0])


def test_extract_facecam_scratch_amf_encoder_capped_at_1m():
    import collections
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)

    with patch("shutil.disk_usage", return_value=usage), \
         patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files)), \
         patch("scripts.gaming_split.get_best_hwaccel", return_value=[]), \
         patch("scripts.gaming_split.get_best_encoder", return_value=("h264_amf", "speed", ["-b:v", "5M"])), \
         patch("subprocess.run") as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22")

    try:
        assert res is not None
        assert mock_run.call_count == 1
        cmd = mock_run.call_args[0][0]
        assert "-hwaccel" not in cmd
        assert cmd[cmd.index("-c:v") + 1] == "h264_amf"
        assert cmd[cmd.index("-preset") + 1] == "speed"
        assert cmd[cmd.index("-b:v") + 1] == "1M"
    finally:
        for p in created_files:
            if os.path.exists(p):
                os.remove(p)


def test_extract_facecam_scratch_zero_byte_with_hw_no_retry_cleanup():
    import collections
    from unittest.mock import patch

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    created_files = []
    usage = Usage(1000 * 1024 * 1024, 100 * 1024 * 1024, 900 * 1024 * 1024)

    with patch("shutil.disk_usage", return_value=usage), \
         patch("tempfile.NamedTemporaryFile", side_effect=_make_fake_temp_factory(created_files, write_bytes=b"")), \
         patch("scripts.gaming_split.get_best_hwaccel", return_value=["-hwaccel", "cuda"]), \
         patch("scripts.gaming_split.get_best_encoder", return_value=("h264_nvenc", "p1", ["-b:v", "5M"])), \
         patch("subprocess.run") as mock_run:
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22")

    assert res is None
    assert mock_run.call_count == 1
    assert len(created_files) == 1
    assert not os.path.exists(created_files[0])


@pytest.mark.parametrize(
    "max_ts,expected",
    [
        (0.0, 120),
        (3600.0, 600),
        (float("nan"), 300),
    ],
)
def test_compute_scratch_timeout_extra_bounds(max_ts, expected):
    from scripts.gaming_facecam_detector import _compute_scratch_timeout

    assert _compute_scratch_timeout(max_ts) == expected


def test_has_cuda_onnxruntime_true_and_cached(monkeypatch, tmp_path):
    import ctypes
    import sys
    from unittest.mock import MagicMock
    import scripts.gaming_facecam_detector as gfd

    monkeypatch.setattr(gfd, "_CACHED_CUDA_ORT", None)
    monkeypatch.setattr(sys, "platform", "linux")

    ort_dir = tmp_path / "onnxruntime"
    capi_dir = ort_dir / "capi"
    capi_dir.mkdir(parents=True)
    lib_path = capi_dir / "libonnxruntime_providers_cuda.so"
    lib_path.write_bytes(b"")

    mock_ort = MagicMock()
    mock_ort.__file__ = str(ort_dir / "__init__.py")
    mock_ort.get_available_providers.return_value = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    monkeypatch.setitem(sys.modules, "onnxruntime", mock_ort)

    cdll_mock = MagicMock()
    monkeypatch.setattr(ctypes, "CDLL", cdll_mock)

    assert gfd._has_cuda_onnxruntime() is True
    assert gfd._has_cuda_onnxruntime() is True
    mock_ort.get_available_providers.assert_called_once()
    cdll_mock.assert_called_once_with(str(lib_path.resolve()))


def test_has_cuda_onnxruntime_false_on_cdll_oserror_and_cached(monkeypatch, tmp_path, caplog):
    import ctypes
    import logging
    import sys
    from unittest.mock import MagicMock
    import scripts.gaming_facecam_detector as gfd

    monkeypatch.setattr(gfd, "_CACHED_CUDA_ORT", None)
    monkeypatch.setattr(sys, "platform", "linux")

    ort_dir = tmp_path / "onnxruntime"
    capi_dir = ort_dir / "capi"
    capi_dir.mkdir(parents=True)
    lib_path = capi_dir / "libonnxruntime_providers_cuda.so"
    lib_path.write_bytes(b"")

    mock_ort = MagicMock()
    mock_ort.__file__ = str(ort_dir / "__init__.py")
    mock_ort.get_available_providers.return_value = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    monkeypatch.setitem(sys.modules, "onnxruntime", mock_ort)

    cdll_mock = MagicMock(side_effect=OSError("libcublasLt.so.11: cannot open shared object file"))
    monkeypatch.setattr(ctypes, "CDLL", cdll_mock)

    with caplog.at_level(logging.WARNING, logger="scripts.gaming_facecam_detector"):
        assert gfd._has_cuda_onnxruntime() is False
        assert gfd._has_cuda_onnxruntime() is False

    mock_ort.get_available_providers.assert_called_once()
    cdll_mock.assert_called_once_with(str(lib_path.resolve()))
    assert any("libcublasLt.so.11" in rec.message for rec in caplog.records)


def test_has_cuda_onnxruntime_false_on_missing_file_attr(monkeypatch):
    import sys
    from unittest.mock import MagicMock
    import scripts.gaming_facecam_detector as gfd

    monkeypatch.setattr(gfd, "_CACHED_CUDA_ORT", None)
    mock_ort = MagicMock()
    mock_ort.__file__ = None
    mock_ort.get_available_providers.return_value = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    monkeypatch.setitem(sys.modules, "onnxruntime", mock_ort)

    assert gfd._has_cuda_onnxruntime() is False
    assert gfd._has_cuda_onnxruntime() is False
    mock_ort.get_available_providers.assert_called_once()


def test_has_cuda_onnxruntime_false_on_missing_provider_lib(monkeypatch, tmp_path):
    import ctypes
    import sys
    from unittest.mock import MagicMock
    import scripts.gaming_facecam_detector as gfd

    monkeypatch.setattr(gfd, "_CACHED_CUDA_ORT", None)
    monkeypatch.setattr(sys, "platform", "linux")

    ort_dir = tmp_path / "onnxruntime"
    ort_dir.mkdir(parents=True)

    mock_ort = MagicMock()
    mock_ort.__file__ = str(ort_dir / "__init__.py")
    mock_ort.get_available_providers.return_value = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    monkeypatch.setitem(sys.modules, "onnxruntime", mock_ort)

    cdll_mock = MagicMock()
    monkeypatch.setattr(ctypes, "CDLL", cdll_mock)

    assert gfd._has_cuda_onnxruntime() is False
    cdll_mock.assert_not_called()


def test_has_cuda_onnxruntime_windows_dll_probe(monkeypatch, tmp_path):
    import ctypes
    import sys
    from unittest.mock import MagicMock
    import scripts.gaming_facecam_detector as gfd

    monkeypatch.setattr(gfd, "_CACHED_CUDA_ORT", None)
    monkeypatch.setattr(sys, "platform", "win32")

    ort_dir = tmp_path / "onnxruntime"
    capi_dir = ort_dir / "capi"
    capi_dir.mkdir(parents=True)
    lib_path = capi_dir / "onnxruntime_providers_cuda.dll"
    lib_path.write_bytes(b"")

    mock_ort = MagicMock()
    mock_ort.__file__ = str(ort_dir / "__init__.py")
    mock_ort.get_available_providers.return_value = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    monkeypatch.setitem(sys.modules, "onnxruntime", mock_ort)

    cdll_mock = MagicMock()
    monkeypatch.setattr(ctypes, "CDLL", cdll_mock)

    assert gfd._has_cuda_onnxruntime() is True
    cdll_mock.assert_called_once_with(str(lib_path.resolve()))


def test_has_cuda_onnxruntime_linux_preloads_shared_lib_rtld_global(monkeypatch, tmp_path):
    import ctypes
    import sys
    from unittest.mock import MagicMock, call
    import scripts.gaming_facecam_detector as gfd

    monkeypatch.setattr(gfd, "_CACHED_CUDA_ORT", None)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(ctypes, "RTLD_GLOBAL", 256, raising=False)

    ort_dir = tmp_path / "onnxruntime"
    capi_dir = ort_dir / "capi"
    capi_dir.mkdir(parents=True)
    shared_path = capi_dir / "libonnxruntime_providers_shared.so"
    shared_path.write_bytes(b"")
    cuda_path = capi_dir / "libonnxruntime_providers_cuda.so"
    cuda_path.write_bytes(b"")

    mock_ort = MagicMock()
    mock_ort.__file__ = str(ort_dir / "__init__.py")
    mock_ort.get_available_providers.return_value = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    monkeypatch.setitem(sys.modules, "onnxruntime", mock_ort)

    cdll_mock = MagicMock()
    monkeypatch.setattr(ctypes, "CDLL", cdll_mock)

    assert gfd._has_cuda_onnxruntime() is True
    assert cdll_mock.call_args_list == [
        call(str(shared_path.resolve()), mode=256),
        call(str(cuda_path.resolve())),
    ]


def test_has_cuda_onnxruntime_false_cpu_only_and_cached(monkeypatch):
    import sys
    from unittest.mock import MagicMock
    import scripts.gaming_facecam_detector as gfd

    monkeypatch.setattr(gfd, "_CACHED_CUDA_ORT", None)
    mock_ort = MagicMock()
    mock_ort.get_available_providers.return_value = ["CPUExecutionProvider"]
    monkeypatch.setitem(sys.modules, "onnxruntime", mock_ort)

    assert gfd._has_cuda_onnxruntime() is False
    assert gfd._has_cuda_onnxruntime() is False
    mock_ort.get_available_providers.assert_called_once()


def test_has_cuda_onnxruntime_false_on_import_error_and_cached(monkeypatch):
    import builtins
    import sys
    import scripts.gaming_facecam_detector as gfd

    monkeypatch.setattr(gfd, "_CACHED_CUDA_ORT", None)
    monkeypatch.delitem(sys.modules, "onnxruntime", raising=False)
    real_import = builtins.__import__
    attempts = {"count": 0}

    def fake_import(name, *args, **kwargs):
        if name == "onnxruntime":
            attempts["count"] += 1
            raise ImportError("onnxruntime missing")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    assert gfd._has_cuda_onnxruntime() is False
    assert gfd._has_cuda_onnxruntime() is False
    assert attempts["count"] == 1


def _make_mock_cv2_for_quadrant():
    import numpy as np
    from unittest.mock import MagicMock

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1000,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 1000,
        mock_cv2.CAP_PROP_FRAME_COUNT: 100,
    }.get(prop, 0)
    mock_cap.read.return_value = (True, np.zeros((1000, 1000, 3), dtype=np.uint8))
    mock_cv2.VideoCapture.return_value = mock_cap

    mock_cascade = MagicMock()
    mock_cascade.detectMultiScale.return_value = [[50, 50, 100, 100]]
    mock_cv2.CascadeClassifier.return_value = mock_cascade
    mock_cv2.data.haarcascades = "/dummy/cascades"
    return mock_cv2, mock_cascade


def test_auto_detect_facecam_quadrant_cuda_insightface_first_skips_haar(tmp_path):
    import sys
    import types
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "cuda_primary.mp4"
    dummy_video.write_text("fake video")
    mock_cv2, mock_cascade = _make_mock_cv2_for_quadrant()

    mock_face = MagicMock()
    mock_face.bbox = [750.0, 50.0, 850.0, 150.0]  # top-right: cx=0.8, cy=0.1
    mock_insight_app = MagicMock()
    mock_insight_app.get.return_value = [mock_face]
    mock_init = MagicMock(return_value=mock_insight_app)
    fake_fdi = types.SimpleNamespace(init_insightface=mock_init)

    with patch.dict(sys.modules, {"cv2": mock_cv2, "scripts.face_detection_insightface": fake_fdi}), \
         patch("scripts.gaming_facecam_detector._has_cuda_onnxruntime", return_value=True), \
         patch("os.path.exists", return_value=True):
        quadrant, box = auto_detect_facecam_quadrant(str(dummy_video), sample_frames=3)

    assert quadrant == "top-right"
    assert box == FACECAM_QUADRANTS["top-right"]
    mock_init.assert_called_once()
    assert mock_insight_app.get.call_count == 3
    assert not mock_cv2.CascadeClassifier.called
    assert not mock_cascade.detectMultiScale.called


def test_auto_detect_facecam_quadrant_cuda_fallback_to_haar_on_init_error(tmp_path):
    import sys
    import types
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "cuda_init_err.mp4"
    dummy_video.write_text("fake video")
    mock_cv2, mock_cascade = _make_mock_cv2_for_quadrant()

    mock_init = MagicMock(side_effect=RuntimeError("ort cuda boom"))
    fake_fdi = types.SimpleNamespace(init_insightface=mock_init)

    with patch.dict(sys.modules, {"cv2": mock_cv2, "scripts.face_detection_insightface": fake_fdi}), \
         patch("scripts.gaming_facecam_detector._has_cuda_onnxruntime", return_value=True), \
         patch("os.path.exists", return_value=True):
        quadrant, box = auto_detect_facecam_quadrant(str(dummy_video), sample_frames=2)

    assert quadrant == "top-left"
    assert box == FACECAM_QUADRANTS["top-left"]
    mock_init.assert_called_once()
    mock_cv2.CascadeClassifier.assert_called_once()
    assert mock_cascade.detectMultiScale.call_count == 2


def test_auto_detect_facecam_quadrant_cuda_fallback_to_haar_on_empty_detection(tmp_path):
    import sys
    import types
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "cuda_empty.mp4"
    dummy_video.write_text("fake video")
    mock_cv2, mock_cascade = _make_mock_cv2_for_quadrant()

    mock_insight_app = MagicMock()
    mock_insight_app.get.return_value = []
    mock_init = MagicMock(return_value=mock_insight_app)
    fake_fdi = types.SimpleNamespace(init_insightface=mock_init)

    with patch.dict(sys.modules, {"cv2": mock_cv2, "scripts.face_detection_insightface": fake_fdi}), \
         patch("scripts.gaming_facecam_detector._has_cuda_onnxruntime", return_value=True), \
         patch("os.path.exists", return_value=True):
        quadrant, box = auto_detect_facecam_quadrant(str(dummy_video), sample_frames=2)

    assert quadrant == "top-left"
    assert box == FACECAM_QUADRANTS["top-left"]
    mock_init.assert_called_once()
    assert mock_insight_app.get.call_count == 2
    mock_cv2.CascadeClassifier.assert_called_once()
    assert mock_cascade.detectMultiScale.call_count == 2


def test_auto_detect_facecam_quadrant_cpu_haar_first_skips_insightface(tmp_path):
    import sys
    import types
    from unittest.mock import patch, MagicMock

    dummy_video = tmp_path / "cpu_primary.mp4"
    dummy_video.write_text("fake video")
    mock_cv2, mock_cascade = _make_mock_cv2_for_quadrant()

    mock_init = MagicMock()
    fake_fdi = types.SimpleNamespace(init_insightface=mock_init)

    with patch.dict(sys.modules, {"cv2": mock_cv2, "scripts.face_detection_insightface": fake_fdi}), \
         patch("scripts.gaming_facecam_detector._has_cuda_onnxruntime", return_value=False), \
         patch("os.path.exists", return_value=True):
        quadrant, box = auto_detect_facecam_quadrant(str(dummy_video), sample_frames=2)

    assert quadrant == "top-left"
    assert box == FACECAM_QUADRANTS["top-left"]
    mock_cv2.CascadeClassifier.assert_called_once()
    assert mock_cascade.detectMultiScale.call_count == 2
    mock_init.assert_not_called()


def test_auto_detect_facecam_box_forwards_sample_frames_and_min_votes():
    from unittest.mock import patch

    with patch(
        "scripts.gaming_facecam_detector.auto_detect_facecam_quadrant",
        return_value=("top-left", FACECAM_QUADRANTS["top-left"]),
    ) as mock_quadrant:
        result = auto_detect_facecam_box("video.mp4", sample_frames=3, min_votes=2)

    assert result == FACECAM_QUADRANTS["top-left"]
    mock_quadrant.assert_called_once_with("video.mp4", sample_frames=3, min_votes=2)


def test_merge_facecam_windows_cases():
    assert _merge_facecam_windows([]) == []
    assert _merge_facecam_windows([10.0]) == [(9.5, 11.0, [10.0])]
    assert _merge_facecam_windows([0.2]) == [(0.0, 1.2, [0.2])]
    assert _merge_facecam_windows([0.0]) == [(0.0, 1.0, [0.0])]
    assert _merge_facecam_windows([10.0, 10.8, 12.0]) == [(9.5, 13.0, [10.0, 10.8, 12.0])]
    assert _merge_facecam_windows([10.0, 20.0]) == [
        (9.5, 11.0, [10.0]),
        (19.5, 21.0, [20.0]),
    ]


def test_extract_facecam_window_clip_cmd_order_and_fallback(tmp_path):
    import subprocess
    from unittest.mock import patch

    cmds = []
    real_named_temp = tempfile.NamedTemporaryFile

    def fake_temp_file(*args, **kwargs):
        f = real_named_temp(*args, **kwargs)
        with open(f.name, "wb") as w:
            w.write(b"clip")
        return f

    def fake_run(cmd, **kwargs):
        cmds.append(cmd)
        if len(cmds) == 1:
            raise subprocess.CalledProcessError(1, cmd)
        with open(cmd[-1], "wb") as w:
            w.write(b"clip")
        return None

    attempts = [
        (["-hwaccel", "cuda"], "h264_nvenc", "p1", ["-b:v", "1M"]),
        ([], "libx264", "ultrafast", ["-crf", "28"]),
    ]

    with patch("tempfile.NamedTemporaryFile", side_effect=fake_temp_file), \
         patch("subprocess.run", side_effect=fake_run):
        out = _extract_facecam_window_clip(
            "/content/drive/MyDrive/vod.mp4",
            "0.68,0.05,0.28,0.22",
            start_sec=9.5,
            duration_sec=1.5,
            timeout_sec=30,
            scratch_dir=str(tmp_path),
            attempts=attempts,
        )

    assert out is not None
    if os.path.exists(out):
        os.remove(out)
    assert len(cmds) == 2
    for cmd in cmds:
        ss_idx = cmd.index("-ss")
        i_idx = cmd.index("-i")
        t_idx = cmd.index("-t")
        assert ss_idx < i_idx < t_idx
        assert cmd[ss_idx + 1] == "9.50"
        assert cmd[t_idx + 1] == "1.50"
    assert "-hwaccel" in cmds[0]
    assert "h264_nvenc" in cmds[0]
    assert "libx264" in cmds[1]


def test_extract_facecam_window_clip_cleans_up_on_errors(tmp_path):
    import subprocess
    from unittest.mock import patch

    real_named_temp = tempfile.NamedTemporaryFile
    attempts = [([], "libx264", "ultrafast", ["-crf", "28"])]

    for err in (
        subprocess.CalledProcessError(1, "ffmpeg"),
        subprocess.TimeoutExpired(cmd=["ffmpeg"], timeout=10),
    ):
        created = []

        def track_temp(*args, **kwargs):
            f = real_named_temp(*args, **kwargs)
            created.append(f.name)
            return f

        with patch("tempfile.NamedTemporaryFile", side_effect=track_temp), \
             patch("subprocess.run", side_effect=err):
            res = _extract_facecam_window_clip(
                "vod.mp4",
                "0.68,0.05,0.28,0.22",
                start_sec=1.0,
                duration_sec=1.5,
                timeout_sec=10,
                scratch_dir=str(tmp_path),
                attempts=attempts,
            )
        assert res is None
        assert len(created) == 1
        assert not os.path.exists(created[0])

    # Zero-byte output cleanup
    created_zero = []

    def track_zero_temp(*args, **kwargs):
        f = real_named_temp(*args, **kwargs)
        created_zero.append(f.name)
        return f

    with patch("tempfile.NamedTemporaryFile", side_effect=track_zero_temp), \
         patch("subprocess.run"):
        res = _extract_facecam_window_clip(
            "vod.mp4",
            "0.68,0.05,0.28,0.22",
            start_sec=1.0,
            duration_sec=1.5,
            timeout_sec=10,
            scratch_dir=str(tmp_path),
            attempts=attempts,
        )
    assert res is None
    assert len(created_zero) == 1
    assert not os.path.exists(created_zero[0])


def test_detect_facecam_reactions_fuse_window_none_aborts_no_fuse_read(capsys):
    import sys
    from unittest.mock import patch, MagicMock

    fuse_video = "/content/drive/MyDrive/vod.mp4"
    mock_cv2 = MagicMock()
    real_exists = os.path.exists

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("os.path.exists", side_effect=lambda p: True if p == fuse_video else real_exists(p)), \
         patch("scripts.gaming_facecam_detector._extract_facecam_window_clip", return_value=None) as mock_win_extract:
        res = detect_facecam_reactions(
            fuse_video,
            facecam_box_str="0.68,0.05,0.28,0.22",
            candidate_timestamps=[5.0, 20.0],
        )

    assert len(res) == 2
    assert [r["timestamp"] for r in res] == [5.0, 20.0]
    assert all(r["score"] == 0.0 for r in res)
    assert mock_win_extract.call_count == 2
    mock_cv2.VideoCapture.assert_not_called()
    captured = capsys.readouterr()
    assert "[FACECAM] Warning:" in captured.out


def test_detect_facecam_reactions_fuse_consecutive_failure_fast_abort(capsys):
    import sys
    from unittest.mock import patch, MagicMock

    fuse_video = "/content/drive/MyDrive/vod.mp4"
    mock_cv2 = MagicMock()
    real_exists = os.path.exists

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("os.path.exists", side_effect=lambda p: True if p == fuse_video else real_exists(p)), \
         patch("scripts.gaming_facecam_detector._extract_facecam_window_clip", return_value=None) as mock_win_extract:
        res = detect_facecam_reactions(
            fuse_video,
            facecam_box_str="0.68,0.05,0.28,0.22",
            candidate_timestamps=[5.0, 20.0, 40.0, 60.0],
        )

    assert mock_win_extract.call_count == 2
    mock_cv2.VideoCapture.assert_not_called()
    assert [r["timestamp"] for r in res] == [5.0, 20.0, 40.0, 60.0]
    assert all(r["score"] == 0.0 for r in res)
    captured = capsys.readouterr()
    assert "Aborting remaining sparse windows" in captured.out


def test_detect_facecam_reactions_fuse_deadline_mid_scan(tmp_path, capsys):
    import sys
    import numpy as np
    from unittest.mock import patch, MagicMock

    fuse_video = "/content/drive/MyDrive/vod.mp4"
    win1 = tmp_path / "win1.mp4"
    win1.write_bytes(b"data")
    real_exists = os.path.exists

    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FRAME_WIDTH: 320,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 180,
        mock_cv2.CAP_PROP_FPS: 30.0,
        mock_cv2.CAP_PROP_FRAME_COUNT: 90,
    }.get(prop, 0)
    mock_cap.read.return_value = (True, np.zeros((180, 320, 3), dtype=np.uint8))
    mock_cv2.VideoCapture.return_value = mock_cap

    # start_time=0.0, window1 check=1.0 (<10.0), window2 check=15.0 (>=10.0), summary=15.1
    mono_values = iter([0.0, 1.0, 15.0, 15.1])

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("os.path.exists", side_effect=lambda p: True if p in (fuse_video, str(win1)) else real_exists(p)), \
         patch("scripts.gaming_facecam_detector.time.monotonic", side_effect=lambda: next(mono_values)), \
         patch("scripts.gaming_facecam_detector._detect_face_in_region", return_value={"bbox": (10, 10, 60, 60), "center": (35.0, 35.0), "mar": 0.25}), \
         patch("scripts.gaming_facecam_detector._extract_facecam_window_clip", return_value=str(win1)) as mock_win_extract:
        res = detect_facecam_reactions(
            fuse_video,
            facecam_box_str="0.68,0.05,0.28,0.22",
            candidate_timestamps=[5.0, 20.0],
            deadline_sec=10.0,
        )

    assert mock_win_extract.call_count == 1
    assert len(res) == 2
    assert res[0]["timestamp"] == 5.0
    assert res[0]["score"] > 0.0
    assert res[1]["timestamp"] == 20.0
    assert res[1]["score"] == 0.0
    assert not win1.exists()
    captured = capsys.readouterr()
    assert "Wall-clock deadline reached" in captured.out


def test_auto_detect_facecam_quadrant_fuse_deadline_early_stop(capsys):
    import sys
    import types
    import numpy as np
    from unittest.mock import patch, MagicMock

    fuse_video = "/content/drive/MyDrive/vod.mp4"
    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FRAME_COUNT: 1000,
        mock_cv2.CAP_PROP_FRAME_WIDTH: 1280,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 720,
    }.get(prop, 0)
    mock_cap.read.return_value = (True, np.zeros((720, 1280, 3), dtype=np.uint8))
    mock_cv2.VideoCapture.return_value = mock_cap
    mock_cv2.CascadeClassifier.return_value = MagicMock(detectMultiScale=MagicMock(return_value=[]))
    mock_cv2.data.haarcascades = "/dummy"
    fake_fdi = types.SimpleNamespace(init_insightface=MagicMock(return_value=None))

    # start=0.0, sample1=1.0 (<5.0), sample2=10.0 (>=5.0), end=10.1
    mono_values = iter([0.0, 1.0, 10.0, 10.1])

    with patch.dict(sys.modules, {"cv2": mock_cv2, "scripts.face_detection_insightface": fake_fdi}), \
         patch("scripts.gaming_facecam_detector._has_cuda_onnxruntime", return_value=False), \
         patch("scripts.gaming_facecam_detector.time.monotonic", side_effect=lambda: next(mono_values)), \
         patch("os.path.exists", return_value=True):
        quad, box = auto_detect_facecam_quadrant(fuse_video, sample_frames=5, min_votes=1, deadline_sec=5.0)

    assert (quad, box) == (None, None)
    assert mock_cap.read.call_count == 1
    assert mock_cap.release.called
    captured = capsys.readouterr()
    assert "[FACECAM-AUTO] Warning: Wall-clock deadline reached" in captured.out


def test_detect_facecam_reactions_fuse_empty_candidates():
    import sys
    from unittest.mock import patch, MagicMock

    fuse_video = "/content/drive/MyDrive/vod.mp4"
    mock_cv2 = MagicMock()
    real_exists = os.path.exists

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("os.path.exists", side_effect=lambda p: True if p == fuse_video else real_exists(p)), \
         patch("scripts.gaming_facecam_detector._extract_facecam_window_clip") as mock_win_extract:
        assert detect_facecam_reactions(fuse_video, candidate_timestamps=[]) == []
        assert detect_facecam_reactions(fuse_video, candidate_timestamps=None) == []

    mock_win_extract.assert_not_called()
    mock_cv2.VideoCapture.assert_not_called()


def test_progress_prints_scratch_and_auto_and_reactions(tmp_path, capsys):
    import sys
    import collections
    import types
    import numpy as np
    from unittest.mock import patch, MagicMock

    Usage = collections.namedtuple("Usage", ["total", "used", "free"])
    real_named_temp = tempfile.NamedTemporaryFile

    def fake_temp(*args, **kwargs):
        f = real_named_temp(*args, **kwargs)
        with open(f.name, "wb") as w:
            w.write(b"0123456789")
        return f

    with patch("shutil.disk_usage", return_value=Usage(10**9, 10**8, 9 * 10**8)), \
         patch("tempfile.NamedTemporaryFile", side_effect=fake_temp), \
         patch("subprocess.run"):
        res = extract_facecam_scratch_video("video.mp4", "0.68,0.05,0.28,0.22", max_timestamp=10.0)
    if res and os.path.exists(res):
        os.remove(res)
    out = capsys.readouterr().out
    assert "[SCRATCH] Starting extraction" in out
    assert "[SCRATCH] Extraction complete" in out

    local_video = tmp_path / "local.mp4"
    local_video.write_bytes(b"v")
    mock_cv2 = MagicMock()
    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_cap.get.side_effect = lambda prop: {
        mock_cv2.CAP_PROP_FRAME_COUNT: 100,
        mock_cv2.CAP_PROP_FRAME_WIDTH: 640,
        mock_cv2.CAP_PROP_FRAME_HEIGHT: 360,
        mock_cv2.CAP_PROP_FPS: 30.0,
    }.get(prop, 0)
    mock_cap.read.return_value = (True, np.zeros((360, 640, 3), dtype=np.uint8))
    mock_cv2.VideoCapture.return_value = mock_cap
    mock_cv2.CascadeClassifier.return_value = MagicMock(detectMultiScale=MagicMock(return_value=[]))
    mock_cv2.data.haarcascades = "/dummy"
    fake_fdi = types.SimpleNamespace(init_insightface=MagicMock(return_value=None))

    with patch.dict(sys.modules, {"cv2": mock_cv2, "scripts.face_detection_insightface": fake_fdi}), \
         patch("scripts.gaming_facecam_detector._has_cuda_onnxruntime", return_value=False), \
         patch("os.path.exists", return_value=True):
        auto_detect_facecam_quadrant(str(local_video), sample_frames=2)
        detect_facecam_reactions(str(local_video), facecam_box_str="0.68,0.05,0.28,0.22", candidate_timestamps=[1.0])

    out = capsys.readouterr().out
    assert "[FACECAM-AUTO] Scanning" in out
    assert "[FACECAM-AUTO] Sample 1/2" in out
    assert "[FACECAM] Scanning" in out
    assert "[FACECAM] Done:" in out


def test_run_ffmpeg_scratch_crop_deadline_skips_retry_and_timeout_short_circuits(tmp_path, capsys):
    import subprocess
    from unittest.mock import patch

    attempts = [
        (["-hwaccel", "cuda"], "h264_nvenc", "p1", ["-b:v", "1M"]),
        ([], "libx264", "ultrafast", ["-crf", "28"]),
    ]

    # Case 1: attempt 1 raises CalledProcessError, monotonic advances past deadline -> skip attempt 2
    out1 = tmp_path / "deadline_skip.mp4"
    out1.write_bytes(b"partial")
    mono_values = iter([2.0, 12.0])  # deadline=10.0 -> attempt 1 gets timeout=8, attempt 2 skipped

    with patch("scripts.gaming_facecam_detector.time.monotonic", side_effect=lambda: next(mono_values)), \
         patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "ffmpeg")) as mock_run:
        ok, fatal = _run_ffmpeg_scratch_crop(
            "vod.mp4",
            "0.68,0.05,0.28,0.22",
            str(out1),
            timeout_sec=30,
            start_sec=1.0,
            duration_sec=1.5,
            attempts=attempts,
            log_prefix="FACECAM-WIN",
            deadline=10.0,
        )

    assert (ok, fatal) == (False, True)
    assert mock_run.call_count == 1
    assert mock_run.call_args.kwargs["timeout"] == 8
    assert not out1.exists()
    assert "Wall-clock deadline exceeded" in capsys.readouterr().out

    # Case 2: TimeoutExpired short-circuits retries and unlinks partial file
    out2 = tmp_path / "timeout_short.mp4"
    out2.write_bytes(b"partial")

    with patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd=["ffmpeg"], timeout=5)) as mock_run:
        ok, fatal = _run_ffmpeg_scratch_crop(
            "vod.mp4",
            "0.68,0.05,0.28,0.22",
            str(out2),
            timeout_sec=5,
            start_sec=1.0,
            duration_sec=1.5,
            attempts=attempts,
            log_prefix="FACECAM-WIN",
        )

    assert (ok, fatal) == (False, True)
    assert mock_run.call_count == 1
    assert not out2.exists()


def test_detect_facecam_reactions_fuse_invalid_timestamps_returns_empty():
    import sys
    from unittest.mock import patch, MagicMock

    fuse_video = "/content/drive/MyDrive/vod.mp4"
    mock_cv2 = MagicMock()
    real_exists = os.path.exists

    with patch.dict(sys.modules, {"cv2": mock_cv2}), \
         patch("os.path.exists", side_effect=lambda p: True if p == fuse_video else real_exists(p)), \
         patch("scripts.gaming_facecam_detector._extract_facecam_window_clip") as mock_win_extract:
        res = detect_facecam_reactions(
            fuse_video,
            facecam_box_str="0.68,0.05,0.28,0.22",
            candidate_timestamps=[-5.0, float("nan"), float("inf"), float("-inf")],
        )

    assert res == []
    mock_win_extract.assert_not_called()
    mock_cv2.VideoCapture.assert_not_called()
