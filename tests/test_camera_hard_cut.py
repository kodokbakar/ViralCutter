"""Deterministic unit tests for tripod-locked dead-zone, hard-cut framing, and active-speaker switching."""

import importlib
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


def _import_edit_video():
    """Import scripts.edit_video, conditionally stubbing missing cv2/numpy/mediapipe."""
    saved = {}
    stubbed = []

    if importlib.util.find_spec("numpy") is None:
        np_stub = types.ModuleType("numpy")

        class _FakeArray(list):
            def astype(self, _dtype):
                return self

            def tolist(self):
                return list(self)

            def __sub__(self, other):
                return _FakeArray([a - b for a, b in zip(self, other)])

            def __add__(self, other):
                return _FakeArray([a + b for a, b in zip(self, other)])

            def __mul__(self, scalar):
                return _FakeArray([a * scalar for a in self])

            def __rmul__(self, scalar):
                return _FakeArray([scalar * a for a in self])

        def _array(x, *a, **kw):
            if isinstance(x, (list, tuple)):
                return _FakeArray(
                    [_array(v) if isinstance(v, (list, tuple)) else v for v in x]
                )
            return x

        def _linspace(start, stop, num, dtype=None):
            out = []
            for s in range(int(num)):
                t = s / max(1, int(num) - 1) if int(num) > 1 else 1.0
                row = []
                for a, b in zip(start, stop):
                    if isinstance(a, (list, tuple)):
                        row.append([int((1 - t) * av + t * bv) for av, bv in zip(a, b)])
                    else:
                        row.append(int((1 - t) * a + t * b))
                out.append(row)
            return out

        def _norm(vec):
            return sum(float(v) ** 2 for v in vec) ** 0.5

        np_stub.ndarray = _FakeArray
        np_stub.array = _array
        np_stub.linspace = _linspace
        np_stub.sqrt = lambda x: x ** 0.5
        np_stub.array_equal = lambda a, b: list(a) == list(b)
        np_stub.linalg = types.SimpleNamespace(norm=_norm)
        saved["numpy"] = sys.modules.get("numpy")
        sys.modules["numpy"] = np_stub
        stubbed.append("numpy")

    if importlib.util.find_spec("cv2") is None:
        cv2_stub = types.ModuleType("cv2")
        cv2_stub.CAP_PROP_FPS = 5
        cv2_stub.CAP_PROP_FRAME_WIDTH = 3
        cv2_stub.CAP_PROP_FRAME_HEIGHT = 4
        cv2_stub.CAP_PROP_FRAME_COUNT = 7
        cv2_stub.COLOR_BGR2GRAY = 6
        cv2_stub.COLOR_BGR2RGB = 4
        cv2_stub.INTER_AREA = 3
        cv2_stub.INTER_LANCZOS4 = 4
        cv2_stub.resize = MagicMock()
        cv2_stub.VideoWriter_fourcc = lambda *a: 0
        cv2_stub.VideoCapture = MagicMock()
        cv2_stub.VideoWriter = MagicMock()
        cv2_stub.CascadeClassifier = MagicMock()
        cv2_stub.cvtColor = MagicMock(side_effect=lambda frame, _code: frame)
        cv2_stub.data = types.SimpleNamespace(haarcascades="")
        saved["cv2"] = sys.modules.get("cv2")
        sys.modules["cv2"] = cv2_stub
        stubbed.append("cv2")

    if importlib.util.find_spec("mediapipe") is None:
        mp_stub = types.ModuleType("mediapipe")
        mp_stub.solutions = types.SimpleNamespace(
            face_detection=MagicMock(),
            face_mesh=MagicMock(),
            pose=MagicMock(),
        )
        saved["mediapipe"] = sys.modules.get("mediapipe")
        sys.modules["mediapipe"] = mp_stub
        stubbed.append("mediapipe")

    try:
        return importlib.import_module("scripts.edit_video")
    finally:
        for mod_name in stubbed:
            if saved.get(mod_name) is None:
                sys.modules.pop(mod_name, None)
            else:
                sys.modules[mod_name] = saved[mod_name]


edit_video = _import_edit_video()


def _make_cap(fps=10.0, frames=None, width=1920, height=1080):
    cap = MagicMock()
    cap.isOpened.return_value = True
    frame_list = list(frames) if frames is not None else []

    def _get(prop):
        if prop == edit_video.cv2.CAP_PROP_FPS:
            return fps
        if prop == edit_video.cv2.CAP_PROP_FRAME_WIDTH:
            return width
        if prop == edit_video.cv2.CAP_PROP_FRAME_HEIGHT:
            return height
        if prop == edit_video.cv2.CAP_PROP_FRAME_COUNT:
            return len(frame_list)
        return 0

    cap.get.side_effect = _get
    cap.read.side_effect = [(True, f) for f in frame_list] + [(False, None)]
    return cap


def _make_frame_obj(width=1920, height=1080):
    frame = MagicMock()
    frame.shape = (height, width, 3)
    return frame


def _make_mediapipe_face_landmarks(cx_px, cy_px, mar_ratio, frame_w=1920, frame_h=1080):
    """Build minimal MediaPipe FaceMesh landmark object with indices 13, 14, 78, 308."""
    mouth_w = 60.0
    mouth_h = mouth_w * mar_ratio
    lms = [types.SimpleNamespace(x=cx_px / frame_w, y=cy_px / frame_h) for _ in range(310)]
    lms[78] = types.SimpleNamespace(x=(cx_px - mouth_w / 2.0) / frame_w, y=cy_px / frame_h)
    lms[308] = types.SimpleNamespace(x=(cx_px + mouth_w / 2.0) / frame_w, y=cy_px / frame_h)
    lms[13] = types.SimpleNamespace(x=cx_px / frame_w, y=(cy_px - mouth_h / 2.0) / frame_h)
    lms[14] = types.SimpleNamespace(x=cx_px / frame_w, y=(cy_px + mouth_h / 2.0) / frame_h)
    return types.SimpleNamespace(landmark=lms)


def _make_insightface_landmarks_68(cx, cy, mar_ratio):
    """Build 68-point 3D landmarks array with indices 60, 62, 64, 66 matching calculate_mouth_ratio."""
    mouth_w = 40.0
    mouth_h = mouth_w * mar_ratio
    pts = [[float(cx), float(cy), 0.0] for _ in range(68)]
    pts[60] = [cx - mouth_w / 2.0, float(cy), 0.0]
    pts[64] = [cx + mouth_w / 2.0, float(cy), 0.0]
    pts[62] = [float(cx), cy - mouth_h / 2.0, 0.0]
    pts[66] = [float(cx), cy + mouth_h / 2.0, 0.0]
    return edit_video.np.array(pts)


class TestCameraHardCut(unittest.TestCase):
    def test_dead_zone_holds_camera_static_mediapipe(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 10.0, "avg_fps": 10.0}
            frames = [_make_frame_obj() for _ in range(4)]
            cap = _make_cap(fps=10.0, frames=frames)

            # Face moves <= 25 px from initial center (140, 140), all within dead_zone=40
            detect_seq = [
                [(100, 100, 80, 80)],
                [(115, 110, 80, 80)],
                [(120, 95, 80, 80)],
                [(85, 105, 80, 80)],
            ]
            seen_bboxes = []

            def _capture_crop(_frame, bbox):
                seen_bboxes.append(tuple(bbox))
                return object()

            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video, "detect_face_or_body_two_faces", side_effect=detect_seq), \
                 patch.object(edit_video, "crop_and_resize_single_face", side_effect=_capture_crop), \
                 patch.object(edit_video, "finalize_video"):
                edit_video.generate_short_mediapipe(
                    in_file, out_file, 0, "1", str(proj), str(final_dir),
                    MagicMock(), MagicMock(), MagicMock(),
                    detection_period=0.1,
                    dead_zone=40,
                    camera_transition="hard_cut",
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )

            self.assertEqual(seen_bboxes, [(100, 100, 80, 80)] * 4)

    def test_dead_zone_holds_camera_static_insightface(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 10.0, "avg_fps": 10.0}
            frames = [_make_frame_obj() for _ in range(4)]
            cap = _make_cap(fps=10.0, frames=frames)

            detect_seq = [
                [{"bbox": [100, 100, 200, 200], "det_score": 0.95}],
                [{"bbox": [112, 108, 212, 208], "det_score": 0.95}],
                [{"bbox": [90, 110, 190, 210], "det_score": 0.95}],
                [{"bbox": [118, 92, 218, 192], "det_score": 0.95}],
            ]
            seen_bboxes = []

            def _capture_crop(_frame, bbox):
                seen_bboxes.append(list(bbox))
                return object()

            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video, "detect_faces_insightface", side_effect=detect_seq), \
                 patch.object(edit_video, "crop_and_resize_insightface", side_effect=_capture_crop), \
                 patch.object(edit_video, "finalize_video"):
                edit_video.generate_short_insightface(
                    in_file, out_file, 0, str(proj), str(final_dir),
                    face_mode="1",
                    detection_period=0.1,
                    dead_zone=40,
                    camera_transition="hard_cut",
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )

            self.assertEqual(seen_bboxes, [[100, 100, 200, 200]] * 4)

    def test_hard_cut_jumps_without_interpolated_pan_frames(self):
        # 1) MediaPipe: jump from x=100 to x=600 produces zero intermediate frames in hard_cut
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 10.0, "avg_fps": 10.0}

            detect_seq = [
                [(100, 100, 80, 80)],
                [(600, 100, 80, 80)],
                [(600, 100, 80, 80)],
                [(600, 100, 80, 80)],
            ]
            hard_cut_bboxes = []
            cap_hc = _make_cap(fps=10.0, frames=[_make_frame_obj() for _ in range(4)])
            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap_hc), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video, "detect_face_or_body_two_faces", side_effect=detect_seq), \
                 patch.object(edit_video, "crop_and_resize_single_face", side_effect=lambda _f, b: hard_cut_bboxes.append(tuple(b)) or object()), \
                 patch.object(edit_video, "finalize_video"):
                edit_video.generate_short_mediapipe(
                    in_file, out_file, 0, "1", str(proj), str(final_dir),
                    MagicMock(), MagicMock(), MagicMock(),
                    detection_period=0.1,
                    dead_zone=40,
                    camera_transition="hard_cut",
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )

            self.assertEqual(
                hard_cut_bboxes,
                [(100, 100, 80, 80), (600, 100, 80, 80), (600, 100, 80, 80), (600, 100, 80, 80)],
            )

        # 2) InsightFace: hard_cut snaps instantaneously vs smooth interpolates intermediate frames
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 10.0, "avg_fps": 10.0}

            def _run_insightface(mode):
                seq = [
                    [{"bbox": [100, 100, 200, 200], "det_score": 0.95}],
                    [{"bbox": [600, 100, 700, 200], "det_score": 0.95}],
                    [{"bbox": [600, 100, 700, 200], "det_score": 0.95}],
                    [{"bbox": [600, 100, 700, 200], "det_score": 0.95}],
                    [{"bbox": [600, 100, 700, 200], "det_score": 0.95}],
                ]
                seen = []
                cap = _make_cap(fps=10.0, frames=[_make_frame_obj() for _ in range(5)])
                with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                     patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                     patch.object(edit_video, "detect_faces_insightface", side_effect=seq), \
                     patch.object(edit_video, "crop_and_resize_insightface", side_effect=lambda _f, b: seen.append(list(b)) or object()), \
                     patch.object(edit_video, "finalize_video"):
                    edit_video.generate_short_insightface(
                        in_file, out_file, 0, str(proj), str(final_dir),
                        face_mode="1",
                        detection_period=0.1,
                        dead_zone=40,
                        camera_transition=mode,
                        _preprocessed_input="cfr.mp4",
                        _media_timing=timing,
                    )
                return seen

            hc_seen = _run_insightface("hard_cut")
            smooth_seen = _run_insightface("smooth")

            self.assertEqual(
                hc_seen,
                [[100, 100, 200, 200]] + [[600, 100, 700, 200]] * 4,
            )
            # Smooth mode interpolates across 4 frames (e.g. x=225, 350, 475, 600)
            self.assertTrue(any(100 < b[0] < 600 for b in smooth_seen))

    def test_focus_active_speaker_mediapipe_cuts_cooldown_and_silence_lock(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            # fps=10 -> cooldown = int(1.0 * 10) = 10 frames
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 10.0, "avg_fps": 10.0}
            total_frames = 17
            frames = [_make_frame_obj() for _ in range(total_frames)]
            cap = _make_cap(fps=10.0, frames=frames)

            left_face = (100, 200, 100, 100)   # center (150, 250), area 10000
            right_face = (800, 200, 120, 120)  # center (860, 260), area 14400 (larger!)
            left_bigger = (100, 200, 140, 140) # center (170, 270), area 19600 (even larger during silence)

            detect_seq = []
            mesh_seq = []
            for idx in range(total_frames):
                if idx >= 12:
                    # Both silent, Left is larger area -> must stay locked on Right!
                    detect_seq.append([left_bigger, right_face])
                    l_mar, r_mar = 0.0, 0.0
                elif idx <= 1:
                    # Left talking -> locks Left at frame 0 (last_cut_frame=0)
                    detect_seq.append([left_face, right_face])
                    l_mar, r_mar = 0.12, 0.0
                else:
                    # Frames 2..11: Right talking, Left silent -> cooldown holds Left until frame 10!
                    detect_seq.append([left_face, right_face])
                    l_mar, r_mar = 0.0, 0.12

                mesh_seq.append(
                    types.SimpleNamespace(
                        multi_face_landmarks=[
                            _make_mediapipe_face_landmarks(150, 250, l_mar),
                            _make_mediapipe_face_landmarks(860, 260, r_mar),
                        ]
                    )
                )

            face_mesh = MagicMock()
            face_mesh.process.side_effect = mesh_seq
            seen_bboxes = []

            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video.cv2, "cvtColor", side_effect=lambda f, _c: f), \
                 patch.object(edit_video, "detect_face_or_body_two_faces", side_effect=detect_seq), \
                 patch.object(edit_video, "crop_and_resize_single_face", side_effect=lambda _f, b: seen_bboxes.append(tuple(b)) or object()), \
                 patch.object(edit_video, "finalize_video"):
                edit_video.generate_short_mediapipe(
                    in_file, out_file, 0, "1", str(proj), str(final_dir),
                    MagicMock(), face_mesh, MagicMock(),
                    detection_period=0.1,
                    dead_zone=40,
                    focus_active_speaker=True,
                    active_speaker_mar=0.03,
                    active_speaker_score_diff=1.5,
                    active_speaker_decay=2.0,
                    camera_transition="hard_cut",
                    min_cut_hold_seconds=1.0,
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )

            # Frames 0..9 locked on Left (frames 2..9 held by 10-frame cooldown despite Right talking)
            for idx in range(10):
                self.assertEqual(seen_bboxes[idx], left_face, f"Frame {idx} should stay on Left")
            # Frame 10..11 hard-cut to Right when cooldown expires
            self.assertEqual(seen_bboxes[10], right_face)
            self.assertEqual(seen_bboxes[11], right_face)
            # Frames 12..16 silent -> stays locked on Right even though Left has larger area
            for idx in range(12, total_frames):
                self.assertEqual(seen_bboxes[idx], right_face, f"Frame {idx} should hold Right during silence")

    def test_focus_active_speaker_insightface_cuts_cooldown_and_silence_lock(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 10.0, "avg_fps": 10.0}
            total_frames = 17
            frames = [_make_frame_obj() for _ in range(total_frames)]
            cap = _make_cap(fps=10.0, frames=frames)

            left_bbox = [100, 200, 200, 300]       # 100x100, center (150, 250)
            right_bbox = [800, 200, 920, 320]      # 120x120, center (860, 260)
            left_bigger_bbox = [90, 190, 230, 330] # 140x140, center (160, 260)

            detect_seq = []
            for idx in range(total_frames):
                if idx >= 12:
                    l_mar, r_mar = 0.0, 0.0
                    lb = left_bigger_bbox
                elif idx <= 1:
                    l_mar, r_mar = 0.12, 0.0
                    lb = left_bbox
                else:
                    l_mar, r_mar = 0.0, 0.12
                    lb = left_bbox

                detect_seq.append([
                    {
                        "bbox": lb,
                        "det_score": 0.95,
                        "landmark_3d_68": _make_insightface_landmarks_68(150, 250, l_mar),
                    },
                    {
                        "bbox": right_bbox,
                        "det_score": 0.95,
                        "landmark_3d_68": _make_insightface_landmarks_68(860, 260, r_mar),
                    },
                ])

            seen_bboxes = []
            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video, "detect_faces_insightface", side_effect=detect_seq), \
                 patch.object(edit_video, "crop_and_resize_insightface", side_effect=lambda _f, b: seen_bboxes.append(list(b)) or object()), \
                 patch.object(edit_video, "finalize_video"):
                edit_video.generate_short_insightface(
                    in_file, out_file, 0, str(proj), str(final_dir),
                    face_mode="1",
                    detection_period=0.1,
                    dead_zone=40,
                    focus_active_speaker=True,
                    active_speaker_mar=0.03,
                    active_speaker_score_diff=1.5,
                    active_speaker_decay=2.0,
                    camera_transition="hard_cut",
                    min_cut_hold_seconds=1.0,
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )

            for idx in range(10):
                self.assertEqual(seen_bboxes[idx], left_bbox, f"Frame {idx} should stay on Left")
            self.assertEqual(seen_bboxes[10], right_bbox)
            self.assertEqual(seen_bboxes[11], right_bbox)
            for idx in range(12, total_frames):
                self.assertEqual(seen_bboxes[idx], right_bbox, f"Frame {idx} should hold Right during silence")

    def test_edit_forwards_camera_transition_and_speaker_params(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            cuts = proj / "cuts"
            cuts.mkdir()
            (cuts / "000_90_Test_original_scale.mp4").write_bytes(b"fake")

            with patch.object(edit_video, "INSIGHTFACE_AVAILABLE", True), \
                 patch.object(edit_video, "init_insightface"), \
                 patch.object(edit_video, "_probe_media_timing", return_value={"has_audio": False, "r_fps": 30.0, "avg_fps": 30.0}), \
                 patch.object(edit_video, "generate_short_insightface", return_value="1") as mock_if:
                edit_video.edit(
                    project_folder=str(proj),
                    face_model="insightface",
                    face_mode="1",
                    dead_zone=55,
                    focus_active_speaker=True,
                    active_speaker_mar=0.04,
                    active_speaker_score_diff=2.0,
                    active_speaker_decay=1.5,
                    camera_transition="hard_cut",
                )
            self.assertEqual(mock_if.call_count, 1)
            self.assertEqual(mock_if.call_args.kwargs["camera_transition"], "hard_cut")
            self.assertEqual(mock_if.call_args.kwargs["dead_zone"], 55)
            self.assertTrue(mock_if.call_args.kwargs["focus_active_speaker"])

            with patch.object(edit_video, "INSIGHTFACE_AVAILABLE", False), \
                 patch.object(edit_video, "_probe_media_timing", return_value={"has_audio": False, "r_fps": 30.0, "avg_fps": 30.0}), \
                 patch.object(edit_video, "generate_short_mediapipe") as mock_mp:
                edit_video.edit(
                    project_folder=str(proj),
                    face_model="mediapipe",
                    face_mode="1",
                    dead_zone=55,
                    focus_active_speaker=True,
                    active_speaker_mar=0.04,
                    active_speaker_score_diff=2.0,
                    active_speaker_decay=1.5,
                    camera_transition="hard_cut",
                )
            self.assertEqual(mock_mp.call_count, 1)
            self.assertEqual(mock_mp.call_args.kwargs["camera_transition"], "hard_cut")
            self.assertEqual(mock_mp.call_args.kwargs["dead_zone"], 55)
            self.assertTrue(mock_mp.call_args.kwargs["focus_active_speaker"])
            self.assertEqual(mock_mp.call_args.kwargs["active_speaker_mar"], 0.04)
            self.assertEqual(mock_mp.call_args.kwargs["active_speaker_score_diff"], 2.0)
            self.assertEqual(mock_mp.call_args.kwargs["active_speaker_decay"], 1.5)

    def test_job_run_request_to_cli_args_hard_cut_flags(self):
        added_stubs = {}
        try:
            import pydantic  # noqa: F401
        except ImportError:
            pydantic_stub = types.ModuleType("pydantic")

            class _BaseModel:
                def __init__(self, **kwargs):
                    for cls in reversed(type(self).__mro__):
                        for k, v in cls.__dict__.items():
                            if k.startswith("_") or callable(v) or isinstance(v, property):
                                continue
                            if isinstance(v, _FieldDefault):
                                setattr(self, k, v.make())
                            else:
                                setattr(self, k, v)
                        for k in getattr(cls, "__annotations__", {}):
                            if not hasattr(self, k) and k in cls.__dict__:
                                setattr(self, k, cls.__dict__[k])
                            elif k == "_temp_files":
                                setattr(self, k, [])
                    for k, v in kwargs.items():
                        setattr(self, k, v)

            class _FieldDefault:
                def __init__(self, default=None, default_factory=None):
                    self.default = default
                    self.default_factory = default_factory

                def make(self):
                    return self.default_factory() if self.default_factory else self.default

            pydantic_stub.BaseModel = _BaseModel
            pydantic_stub.Field = lambda default=None, **kw: _FieldDefault(default=default)
            pydantic_stub.PrivateAttr = lambda default_factory=list, **kw: _FieldDefault(default_factory=default_factory)
            added_stubs["pydantic"] = pydantic_stub

        try:
            import fastapi  # noqa: F401
        except ImportError:
            fastapi_stub = types.ModuleType("fastapi")
            fastapi_stub.HTTPException = Exception
            fastapi_stub.status = types.SimpleNamespace(HTTP_400_BAD_REQUEST=400, HTTP_403_FORBIDDEN=403, HTTP_404_NOT_FOUND=404)
            added_stubs["fastapi"] = fastapi_stub

        gs_stub = types.ModuleType("scripts.gaming_split")
        gs_stub.is_vertical_video = lambda *_a, **_kw: False
        added_stubs["scripts.gaming_split"] = gs_stub

        with patch.dict(sys.modules, added_stubs):
            if "scripts" in sys.modules:
                setattr(sys.modules["scripts"], "gaming_split", gs_stub)
            pre_keys = set(sys.modules.keys())
            try:
                sys.modules.pop("webui.backend.schemas.jobs", None)
                jobs_schema_mod = importlib.import_module("webui.backend.schemas.jobs")
                req = jobs_schema_mod.JobRunRequest(
                    input_source="existing",
                    project_path="/tmp/demo",
                    face_dead_zone="40",
                    focus_active_speaker=True,
                    camera_transition="hard_cut",
                )
                cli = req.to_cli_args(python_exec="python3", script_path="main_improved.py")
                self.assertIn("--camera-transition", cli)
                self.assertEqual(cli[cli.index("--camera-transition") + 1], "hard_cut")
                self.assertIn("--face-dead-zone", cli)
                self.assertEqual(cli[cli.index("--face-dead-zone") + 1], "40")
                self.assertIn("--focus-active-speaker", cli)
            finally:
                for k in list(sys.modules.keys()):
                    if k not in pre_keys and (k == "webui" or k.startswith("webui.")):
                        sys.modules.pop(k, None)

    def test_mcp_render_clips_schema_and_handler_forwards_camera_params(self):
        from viralcutter_mcp.catalog import build_registry
        from viralcutter_mcp.services import jobs, segments

        reg = build_registry()
        props = reg.tools["render_clips"].input_schema["properties"]
        self.assertEqual(props["camera_transition"], {"type": "string", "enum": ["smooth", "hard_cut"]})
        self.assertEqual(props["face_dead_zone"], {"type": ["string", "number"]})
        self.assertEqual(props["focus_active_speaker"], {"type": "boolean"})
        self.assertEqual(props["active_speaker_mar"], {"type": "number", "minimum": 0, "maximum": 1})
        self.assertEqual(props["active_speaker_score_diff"], {"type": "number", "minimum": 0})

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            proj = tmp_path / "mcp_cam_proj"
            proj.mkdir(parents=True, exist_ok=True)
            (proj / "input.mp4").write_bytes(b"fake")
            (proj / "input.json").write_text(json.dumps({"language": "en", "segments": []}), encoding="utf-8")

            started_requests = []

            class _FakeJob:
                def to_status_response(self):
                    m = MagicMock()
                    m.model_dump.return_value = {"job_id": "job_hc", "status": "queued"}
                    return m

            class _FakeRequest:
                def __init__(self, **kwargs):
                    started_requests.append(kwargs)

            fake_jm = MagicMock()
            fake_jm.start_job.return_value = _FakeJob()
            fake_jm_mod = types.ModuleType("webui.backend.core.job_manager")
            fake_jm_mod.job_manager = fake_jm
            fake_req_mod = types.ModuleType("webui.backend.schemas.jobs")
            fake_req_mod.JobRunRequest = _FakeRequest

            with patch.dict(os.environ, {"VIRALCUTTER_OUTPUT_DIR": str(tmp_path)}), \
                 patch.dict(sys.modules, {
                     "webui.backend.core.job_manager": fake_jm_mod,
                     "webui.backend.schemas.jobs": fake_req_mod,
                 }):
                segments.save_viral_segments("mcp_cam_proj", [{"title": "Clip 1", "start_time": 0, "end_time": 10}])

                jobs.render_clips(
                    project_name="mcp_cam_proj",
                    face_mode="1",
                    face_dead_zone=40,
                    focus_active_speaker=True,
                    camera_transition="hard_cut",
                    active_speaker_mar=0.04,
                    active_speaker_score_diff=2.0,
                )
                req_kwargs = started_requests[-1]
                self.assertEqual(req_kwargs["face_dead_zone"], "40")
                self.assertIs(req_kwargs["focus_active_speaker"], True)
                self.assertEqual(req_kwargs["camera_transition"], "hard_cut")
                self.assertEqual(req_kwargs["active_speaker_mar"], 0.04)
                self.assertEqual(req_kwargs["active_speaker_score_diff"], 2.0)

                jobs.render_clips(project_name="mcp_cam_proj")
                default_kwargs = started_requests[-1]
                for opt in (
                    "face_dead_zone",
                    "focus_active_speaker",
                    "camera_transition",
                    "active_speaker_mar",
                    "active_speaker_score_diff",
                ):
                    self.assertNotIn(opt, default_kwargs)

    def test_dead_zone_exact_boundary_zero_negative_and_auto_fallback(self):
        prev = [(100, 100, 80, 80)]
        exact_boundary = [(140, 100, 80, 80)]  # center moved exactly 40.0 px
        over_boundary = [(141, 100, 80, 80)]   # center moved 41.0 px

        out_exact, stable_exact = edit_video._apply_dead_zone(
            exact_boundary, prev, edit_video.get_center_rect, 40.0
        )
        self.assertTrue(stable_exact)
        self.assertEqual(out_exact, prev)

        out_over, stable_over = edit_video._apply_dead_zone(
            over_boundary, prev, edit_video.get_center_rect, 40.0
        )
        self.assertFalse(stable_over)
        self.assertEqual(out_over, over_boundary)

        # dead_zone=0 holds identical center and moves on 1px change
        out_zero_same, stable_zero_same = edit_video._apply_dead_zone(
            list(prev), prev, edit_video.get_center_rect, 0.0
        )
        self.assertTrue(stable_zero_same)
        self.assertEqual(out_zero_same, prev)

        out_zero_1px, stable_zero_1px = edit_video._apply_dead_zone(
            [(101, 100, 80, 80)], prev, edit_video.get_center_rect, 0.0
        )
        self.assertFalse(stable_zero_1px)
        self.assertEqual(out_zero_1px, [(101, 100, 80, 80)])

        # Negative dead_zone disables stabilization
        out_neg, stable_neg = edit_video._apply_dead_zone(
            exact_boundary, prev, edit_video.get_center_rect, -5.0
        )
        self.assertFalse(stable_neg)
        self.assertEqual(out_neg, exact_boundary)

        # dead_zone="auto" falls back to 40.0 px in generate_short_mediapipe
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 10.0, "avg_fps": 10.0}
            cap = _make_cap(fps=10.0, frames=[_make_frame_obj() for _ in range(3)])
            detect_seq = [
                [(100, 100, 80, 80)],
                [(130, 100, 80, 80)],  # +30 px <= 40.0 default -> held
                [(150, 100, 80, 80)],  # +50 px > 40.0 default -> hard cut
            ]
            seen = []
            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video, "detect_face_or_body_two_faces", side_effect=detect_seq), \
                 patch.object(edit_video, "crop_and_resize_single_face", side_effect=lambda _f, b: seen.append(tuple(b)) or object()), \
                 patch.object(edit_video, "finalize_video"):
                edit_video.generate_short_mediapipe(
                    in_file, out_file, 0, "1", str(proj), str(final_dir),
                    MagicMock(), MagicMock(), MagicMock(),
                    detection_period=0.1,
                    dead_zone="auto",
                    camera_transition="hard_cut",
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )
            self.assertEqual(seen, [(100, 100, 80, 80), (100, 100, 80, 80), (150, 100, 80, 80)])

    def test_mediapipe_smooth_interpolates_and_two_face_dead_zone(self):
        # 1) MediaPipe smooth mode interpolates frames (unlike hard_cut)
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 4.0, "avg_fps": 4.0}
            cap = _make_cap(fps=4.0, frames=[_make_frame_obj() for _ in range(5)])
            detect_seq = [
                [(100, 100, 80, 80)],
                [(500, 100, 80, 80)],
                [(500, 100, 80, 80)],
                [(500, 100, 80, 80)],
                [(500, 100, 80, 80)],
            ]
            seen = []
            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video, "detect_face_or_body_two_faces", side_effect=detect_seq), \
                 patch.object(edit_video, "crop_and_resize_single_face", side_effect=lambda _f, b: seen.append(tuple(b)) or object()), \
                 patch.object(edit_video, "finalize_video"):
                edit_video.generate_short_mediapipe(
                    in_file, out_file, 0, "1", str(proj), str(final_dir),
                    MagicMock(), MagicMock(), MagicMock(),
                    detection_period=0.25,
                    dead_zone=40,
                    camera_transition="smooth",
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )
            self.assertTrue(any(100 < b[0] < 500 for b in seen))

        # 2) Two-face mode holds both faces when both stay <= dead_zone, moves when either exceeds
        prev_two = [(100, 100, 80, 80), (700, 100, 80, 80)]
        both_within = [(120, 110, 80, 80), (720, 90, 80, 80)]
        one_over = [(120, 110, 80, 80), (760, 100, 80, 80)]
        out_hold, stable_hold = edit_video._apply_dead_zone(
            both_within, prev_two, edit_video.get_center_rect, 40.0
        )
        self.assertTrue(stable_hold)
        self.assertEqual(out_hold, prev_two)

        out_move, stable_move = edit_video._apply_dead_zone(
            one_over, prev_two, edit_video.get_center_rect, 40.0
        )
        self.assertFalse(stable_move)
        self.assertEqual(out_move, one_over)

    def test_same_speaker_recenters_during_cooldown_and_mesh_error_fallback(self):
        # 1) Same dominant speaker moving > dead_zone during cooldown is NOT blocked by cooldown
        left_moved = {"bbox": (220, 200, 100, 100), "center": (270.0, 250.0), "area": 10000, "activity_score": 6.0}
        right_quiet = {"bbox": (800, 200, 120, 120), "center": (860.0, 260.0), "area": 14400, "activity_score": 0.0}
        selected, new_cut_frame = edit_video._select_active_speaker_candidate(
            [left_moved, right_quiet],
            last_detected_faces=[(100, 200, 100, 100)],  # previous center (150, 250)
            center_func=edit_video.get_center_rect,
            active_speaker_score_diff=1.5,
            dead_zone=40.0,
            camera_transition="hard_cut",
            frame_index=3,
            last_cut_frame=0,
            fps=10.0,
        )
        self.assertIs(selected, left_moved)
        self.assertEqual(new_cut_frame, 0)

        # 2) Zero horizontal mouth width in MAR returns 0.0 safely
        degenerate_lm = _make_mediapipe_face_landmarks(150, 250, 0.2)
        degenerate_lm.landmark[78].x = degenerate_lm.landmark[308].x
        self.assertEqual(edit_video._calculate_mediapipe_mar(degenerate_lm, 1920, 1080), 0.0)

        # 3) face_mesh.process exception degrades gracefully during active-speaker tracking
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 10.0, "avg_fps": 10.0}
            cap = _make_cap(fps=10.0, frames=[_make_frame_obj(), _make_frame_obj()])
            left_face = (100, 200, 100, 100)
            right_face = (800, 200, 120, 120)
            face_mesh = MagicMock()
            face_mesh.process.side_effect = RuntimeError("mesh failure")
            seen = []
            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video.cv2, "cvtColor", side_effect=lambda f, _c: f), \
                 patch.object(edit_video, "detect_face_or_body_two_faces", side_effect=[[left_face, right_face], [left_face, right_face]]), \
                 patch.object(edit_video, "crop_and_resize_single_face", side_effect=lambda _f, b: seen.append(tuple(b)) or object()), \
                 patch.object(edit_video, "finalize_video"):
                edit_video.generate_short_mediapipe(
                    in_file, out_file, 0, "1", str(proj), str(final_dir),
                    MagicMock(), face_mesh, MagicMock(),
                    detection_period=0.1,
                    dead_zone=40,
                    focus_active_speaker=True,
                    camera_transition="hard_cut",
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )
            self.assertEqual(seen, [right_face, right_face])

    def test_job_run_request_defaults_and_main_improved_cli_choices(self):
        added_stubs = {}
        try:
            import pydantic  # noqa: F401
        except ImportError:
            pydantic_stub = types.ModuleType("pydantic")

            class _BaseModel:
                def __init__(self, **kwargs):
                    for cls in reversed(type(self).__mro__):
                        for k, v in cls.__dict__.items():
                            if k.startswith("_") or callable(v) or isinstance(v, property):
                                continue
                            if isinstance(v, _FieldDefault):
                                setattr(self, k, v.make())
                            else:
                                setattr(self, k, v)
                        for k in getattr(cls, "__annotations__", {}):
                            if not hasattr(self, k) and k in cls.__dict__:
                                setattr(self, k, cls.__dict__[k])
                            elif k == "_temp_files":
                                setattr(self, k, [])
                    for k, v in kwargs.items():
                        setattr(self, k, v)

            class _FieldDefault:
                def __init__(self, default=None, default_factory=None):
                    self.default = default
                    self.default_factory = default_factory

                def make(self):
                    return self.default_factory() if self.default_factory else self.default

            pydantic_stub.BaseModel = _BaseModel
            pydantic_stub.Field = lambda default=None, **kw: _FieldDefault(default=default)
            pydantic_stub.PrivateAttr = lambda default_factory=list, **kw: _FieldDefault(default_factory=default_factory)
            added_stubs["pydantic"] = pydantic_stub

        try:
            import fastapi  # noqa: F401
        except ImportError:
            fastapi_stub = types.ModuleType("fastapi")
            fastapi_stub.HTTPException = Exception
            fastapi_stub.status = types.SimpleNamespace(HTTP_400_BAD_REQUEST=400, HTTP_403_FORBIDDEN=403, HTTP_404_NOT_FOUND=404)
            added_stubs["fastapi"] = fastapi_stub

        gs_stub = types.ModuleType("scripts.gaming_split")
        gs_stub.is_vertical_video = lambda *_a, **_kw: False
        added_stubs["scripts.gaming_split"] = gs_stub

        with patch.dict(sys.modules, added_stubs):
            if "scripts" in sys.modules:
                setattr(sys.modules["scripts"], "gaming_split", gs_stub)
            pre_keys = set(sys.modules.keys())
            try:
                sys.modules.pop("webui.backend.schemas.jobs", None)
                jobs_schema_mod = importlib.import_module("webui.backend.schemas.jobs")
                req_default = jobs_schema_mod.JobRunRequest(
                    input_source="existing",
                    project_path="/tmp/demo",
                )
                self.assertEqual(req_default.camera_transition, "smooth")
                cli_default = req_default.to_cli_args(python_exec="python3", script_path="main_improved.py")
                self.assertIn("--camera-transition", cli_default)
                self.assertEqual(cli_default[cli_default.index("--camera-transition") + 1], "smooth")
                self.assertNotIn("--focus-active-speaker", cli_default)
            finally:
                for k in list(sys.modules.keys()):
                    if k not in pre_keys and (k == "webui" or k.startswith("webui.")):
                        sys.modules.pop(k, None)

        # Verify main_improved.build_parser() camera-transition choices & defaults
        main_stubs = {}
        for mod_name in (
            "scripts.audio_utils",
            "scripts.transcribe_video",
            "scripts.create_viral_segments",
            "scripts.cut_segments",
            "scripts.burn_subtitles",
            "scripts.subtitle_fonts",
            "scripts.watermark",
            "scripts.save_json",
            "scripts.organize_output",
            "scripts.translate_json",
            "scripts.smart_clipping",
            "scripts.gaming_scorer",
            "scripts.gaming_facecam_detector",
            "scripts.gaming_split",
            "scripts.edit_video",
            "scripts.broll_renderer",
            "i18n",
            "i18n.i18n",
        ):
            if mod_name == "i18n":
                main_stubs[mod_name] = types.ModuleType("i18n")
            elif mod_name == "i18n.i18n":
                m = types.ModuleType("i18n.i18n")
                m.I18nAuto = lambda: (lambda s: s)
                main_stubs[mod_name] = m
            else:
                m = MagicMock()
                m.__name__ = mod_name
                main_stubs[mod_name] = m
        main_stubs["scripts.subtitle_fonts"].DEFAULT_FONT_ID = "montserrat_extrabold"
        main_stubs["scripts.subtitle_fonts"].resolve_font.return_value = {"id": "montserrat_extrabold"}

        scripts_pkg = sys.modules.get("scripts")
        saved_script_attrs = {}
        if scripts_pkg is not None:
            for mod_name, m in main_stubs.items():
                if mod_name.startswith("scripts."):
                    attr = mod_name.split(".", 1)[1]
                    saved_script_attrs[attr] = getattr(scripts_pkg, attr, None)
                    setattr(scripts_pkg, attr, m)

        pre_main = sys.modules.get("main_improved")
        try:
            with patch.dict(sys.modules, main_stubs):
                sys.modules.pop("main_improved", None)
                main_mod = importlib.import_module("main_improved")
                parser = main_mod.build_parser()
                self.assertEqual(parser.parse_args([]).camera_transition, "smooth")
                self.assertEqual(parser.parse_args(["--camera-transition", "hard_cut"]).camera_transition, "hard_cut")
                with self.assertRaises(SystemExit):
                    parser.parse_args(["--camera-transition", "invalid_mode"])
        finally:
            if pre_main is None:
                sys.modules.pop("main_improved", None)
            else:
                sys.modules["main_improved"] = pre_main
            if scripts_pkg is not None:
                for attr, prev_val in saved_script_attrs.items():
                    if prev_val is None:
                        delattr(scripts_pkg, attr)
                    else:
                        setattr(scripts_pkg, attr, prev_val)

    def test_mediapipe_auto_mode_focus_active_speaker_cuts_to_speaker(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 10.0, "avg_fps": 10.0}
            total_frames = 12
            frames = [_make_frame_obj() for _ in range(total_frames)]
            cap = _make_cap(fps=10.0, frames=frames)

            left_face = (100, 200, 100, 100)   # center (150, 250)
            right_face = (800, 200, 120, 120)  # center (860, 260)

            detect_seq = []
            mesh_seq = []
            for idx in range(total_frames):
                detect_seq.append([left_face, right_face])
                if idx <= 3:
                    # Left talking (scores: 1.0, 2.5, 4.0, 5.5), Right silent (0.0)
                    l_mar, r_mar = 0.12, 0.0
                elif idx <= 7:
                    # Both talking -> Left leads (7.0..11.5) vs Right (1.0..5.5)
                    l_mar, r_mar = 0.12, 0.12
                else:
                    # Left stops, Right continues -> frame 9 hits dual > 4.0 split, frame 10+ cuts to Right
                    l_mar, r_mar = 0.0, 0.12

                mesh_seq.append(
                    types.SimpleNamespace(
                        multi_face_landmarks=[
                            _make_mediapipe_face_landmarks(150, 250, l_mar),
                            _make_mediapipe_face_landmarks(860, 260, r_mar),
                        ]
                    )
                )

            face_mesh = MagicMock()
            face_mesh.process.side_effect = mesh_seq
            crop_events = []

            def _capture_single(_frame, bbox):
                crop_events.append(("single", tuple(bbox)))
                return object()

            def _capture_two(_frame, bboxes):
                crop_events.append(("two", [tuple(b) for b in bboxes]))
                return object()

            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video.cv2, "cvtColor", side_effect=lambda f, _c: f), \
                 patch.object(edit_video, "detect_face_or_body_two_faces", side_effect=detect_seq), \
                 patch.object(edit_video, "crop_and_resize_single_face", side_effect=_capture_single), \
                 patch.object(edit_video, "crop_and_resize_two_faces", side_effect=_capture_two), \
                 patch.object(edit_video, "finalize_video"):
                edit_video.generate_short_mediapipe(
                    in_file, out_file, 0, "auto", str(proj), str(final_dir),
                    MagicMock(), face_mesh, MagicMock(),
                    detection_period=0.1,
                    dead_zone=40,
                    focus_active_speaker=True,
                    active_speaker_mar=0.03,
                    active_speaker_score_diff=1.5,
                    active_speaker_decay=2.0,
                    camera_transition="hard_cut",
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )

            # Frame 0: diff 1.0 <= 1.5 -> 2-face split
            self.assertEqual(crop_events[0][0], "two")
            # Frames 1..8: Left is dominant speaker -> single-face crop focused on Left
            for idx in range(1, 9):
                self.assertEqual(crop_events[idx], ("single", left_face), f"Frame {idx} should focus Left")
            # Frame 9: both scores > 4.0 and diff 1.0 <= 1.5 -> dual active speakers split mode
            self.assertEqual(crop_events[9][0], "two")
            # Frames 10..11: Right is dominant speaker -> single-face crop focused on Right
            for idx in range(10, 12):
                self.assertEqual(crop_events[idx], ("single", right_face), f"Frame {idx} should focus Right")

    def test_min_cut_hold_seconds_3s_enforced_in_hard_cut_and_cli_mcp(self):
        # a) min_cut_hold_seconds=3.0 holds speaker switch for full 3.0s (30 frames at 10fps)
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 10.0, "avg_fps": 10.0}
            total_frames = 32
            frames = [_make_frame_obj() for _ in range(total_frames)]
            cap = _make_cap(fps=10.0, frames=frames)

            left_face = (100, 200, 100, 100)
            right_face = (800, 200, 120, 120)
            detect_seq = [[left_face, right_face] for _ in range(total_frames)]
            mesh_seq = [
                types.SimpleNamespace(
                    multi_face_landmarks=[
                        _make_mediapipe_face_landmarks(150, 250, 0.12 if idx <= 1 else 0.0),
                        _make_mediapipe_face_landmarks(860, 260, 0.0 if idx <= 1 else 0.12),
                    ]
                )
                for idx in range(total_frames)
            ]
            face_mesh = MagicMock()
            face_mesh.process.side_effect = mesh_seq
            seen = []

            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video.cv2, "cvtColor", side_effect=lambda f, _c: f), \
                 patch.object(edit_video, "detect_face_or_body_two_faces", side_effect=detect_seq), \
                 patch.object(edit_video, "crop_and_resize_single_face", side_effect=lambda _f, b: seen.append(tuple(b)) or object()), \
                 patch.object(edit_video, "finalize_video"):
                edit_video.generate_short_mediapipe(
                    in_file, out_file, 0, "1", str(proj), str(final_dir),
                    MagicMock(), face_mesh, MagicMock(),
                    detection_period=0.1,
                    dead_zone=40,
                    focus_active_speaker=True,
                    active_speaker_mar=0.03,
                    active_speaker_score_diff=1.5,
                    active_speaker_decay=2.0,
                    camera_transition="hard_cut",
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )

            # Frame 0 locks Left; frames 1..29 (< 30 frames = 3.0s) stay on Left; frame 30 cuts to Right
            for idx in range(30):
                self.assertEqual(seen[idx], left_face, f"Frame {idx} must stay held on Left during 3.0s hold")
            self.assertEqual(seen[30], right_face)
            self.assertEqual(seen[31], right_face)

        # e) JobRunRequest.to_cli_args emits --min-cut-hold and MCP render_clips accepts min_cut_hold_seconds
        added_stubs = {}
        try:
            import pydantic  # noqa: F401
        except ImportError:
            pydantic_stub = types.ModuleType("pydantic")

            class _BaseModel:
                def __init__(self, **kwargs):
                    for cls in reversed(type(self).__mro__):
                        for k, v in cls.__dict__.items():
                            if k.startswith("_") or callable(v) or isinstance(v, property):
                                continue
                            setattr(self, k, v.make() if hasattr(v, "make") else v)
                        for k in getattr(cls, "__annotations__", {}):
                            if not hasattr(self, k) and k in cls.__dict__:
                                setattr(self, k, cls.__dict__[k])
                            elif k == "_temp_files":
                                setattr(self, k, [])
                    for k, v in kwargs.items():
                        setattr(self, k, v)

            class _FieldDefault:
                def __init__(self, default=None, default_factory=None):
                    self.default = default
                    self.default_factory = default_factory

                def make(self):
                    return self.default_factory() if self.default_factory else self.default

            pydantic_stub.BaseModel = _BaseModel
            pydantic_stub.Field = lambda default=None, **kw: _FieldDefault(default=default)
            pydantic_stub.PrivateAttr = lambda default_factory=list, **kw: _FieldDefault(default_factory=default_factory)
            added_stubs["pydantic"] = pydantic_stub

        try:
            import fastapi  # noqa: F401
        except ImportError:
            fastapi_stub = types.ModuleType("fastapi")
            fastapi_stub.HTTPException = Exception
            fastapi_stub.status = types.SimpleNamespace(HTTP_400_BAD_REQUEST=400, HTTP_403_FORBIDDEN=403, HTTP_404_NOT_FOUND=404)
            added_stubs["fastapi"] = fastapi_stub

        gs_stub = types.ModuleType("scripts.gaming_split")
        gs_stub.is_vertical_video = lambda *_a, **_kw: False
        added_stubs["scripts.gaming_split"] = gs_stub

        with patch.dict(sys.modules, added_stubs):
            if "scripts" in sys.modules:
                setattr(sys.modules["scripts"], "gaming_split", gs_stub)
            pre_keys = set(sys.modules.keys())
            try:
                sys.modules.pop("webui.backend.schemas.jobs", None)
                jobs_schema_mod = importlib.import_module("webui.backend.schemas.jobs")
                req = jobs_schema_mod.JobRunRequest(
                    input_source="existing",
                    project_path="/tmp/demo",
                    camera_transition="hard_cut",
                    min_cut_hold_seconds=4.5,
                )
                cli = req.to_cli_args(python_exec="python3", script_path="main_improved.py")
                self.assertIn("--min-cut-hold", cli)
                self.assertEqual(cli[cli.index("--min-cut-hold") + 1], "4.5")
            finally:
                for k in list(sys.modules.keys()):
                    if k not in pre_keys and (k == "webui" or k.startswith("webui.")):
                        sys.modules.pop(k, None)

        from viralcutter_mcp.catalog import build_registry
        from viralcutter_mcp.services import jobs, segments

        reg = build_registry()
        props = reg.tools["render_clips"].input_schema["properties"]
        self.assertEqual(props["min_cut_hold_seconds"], {"type": "number", "minimum": 0})

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            proj = tmp_path / "mcp_hold_proj"
            proj.mkdir(parents=True, exist_ok=True)
            (proj / "input.mp4").write_bytes(b"fake")
            (proj / "input.json").write_text(json.dumps({"language": "en", "segments": []}), encoding="utf-8")
            started_requests = []

            class _FakeJob:
                def to_status_response(self):
                    m = MagicMock()
                    m.model_dump.return_value = {"job_id": "job_hold", "status": "queued"}
                    return m

            class _FakeRequest:
                def __init__(self, **kwargs):
                    started_requests.append(kwargs)

            fake_jm = MagicMock()
            fake_jm.start_job.return_value = _FakeJob()
            fake_jm_mod = types.ModuleType("webui.backend.core.job_manager")
            fake_jm_mod.job_manager = fake_jm
            fake_req_mod = types.ModuleType("webui.backend.schemas.jobs")
            fake_req_mod.JobRunRequest = _FakeRequest

            with patch.dict(os.environ, {"VIRALCUTTER_OUTPUT_DIR": str(tmp_path)}), \
                 patch.dict(sys.modules, {
                     "webui.backend.core.job_manager": fake_jm_mod,
                     "webui.backend.schemas.jobs": fake_req_mod,
                 }):
                segments.save_viral_segments("mcp_hold_proj", [{"title": "Clip 1", "start_time": 0, "end_time": 10}])
                jobs.render_clips(project_name="mcp_hold_proj", min_cut_hold_seconds=5.0)
                self.assertEqual(started_requests[-1]["min_cut_hold_seconds"], 5.0)
                jobs.render_clips(project_name="mcp_hold_proj")
                self.assertNotIn("min_cut_hold_seconds", started_requests[-1])

    def test_horizontal_only_dead_zone_ignores_vertical_dy_in_hard_cut(self):
        prev = [(100, 100, 80, 80)]
        # dx=20 <= 100, dy=400 > 100
        moved_vertical = [(120, 500, 80, 80)]

        out_horiz, stable_horiz = edit_video._apply_dead_zone(
            moved_vertical, prev, edit_video.get_center_rect, 100.0, horizontal_only=True
        )
        self.assertTrue(stable_horiz)
        self.assertEqual(out_horiz, prev)

        out_2d, stable_2d = edit_video._apply_dead_zone(
            moved_vertical, prev, edit_video.get_center_rect, 100.0, horizontal_only=False
        )
        self.assertFalse(stable_2d)
        self.assertEqual(out_2d, moved_vertical)

        # End-to-end single-face hard_cut in generate_short_mediapipe holds bbox across dy=400, dx=20
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 10.0, "avg_fps": 10.0}
            cap = _make_cap(fps=10.0, frames=[_make_frame_obj() for _ in range(3)])
            detect_seq = [
                [(100, 100, 80, 80)],
                [(120, 500, 80, 80)],  # dx=20 <= 100, dy=400 -> held in hard_cut!
                [(250, 500, 80, 80)],  # dx=150 > 100 -> cuts!
            ]
            seen = []
            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video, "detect_face_or_body_two_faces", side_effect=detect_seq), \
                 patch.object(edit_video, "crop_and_resize_single_face", side_effect=lambda _f, b: seen.append(tuple(b)) or object()), \
                 patch.object(edit_video, "finalize_video"):
                edit_video.generate_short_mediapipe(
                    in_file, out_file, 0, "1", str(proj), str(final_dir),
                    MagicMock(), MagicMock(), MagicMock(),
                    detection_period=0.1,
                    dead_zone=100,
                    camera_transition="hard_cut",
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )
            self.assertEqual(seen, [(100, 100, 80, 80), (100, 100, 80, 80), (250, 500, 80, 80)])

    def test_two_face_pose_fallback_disabled_in_hard_cut(self):
        from scripts import two_face

        frame = _make_frame_obj(1920, 1080)
        face_detection = MagicMock()
        face_detection.process.return_value = types.SimpleNamespace(detections=None)
        face_mesh = MagicMock()
        face_mesh.process.return_value = types.SimpleNamespace(multi_face_landmarks=None)
        pose = MagicMock()
        pose.process.return_value = types.SimpleNamespace(
            pose_landmarks=types.SimpleNamespace(
                landmark=[types.SimpleNamespace(x=0.2, y=0.2), types.SimpleNamespace(x=0.4, y=0.8)]
            )
        )

        with patch.object(two_face.cv2, "COLOR_BGR2RGB", getattr(two_face.cv2, "COLOR_BGR2RGB", 4), create=True), \
             patch.object(two_face.cv2, "cvtColor", side_effect=lambda f, _c: f, create=True):
            res_disabled = two_face.detect_face_or_body_two_faces(
                frame, face_detection, face_mesh, pose, allow_pose_fallback=False
            )
            self.assertIsNone(res_disabled)
            pose.process.assert_not_called()

            res_enabled = two_face.detect_face_or_body_two_faces(
                frame, face_detection, face_mesh, pose, allow_pose_fallback=True
            )
            self.assertIsNotNone(res_enabled)
            self.assertEqual(len(res_enabled), 1)
            pose.process.assert_called_once()

    def test_one_face_uses_lanczos4_for_upscale_and_area_for_downscale(self):
        from scripts import one_face

        lanczos = getattr(one_face.cv2, "INTER_LANCZOS4", 4)
        area = getattr(one_face.cv2, "INTER_AREA", 3)

        # Upscale: 1920x1080 source -> 9:16 crop is 607x1080 (< 1080x1920) -> INTER_LANCZOS4
        small_src = MagicMock()
        small_src.shape = (1080, 1920, 3)
        small_crop = MagicMock()
        small_crop.shape = (1080, 607, 3)
        small_src.__getitem__.return_value = small_crop

        with patch.object(one_face.cv2, "INTER_LANCZOS4", lanczos, create=True), \
             patch.object(one_face.cv2, "INTER_AREA", area, create=True), \
             patch.object(one_face.cv2, "resize", return_value=object(), create=True) as mock_resize:
            one_face.crop_and_resize_single_face(small_src, (500, 200, 100, 100))
            self.assertEqual(mock_resize.call_args.kwargs["interpolation"], lanczos)

            # Downscale: 4K 3840x2160 -> crop 1215x2160 -> INTER_AREA
            large_src = MagicMock()
            large_src.shape = (2160, 3840, 3)
            large_crop = MagicMock()
            large_crop.shape = (2160, 1215, 3)
            large_src.__getitem__.return_value = large_crop

            one_face.crop_and_resize_single_face(large_src, (500, 200, 100, 100))
            self.assertEqual(mock_resize.call_args.kwargs["interpolation"], area)

            # Exact 1080x1920 crop is not upscaling -> INTER_AREA
            exact_src = MagicMock()
            exact_src.shape = (1920, 1080, 3)
            exact_crop = MagicMock()
            exact_crop.shape = (1920, 1080, 3)
            exact_src.__getitem__.return_value = exact_crop

            one_face.crop_and_resize_single_face(exact_src, (200, 200, 100, 100))
            self.assertEqual(mock_resize.call_args.kwargs["interpolation"], area)
