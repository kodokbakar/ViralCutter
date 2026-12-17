import importlib
import importlib.util
import json
import subprocess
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
        np_stub.ndarray = type("ndarray", (), {})
        np_stub.array = lambda x, *a, **kw: x
        np_stub.linspace = lambda *a, **kw: []
        np_stub.sqrt = lambda x: x ** 0.5
        np_stub.array_equal = lambda a, b: a == b
        np_stub.linalg = types.SimpleNamespace(norm=lambda x: 1.0)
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
        cv2_stub.VideoWriter_fourcc = lambda *a: 0
        cv2_stub.VideoCapture = MagicMock()
        cv2_stub.VideoWriter = MagicMock()
        cv2_stub.CascadeClassifier = MagicMock()
        cv2_stub.cvtColor = MagicMock()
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


def _make_proc(payload=None, returncode=0, stdout=None):
    proc = MagicMock()
    proc.returncode = returncode
    if stdout is not None:
        proc.stdout = stdout
    elif payload is not None:
        proc.stdout = json.dumps(payload)
    else:
        proc.stdout = ""
    return proc


def _make_cap(fps=30.0, frames=None, width=1920, height=1080, opened=True):
    cap = MagicMock()
    cap.isOpened.return_value = opened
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
    reads = [(True, f) for f in frame_list] + [(False, None)]
    cap.read.side_effect = reads
    return cap


class TestEditVideoSync(unittest.TestCase):
    # --- Group 1: Rate / float parsing and _probe_media_timing ---

    def test_parse_rate_and_optional_float(self):
        self.assertIsNone(edit_video._parse_optional_float(None))
        self.assertIsNone(edit_video._parse_optional_float("N/A"))
        self.assertIsNone(edit_video._parse_optional_float("nan"))
        self.assertIsNone(edit_video._parse_optional_float(float("inf")))
        self.assertAlmostEqual(edit_video._parse_optional_float("1.25"), 1.25)

        self.assertAlmostEqual(edit_video._parse_rate("30000/1001"), 30000.0 / 1001.0, places=6)
        self.assertAlmostEqual(edit_video._parse_rate("29.97"), 29.97)
        self.assertIsNone(edit_video._parse_rate("0/0"))
        self.assertIsNone(edit_video._parse_rate("30/0"))
        self.assertIsNone(edit_video._parse_rate("-24"))
        self.assertIsNone(edit_video._parse_rate("N/A"))

    def test_probe_media_timing_parses_and_handles_failures(self):
        payload = {
            "streams": [
                {
                    "codec_type": "video",
                    "start_time": "0.120000",
                    "r_frame_rate": "30000/1001",
                    "avg_frame_rate": "30000/1001",
                    "nb_frames": "300",
                    "duration": "10.010000",
                },
                {
                    "codec_type": "audio",
                    "start_time": "0.000000",
                },
            ],
            "format": {"duration": "10.050000"},
        }
        with patch.object(edit_video.subprocess, "run", return_value=_make_proc(payload)):
            timing = edit_video._probe_media_timing("clip.mp4")

        self.assertIsNotNone(timing)
        self.assertAlmostEqual(timing["v_start"], 0.12)
        self.assertAlmostEqual(timing["a_start"], 0.0)
        self.assertTrue(timing["has_audio"])
        self.assertAlmostEqual(timing["r_fps"], 30000.0 / 1001.0, places=5)
        self.assertAlmostEqual(timing["avg_fps"], 30000.0 / 1001.0, places=5)
        self.assertEqual(timing["nb_frames"], 300)
        self.assertAlmostEqual(timing["v_duration"], 10.01)
        self.assertAlmostEqual(timing["duration"], 10.05)

        silent_payload = {
            "streams": [{"codec_type": "video", "start_time": "0.0", "r_frame_rate": "30/1", "avg_frame_rate": "30/1"}],
            "format": {"duration": "5.0"},
        }
        with patch.object(edit_video.subprocess, "run", return_value=_make_proc(silent_payload)):
            silent = edit_video._probe_media_timing("silent.mp4")
        self.assertFalse(silent["has_audio"])
        self.assertIsNone(silent["a_start"])

        with patch.object(edit_video.subprocess, "run", side_effect=FileNotFoundError("no ffprobe")):
            self.assertIsNone(edit_video._probe_media_timing("clip.mp4"))
        with patch.object(edit_video.subprocess, "run", return_value=_make_proc(returncode=1, stdout="")):
            self.assertIsNone(edit_video._probe_media_timing("clip.mp4"))
        with patch.object(edit_video.subprocess, "run", return_value=_make_proc(stdout="{bad json")):
            self.assertIsNone(edit_video._probe_media_timing("clip.mp4"))

    # --- Group 2: _is_vfr_video ---

    def test_is_vfr_video_detection_rules(self):
        self.assertFalse(edit_video._is_vfr_video(None))
        self.assertFalse(
            edit_video._is_vfr_video(
                {"r_fps": 30.0, "avg_fps": 30.0, "nb_frames": 300, "v_duration": 10.0}
            )
        )
        self.assertFalse(
            edit_video._is_vfr_video(
                {
                    "r_fps": edit_video._parse_rate("30000/1001"),
                    "avg_fps": 29.97,
                    "nb_frames": 298,
                    "v_duration": 10.0,
                }
            )
        )
        self.assertTrue(edit_video._is_vfr_video({"r_fps": None, "avg_fps": 30.0}))
        self.assertTrue(edit_video._is_vfr_video({"r_fps": 1000.0, "avg_fps": 29.9}))
        self.assertTrue(
            edit_video._is_vfr_video(
                {"r_fps": edit_video._parse_rate("90000/1"), "avg_fps": 30.0}
            )
        )
        self.assertTrue(edit_video._is_vfr_video({"r_fps": 30.0, "avg_fps": 27.5}))
        self.assertTrue(
            edit_video._is_vfr_video(
                {"r_fps": 30.0, "avg_fps": 30.0, "nb_frames": 240, "v_duration": 10.0}
            )
        )
        self.assertTrue(
            edit_video._is_vfr_video(
                {"r_fps": 30.0, "avg_fps": 30.0, "nb_frames": 280, "v_duration": None, "duration": 10.0}
            )
        )

    # --- Group 3: _choose_cfr_target_fps & _sanitize_fps ---

    def test_choose_cfr_target_fps_and_sanitize_fps(self):
        ntsc = 30000.0 / 1001.0
        self.assertAlmostEqual(
            edit_video._choose_cfr_target_fps({"r_fps": ntsc, "avg_fps": 29.5}),
            ntsc,
            places=5,
        )
        self.assertEqual(
            edit_video._choose_cfr_target_fps({"r_fps": 1000.0, "avg_fps": 29.7}),
            30.0,
        )
        self.assertEqual(
            edit_video._choose_cfr_target_fps({"r_fps": 1000.0, "avg_fps": 24.4}),
            24.0,
        )
        self.assertEqual(
            edit_video._choose_cfr_target_fps({"r_fps": None, "avg_fps": 18.5}),
            18.5,
        )
        self.assertEqual(
            edit_video._choose_cfr_target_fps({"r_fps": None, "avg_fps": 5.0}),
            10.0,
        )
        self.assertEqual(
            edit_video._choose_cfr_target_fps({"r_fps": None, "avg_fps": 90.0}),
            60.0,
        )
        self.assertEqual(edit_video._choose_cfr_target_fps(None), 30.0)

        self.assertEqual(edit_video._sanitize_fps(29.97), 29.97)
        self.assertEqual(edit_video._sanitize_fps(1000.0, {"avg_fps": 25.0, "r_fps": 30.0}), 25.0)
        self.assertEqual(edit_video._sanitize_fps(0.0, {"avg_fps": None, "r_fps": 24.0}), 24.0)
        self.assertEqual(edit_video._sanitize_fps(float("nan"), None), 30.0)

    # --- Group 4: _prepared_cfr_source normalization, NVENC fallback, cleanup ---

    def test_prepared_cfr_source_cfr_passthrough_and_vfr_normalization(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            final_dir = Path(tmpdir) / "final"
            input_file = str(Path(tmpdir) / "clip.mp4")

            cfr_timing = {
                "v_start": 0.0, "a_start": 0.0, "has_audio": True,
                "r_fps": 30.0, "avg_fps": 30.0, "nb_frames": 300, "v_duration": 10.0, "duration": 10.0,
            }
            with patch.object(edit_video, "_probe_media_timing", return_value=cfr_timing), \
                 patch.object(edit_video.subprocess, "run") as mock_run:
                with edit_video._prepared_cfr_source(input_file, 1, str(final_dir)) as (cap_path, timing):
                    self.assertEqual(cap_path, input_file)
                    self.assertEqual(timing, cfr_timing)
                mock_run.assert_not_called()

            vfr_timing = {
                "v_start": 0.0, "a_start": 0.5, "has_audio": True,
                "r_fps": 1000.0, "avg_fps": 29.8, "nb_frames": 300, "v_duration": 10.0, "duration": 10.0,
            }
            expected_cfr = final_dir / "temp_video_no_audio_2_cfr.mp4"
            seen_cmds = []

            def fake_run(cmd, *args, **kwargs):
                seen_cmds.append(cmd)
                if len(seen_cmds) == 1:
                    raise subprocess.CalledProcessError(1, cmd)
                expected_cfr.write_bytes(b"cfr normalized video")
                return _make_proc(returncode=0)

            with patch.object(edit_video, "_probe_media_timing", return_value=vfr_timing), \
                 patch.object(edit_video, "get_best_encoder", return_value=("h264_nvenc", "fast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=fake_run):
                with self.assertRaises(RuntimeError):
                    with edit_video._prepared_cfr_source(input_file, 2, str(final_dir)) as (cap_path, timing):
                        self.assertEqual(cap_path, str(expected_cfr))
                        self.assertEqual(timing, vfr_timing)
                        self.assertTrue(expected_cfr.exists())
                        raise RuntimeError("boom inside block")

            self.assertFalse(expected_cfr.exists())
            self.assertEqual(len(seen_cmds), 2)
            self.assertIn("h264_nvenc", seen_cmds[0])
            self.assertIn("libx264", seen_cmds[1])
            self.assertIn("-an", seen_cmds[1])
            self.assertIn("setpts=PTS-STARTPTS,fps=30", seen_cmds[1])

    def test_prepared_cfr_source_full_ffmpeg_failure_falls_back_to_input_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            final_dir = Path(tmpdir) / "final"
            input_file = str(Path(tmpdir) / "clip.mp4")
            vfr_timing = {
                "v_start": 0.0, "a_start": 0.0, "has_audio": True,
                "r_fps": 1000.0, "avg_fps": 30.0, "nb_frames": 300, "v_duration": 10.0, "duration": 10.0,
            }
            expected_cfr = final_dir / "temp_video_no_audio_3_cfr.mp4"
            seen_cmds = []

            def fail_all(cmd, *args, **kwargs):
                seen_cmds.append(cmd)
                # Simulate partial 0-byte output on disk from failed second pass
                if len(seen_cmds) == 2:
                    expected_cfr.write_bytes(b"")
                raise subprocess.CalledProcessError(1, cmd)

            with patch.object(edit_video, "_probe_media_timing", return_value=vfr_timing), \
                 patch.object(edit_video, "get_best_encoder", return_value=("h264_nvenc", "fast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=fail_all):
                with edit_video._prepared_cfr_source(input_file, 3, str(final_dir)) as (cap_path, timing):
                    self.assertEqual(cap_path, input_file)
                    self.assertEqual(timing, vfr_timing)

            self.assertEqual(len(seen_cmds), 2)
            self.assertIn("h264_nvenc", seen_cmds[0])
            self.assertIn("libx264", seen_cmds[1])
            self.assertFalse(expected_cfr.exists())

    # --- Group 5: finalize_video PTS alignment & audio modes ---

    def test_finalize_video_offsets_and_audio_modes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            cuts_dir = proj / "cuts"
            cuts_dir.mkdir()
            in_file = str(cuts_dir / "001_clip.mp4")

            # 5a: audio starts later than video (a_start=0.5, v_start=0.0)
            out_file = final_dir / "temp_video_no_audio_1.mp4"
            out_file.write_bytes(b"video")
            cmds = []
            with patch.object(edit_video, "get_best_encoder", return_value=("libx264", "ultrafast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=lambda c, **kw: cmds.append(c) or _make_proc()):
                edit_video.finalize_video(
                    in_file, str(out_file), 1, 30.0, str(proj), str(final_dir),
                    timing_info={"v_start": 0.0, "a_start": 0.5, "has_audio": True},
                )
            cmd = cmds[-1]
            self.assertNotIn("-r", cmd)
            self.assertNotIn("-itsoffset", cmd)
            self.assertIn("asetpts=PTS-STARTPTS+0.500000/TB,aresample=async=1:min_hard_comp=0.001:first_pts=0", cmd)
            self.assertFalse(out_file.exists())
            self.assertFalse((cuts_dir / "output-audio-1.aac").exists())

            # 5b: video starts later than audio (v_start=10.4, a_start=10.0)
            out_file.write_bytes(b"video")
            cmds.clear()
            with patch.object(edit_video, "get_best_encoder", return_value=("libx264", "ultrafast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=lambda c, **kw: cmds.append(c) or _make_proc()):
                edit_video.finalize_video(
                    in_file, str(out_file), 1, 30.0, str(proj), str(final_dir),
                    timing_info={"v_start": 10.4, "a_start": 10.0, "has_audio": True},
                )
            cmd = cmds[-1]
            itsoff_idx = cmd.index("-itsoffset")
            self.assertEqual(cmd[itsoff_idx + 1], "0.400000")
            self.assertEqual(cmd[itsoff_idx + 2], "-i")
            self.assertEqual(cmd[itsoff_idx + 3], str(out_file))
            self.assertIn("asetpts=PTS-STARTPTS,aresample=async=1:min_hard_comp=0.001:first_pts=0", cmd)

            # 5c: silent video (has_audio=False)
            out_file.write_bytes(b"video")
            cmds.clear()
            with patch.object(edit_video, "get_best_encoder", return_value=("libx264", "ultrafast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=lambda c, **kw: cmds.append(c) or _make_proc()):
                edit_video.finalize_video(
                    in_file, str(out_file), 1, 30.0, str(proj), str(final_dir),
                    timing_info={"v_start": 0.0, "a_start": None, "has_audio": False},
                )
            cmd = cmds[-1]
            self.assertIn("-an", cmd)
            self.assertNotIn(in_file, cmd)
            self.assertFalse(out_file.exists())

            # 5d: ffprobe unavailable (timing=None)
            out_file.write_bytes(b"video")
            cmds.clear()
            with patch.object(edit_video, "_probe_media_timing", return_value=None), \
                 patch.object(edit_video, "get_best_encoder", return_value=("libx264", "ultrafast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=lambda c, **kw: cmds.append(c) or _make_proc()):
                edit_video.finalize_video(
                    in_file, str(out_file), 1, 30.0, str(proj), str(final_dir),
                    timing_info=None,
                )
            cmd = cmds[-1]
            self.assertIn("1:a:0?", cmd)
            self.assertNotIn("-r", cmd)

            # 5e: equal non-zero PTS (v_start=4.0, a_start=4.0) applies zero offset
            out_file.write_bytes(b"video")
            cmds.clear()
            with patch.object(edit_video, "get_best_encoder", return_value=("libx264", "ultrafast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=lambda c, **kw: cmds.append(c) or _make_proc()):
                edit_video.finalize_video(
                    in_file, str(out_file), 1, 30.0, str(proj), str(final_dir),
                    timing_info={"v_start": 4.0, "a_start": 4.0, "has_audio": True},
                )
            cmd = cmds[-1]
            self.assertNotIn("-itsoffset", cmd)
            self.assertIn("asetpts=PTS-STARTPTS,aresample=async=1:min_hard_comp=0.001:first_pts=0", cmd)
            self.assertNotIn("/TB", cmd[cmd.index("-af") + 1])

            # 5f: negative a_start (-0.05) vs v_start (0.05) applies -itsoffset 0.100000
            out_file.write_bytes(b"video")
            cmds.clear()
            with patch.object(edit_video, "get_best_encoder", return_value=("libx264", "ultrafast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=lambda c, **kw: cmds.append(c) or _make_proc()):
                edit_video.finalize_video(
                    in_file, str(out_file), 1, 30.0, str(proj), str(final_dir),
                    timing_info={"v_start": 0.05, "a_start": -0.05, "has_audio": True},
                )
            cmd = cmds[-1]
            itsoff_idx = cmd.index("-itsoffset")
            self.assertEqual(cmd[itsoff_idx + 1], "0.100000")
            self.assertEqual(cmd[itsoff_idx + 2], "-i")
            self.assertEqual(cmd[itsoff_idx + 3], str(out_file))
            self.assertIn("asetpts=PTS-STARTPTS,aresample=async=1:min_hard_comp=0.001:first_pts=0", cmd)

            # 5g: v_start=None with a_start=0.25 pads audio by 0.25s
            out_file.write_bytes(b"video")
            cmds.clear()
            with patch.object(edit_video, "get_best_encoder", return_value=("libx264", "ultrafast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=lambda c, **kw: cmds.append(c) or _make_proc()):
                edit_video.finalize_video(
                    in_file, str(out_file), 1, 30.0, str(proj), str(final_dir),
                    timing_info={"v_start": None, "a_start": 0.25, "has_audio": True},
                )
            cmd = cmds[-1]
            self.assertNotIn("-itsoffset", cmd)
            self.assertIn("asetpts=PTS-STARTPTS+0.250000/TB,aresample=async=1:min_hard_comp=0.001:first_pts=0", cmd)

    # --- Group 6: generate_short_* behaviors ---

    def test_generate_short_fallback_sanitizes_fps_and_preserves_original_audio_input(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            cfr_file = str(final_dir / "temp_video_no_audio_0_cfr.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.2, "has_audio": True, "r_fps": 1000.0, "avg_fps": 29.9}

            cap = _make_cap(fps=1000.0, frames=[])
            proc = MagicMock()
            proc.stdin = MagicMock()
            popen_cmds = []

            def fake_popen(cmd, **kw):
                popen_cmds.append(cmd)
                return proc

            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap) as mock_vc, \
                 patch.object(edit_video, "get_best_encoder", return_value=("libx264", "ultrafast")), \
                 patch.object(edit_video.subprocess, "Popen", side_effect=fake_popen), \
                 patch.object(edit_video, "finalize_video") as mock_fin:
                edit_video.generate_short_fallback(
                    in_file, out_file, 0, str(proj), str(final_dir),
                    _preprocessed_input=cfr_file, _media_timing=timing,
                )

            mock_vc.assert_called_once_with(cfr_file)
            r_idx = popen_cmds[0].index("-r")
            self.assertEqual(popen_cmds[0][r_idx + 1], "29.9")
            mock_fin.assert_called_once_with(
                in_file, out_file, 0, 29.9, str(proj), str(final_dir), timing_info=timing
            )

    def test_generate_short_haar_single_finalize_and_empty_cascade_forwarding(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": True, "r_fps": 30.0, "avg_fps": 30.0}

            # 6a: empty cascade forwards args to generate_short_fallback
            empty_cascade = MagicMock()
            empty_cascade.empty.return_value = True
            with patch.object(edit_video.cv2, "CascadeClassifier", return_value=empty_cascade), \
                 patch.object(edit_video, "generate_short_fallback") as mock_fb:
                edit_video.generate_short_haar(
                    in_file, out_file, 0, str(proj), str(final_dir),
                    no_face_mode="zoom", _preprocessed_input="cfr.mp4", _media_timing=timing,
                )
            mock_fb.assert_called_once_with(
                in_file, out_file, 0, str(proj), str(final_dir),
                no_face_mode="zoom", _preprocessed_input="cfr.mp4", _media_timing=timing,
            )

            # 6b: normal Haar calls finalize_video exactly once (duplicates removed)
            good_cascade = MagicMock()
            good_cascade.empty.return_value = False
            cap = _make_cap(fps=30.0, frames=[])
            with patch.object(edit_video.cv2, "CascadeClassifier", return_value=good_cascade), \
                 patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video, "finalize_video") as mock_fin:
                edit_video.generate_short_haar(
                    in_file, out_file, 0, str(proj), str(final_dir),
                    _preprocessed_input="cfr.mp4", _media_timing=timing,
                )
            mock_fin.assert_called_once_with(
                in_file, out_file, 0, 30.0, str(proj), str(final_dir), timing_info=timing
            )

    def test_generate_short_mediapipe_passes_timing_and_sanitizes_fps(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.3, "has_audio": True, "r_fps": 25.0, "avg_fps": 25.0}
            cap = _make_cap(fps=0.0, frames=[])

            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video, "finalize_video") as mock_fin:
                edit_video.generate_short_mediapipe(
                    in_file, out_file, 0, "auto", str(proj), str(final_dir),
                    MagicMock(), MagicMock(), MagicMock(),
                    _preprocessed_input="cfr.mp4", _media_timing=timing,
                )
            mock_fin.assert_called_once_with(
                in_file, out_file, 0, 25.0, str(proj), str(final_dir), timing_info=timing
            )

    def test_resolve_detection_interval_frames(self):
        period_dict = {"1": 0.17, "2": 1.0}
        self.assertEqual(edit_video._resolve_detection_interval_frames(period_dict, 30.0, target_faces=1), 5)
        self.assertEqual(edit_video._resolve_detection_interval_frames(period_dict, 30.0, target_faces=2), 30)
        # Missing "2" falls back to "1"
        self.assertEqual(edit_video._resolve_detection_interval_frames({"1": 0.17}, 30.0, target_faces=2), 5)
        # Empty dict falls back to default_seconds or 0.2s
        self.assertEqual(
            edit_video._resolve_detection_interval_frames({}, 30.0, target_faces=2, default_seconds=1.0),
            30,
        )
        self.assertEqual(edit_video._resolve_detection_interval_frames({}, 30.0, target_faces=2), 6)
        # Float / int / clamping
        self.assertEqual(edit_video._resolve_detection_interval_frames(0.5, 30.0), 15)
        self.assertEqual(edit_video._resolve_detection_interval_frames(0.01, 30.0), 1)
        self.assertEqual(edit_video._resolve_detection_interval_frames(2, 30.0), 60)
        # None uses default_seconds when provided, else default_frames
        self.assertEqual(
            edit_video._resolve_detection_interval_frames(None, 30.0, default_seconds=2.0),
            60,
        )
        self.assertEqual(
            edit_video._resolve_detection_interval_frames(None, 30.0, default_seconds=None, default_frames=5),
            5,
        )
        # Invalid dict values fall back safely without raising
        self.assertEqual(edit_video._resolve_detection_interval_frames({"1": "bad"}, 30.0), 6)
        self.assertEqual(
            edit_video._resolve_detection_interval_frames({"1": 0.17, "2": "bad"}, 30.0, target_faces=2),
            5,
        )
        self.assertEqual(edit_video._resolve_detection_interval_frames({"1": float("nan")}, 30.0), 6)
        self.assertEqual(edit_video._resolve_detection_interval_frames({"1": float("inf")}, 30.0), 6)
        self.assertEqual(
            edit_video._resolve_detection_interval_frames({"1": -2.0}, 30.0, default_seconds=2.0),
            60,
        )
        # Invalid scalar values fall back to default_frames / default_seconds
        for bad_scalar in ("bad", float("nan"), float("inf"), -1.0, True):
            self.assertEqual(edit_video._resolve_detection_interval_frames(bad_scalar, 30.0), 5)
            self.assertEqual(
                edit_video._resolve_detection_interval_frames(bad_scalar, 30.0, default_seconds=2.0),
                60,
            )
        # Invalid fps falls back to 30.0
        for bad_fps in (0, -10, float("nan"), "bad"):
            self.assertEqual(edit_video._resolve_detection_interval_frames(0.5, bad_fps), 15)
        # Huge finite floats do not raise OverflowError
        self.assertEqual(edit_video._resolve_detection_interval_frames(1e308, 30.0, default_frames=5), 5)
        self.assertEqual(edit_video._resolve_detection_interval_frames({"1": 1e308}, 30.0, default_frames=5), 6)
        # Integer dict keys supported alongside string keys
        self.assertEqual(edit_video._resolve_detection_interval_frames({1: 0.2, 2: 1.5}, 10.0, target_faces=1), 2)
        self.assertEqual(edit_video._resolve_detection_interval_frames({1: 0.2, 2: 1.5}, 10.0, target_faces=2), 15)

    def test_generate_short_mediapipe_dict_detection_period_and_no_face_padding(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": True, "r_fps": 10.0, "avg_fps": 10.0}
            frames = [object() for _ in range(5)]
            cap = _make_cap(fps=10.0, frames=frames)
            writer = MagicMock()

            # Frame 0: no face -> resize_with_padding + coordinate_log.append (no NameError)
            # Frame 1 (step=1 from 0.17*10): 1 face -> crop_and_resize_single_face
            # Frame 2 (step=1 from 0.17*10): 2 faces -> crop_and_resize_two_faces, next step=10
            # Frames 3, 4: held at 2 faces without re-detecting
            detect_seq = [
                [],
                [(100, 100, 80, 80)],
                [(50, 50, 80, 80), (400, 50, 80, 80)],
            ]

            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", return_value=writer), \
                 patch.object(edit_video, "detect_face_or_body_two_faces", side_effect=detect_seq) as mock_det, \
                 patch.object(edit_video, "crop_and_resize_single_face", return_value=object()) as mock_one, \
                 patch.object(edit_video, "crop_and_resize_two_faces", return_value=object()) as mock_two, \
                 patch.object(edit_video, "resize_with_padding", return_value=object()) as mock_pad, \
                 patch.object(edit_video, "finalize_video") as mock_fin:
                edit_video.generate_short_mediapipe(
                    in_file, out_file, 0, "auto", str(proj), str(final_dir),
                    MagicMock(), MagicMock(), MagicMock(),
                    detection_period={"1": 0.17, "2": 1.0},
                    no_face_mode="padding",
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )

            self.assertEqual(mock_det.call_count, 3)
            self.assertEqual(mock_pad.call_count, 1)
            self.assertEqual(mock_one.call_count, 1)
            self.assertEqual(mock_two.call_count, 3)
            self.assertEqual(writer.write.call_count, 5)
            mock_fin.assert_called_once_with(
                in_file, out_file, 0, 10.0, str(proj), str(final_dir), timing_info=timing
            )

            # Also verify no-face fallback after max_frames_without_detection expires
            timing_1fps = {"v_start": 0.0, "a_start": 0.0, "has_audio": True, "r_fps": 1.0, "avg_fps": 1.0}
            cap_exp = _make_cap(fps=1.0, frames=[object() for _ in range(5)])
            writer_exp = MagicMock()
            detect_exp = [
                [(10, 10, 50, 50)],
                [],
                [],
                [],
                [],
            ]
            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap_exp), \
                 patch.object(edit_video.cv2, "VideoWriter", return_value=writer_exp), \
                 patch.object(edit_video, "detect_face_or_body_two_faces", side_effect=detect_exp), \
                 patch.object(edit_video, "crop_and_resize_single_face", return_value=object()) as mock_one_exp, \
                 patch.object(edit_video, "resize_with_padding", return_value=object()) as mock_pad_exp, \
                 patch.object(edit_video, "finalize_video"):
                edit_video.generate_short_mediapipe(
                    in_file, out_file, 0, "auto", str(proj), str(final_dir),
                    MagicMock(), MagicMock(), MagicMock(),
                    detection_period={"1": 0.17, "2": 1.0},
                    no_face_mode="padding",
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing_1fps,
                )

            self.assertEqual(mock_one_exp.call_count, 4)
            self.assertEqual(mock_pad_exp.call_count, 1)

    def test_generate_short_haar_dict_detection_period(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": True, "r_fps": 30.0, "avg_fps": 30.0}

            good_cascade = MagicMock()
            good_cascade.empty.return_value = False
            good_cascade.detectMultiScale.return_value = [(10, 20, 100, 100)]
            cap = _make_cap(fps=30.0, frames=[object(), object()])
            writer = MagicMock()

            with patch.object(edit_video.cv2, "CascadeClassifier", return_value=good_cascade), \
                 patch.object(edit_video.cv2, "cvtColor", return_value=object()), \
                 patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", return_value=writer), \
                 patch.object(edit_video, "crop_and_resize_single_face", return_value=object()) as mock_one, \
                 patch.object(edit_video, "finalize_video") as mock_fin:
                edit_video.generate_short_haar(
                    in_file, out_file, 0, str(proj), str(final_dir),
                    detection_period={"1": 0.17, "2": 1.0},
                    _preprocessed_input="cfr.mp4",
                    _media_timing=timing,
                )

            self.assertEqual(good_cascade.detectMultiScale.call_count, 1)
            self.assertEqual(mock_one.call_count, 2)
            self.assertEqual(writer.write.call_count, 2)
            mock_fin.assert_called_once_with(
                in_file, out_file, 0, 30.0, str(proj), str(final_dir), timing_info=timing
            )

    def test_generate_short_insightface_shifts_timeline_by_v_offset(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.4, "a_start": 0.0, "has_audio": True, "r_fps": 10.0, "avg_fps": 10.0}
            cap = _make_cap(fps=10.0, frames=[object(), object()])

            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                 patch.object(edit_video.cv2, "VideoWriter", MagicMock()), \
                 patch.object(edit_video, "detect_faces_insightface", return_value=[]), \
                 patch.object(edit_video, "resize_with_padding", return_value=object()), \
                 patch.object(edit_video, "finalize_video") as mock_fin:
                edit_video.generate_short_insightface(
                    in_file, out_file, 0, str(proj), str(final_dir),
                    _preprocessed_input=in_file, _media_timing=timing,
                )

            tl_path = Path(out_file.replace(".mp4", "_timeline.json"))
            self.assertTrue(tl_path.exists())
            tl = json.loads(tl_path.read_text(encoding="utf-8"))
            self.assertEqual(len(tl), 1)
            self.assertAlmostEqual(tl[0]["start"], 0.4, places=5)
            self.assertAlmostEqual(tl[0]["end"], 0.6, places=5)
            mock_fin.assert_called_once_with(
                in_file, out_file, 0, 10.0, str(proj), str(final_dir), timing_info=timing
            )

    # --- Group 7: edit() cascade shares single _prepared_cfr_source ---

    def test_edit_cascade_normalizes_once_and_forwards_preprocessed_source(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            cuts_dir = proj / "cuts"
            final_dir = proj / "final"
            cuts_dir.mkdir()
            clip_path = cuts_dir / "000_90_Test_original_scale.mp4"
            clip_path.write_bytes(b"vfr clip")
            cfr_path = final_dir / "temp_video_no_audio_0_cfr.mp4"
            vfr_timing = {
                "v_start": 0.0, "a_start": 0.25, "has_audio": True,
                "r_fps": 1000.0, "avg_fps": 30.0, "nb_frames": 300, "v_duration": 10.0, "duration": 10.0,
            }

            ffmpeg_calls = []

            def fake_run(cmd, *a, **kw):
                ffmpeg_calls.append(cmd)
                cfr_path.write_bytes(b"cfr bytes")
                return _make_proc(returncode=0)

            with patch.object(edit_video, "INSIGHTFACE_AVAILABLE", True), \
                 patch.object(edit_video, "init_insightface", create=True), \
                 patch.object(edit_video, "_probe_media_timing", return_value=vfr_timing) as mock_probe, \
                 patch.object(edit_video, "get_best_encoder", return_value=("libx264", "ultrafast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=fake_run), \
                 patch.object(edit_video, "generate_short_insightface", side_effect=RuntimeError("if fail")) as mock_if, \
                 patch.object(edit_video, "generate_short_fallback") as mock_fb:
                edit_video.edit(project_folder=str(proj), face_model="insightface")

            mock_probe.assert_called_once_with(str(clip_path))
            self.assertEqual(len(ffmpeg_calls), 1)
            self.assertEqual(mock_if.call_args.kwargs["_preprocessed_input"], str(cfr_path))
            self.assertEqual(mock_if.call_args.kwargs["_media_timing"], vfr_timing)
            self.assertEqual(mock_fb.call_args.kwargs["_preprocessed_input"], str(cfr_path))
            self.assertEqual(mock_fb.call_args.kwargs["_media_timing"], vfr_timing)
            self.assertFalse(cfr_path.exists())

            # Also verify MediaPipe -> Fallback and Haar -> Fallback forward _preprocessed_input & _media_timing
            ffmpeg_calls.clear()
            mp_stub = types.SimpleNamespace(
                solutions=types.SimpleNamespace(
                    face_detection=MagicMock(),
                    face_mesh=MagicMock(),
                    pose=MagicMock(),
                )
            )
            with patch.object(edit_video, "mp", mp_stub), \
                 patch.object(edit_video, "_probe_media_timing", return_value=vfr_timing), \
                 patch.object(edit_video, "get_best_encoder", return_value=("libx264", "ultrafast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=fake_run), \
                 patch.object(edit_video, "generate_short_mediapipe", side_effect=RuntimeError("mp fail")) as mock_mp, \
                 patch.object(edit_video, "generate_short_fallback") as mock_fb2:
                edit_video.edit(project_folder=str(proj), face_model="mediapipe")

            self.assertEqual(len(ffmpeg_calls), 1)
            self.assertEqual(mock_mp.call_args.kwargs["_preprocessed_input"], str(cfr_path))
            self.assertEqual(mock_mp.call_args.kwargs["_media_timing"], vfr_timing)
            self.assertEqual(mock_fb2.call_args.kwargs["_preprocessed_input"], str(cfr_path))
            self.assertFalse(cfr_path.exists())

            ffmpeg_calls.clear()
            with patch.object(edit_video, "mp", types.SimpleNamespace()), \
                 patch.object(edit_video, "_probe_media_timing", return_value=vfr_timing), \
                 patch.object(edit_video, "get_best_encoder", return_value=("libx264", "ultrafast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=fake_run), \
                 patch.object(edit_video, "generate_short_haar", side_effect=RuntimeError("haar fail")) as mock_haar, \
                 patch.object(edit_video, "generate_short_fallback") as mock_fb3:
                edit_video.edit(project_folder=str(proj), face_model="mediapipe")

            self.assertEqual(len(ffmpeg_calls), 1)
            self.assertEqual(mock_haar.call_args.kwargs["_preprocessed_input"], str(cfr_path))
            self.assertEqual(mock_haar.call_args.kwargs["_media_timing"], vfr_timing)
            self.assertEqual(mock_fb3.call_args.kwargs["_preprocessed_input"], str(cfr_path))
            self.assertFalse(cfr_path.exists())

    def test_edit_cascade_silent_vfr_video_normalizes_once_and_muxes_without_audio(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            cuts_dir = proj / "cuts"
            final_dir = proj / "final"
            cuts_dir.mkdir()
            clip_path = cuts_dir / "000_90_Silent_original_scale.mp4"
            clip_path.write_bytes(b"silent vfr clip")
            cfr_path = final_dir / "temp_video_no_audio_0_cfr.mp4"
            out_file = final_dir / "temp_video_no_audio_0.mp4"
            silent_vfr = {
                "v_start": 0.0, "a_start": None, "has_audio": False,
                "r_fps": 90000.0, "avg_fps": 29.97, "nb_frames": 300, "v_duration": 10.0, "duration": 10.0,
            }

            run_cmds = []
            popen_cmds = []
            cap = _make_cap(fps=30.0, frames=[])
            proc = MagicMock()
            proc.stdin = MagicMock()

            def fake_run(cmd, *a, **kw):
                run_cmds.append(cmd)
                if str(cfr_path) in cmd:
                    cfr_path.write_bytes(b"cfr bytes")
                elif str(out_file) in cmd:
                    out_file.write_bytes(b"temp out")
                return _make_proc(returncode=0)

            def fake_popen(cmd, **kw):
                popen_cmds.append(cmd)
                out_file.write_bytes(b"raw encoded")
                return proc

            empty_cascade = MagicMock()
            empty_cascade.empty.return_value = True

            with patch.object(edit_video, "_probe_media_timing", return_value=silent_vfr) as mock_probe, \
                 patch.object(edit_video, "get_best_encoder", return_value=("libx264", "ultrafast")), \
                 patch.object(edit_video.subprocess, "run", side_effect=fake_run), \
                 patch.object(edit_video.subprocess, "Popen", side_effect=fake_popen), \
                 patch.object(edit_video.cv2, "CascadeClassifier", return_value=empty_cascade), \
                 patch.object(edit_video.cv2, "VideoCapture", return_value=cap) as mock_vc:
                edit_video.edit(project_folder=str(proj), face_model="none")

            mock_probe.assert_called_once_with(str(clip_path))
            mock_vc.assert_called_once_with(str(cfr_path))
            self.assertEqual(len(popen_cmds), 1)
            self.assertEqual(len(run_cmds), 2)
            self.assertIn(str(cfr_path), run_cmds[0])
            self.assertIn("-an", run_cmds[1])
            self.assertNotIn(str(clip_path), run_cmds[1])
            self.assertFalse(cfr_path.exists())
            self.assertFalse(out_file.exists())

    def test_generate_short_insightface_handles_non_finite_and_int_dict_detection_period(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": True, "r_fps": 10.0, "avg_fps": 10.0}

            for bad_period in (float("nan"), float("inf"), 1e308, {"1": "nan", "2": float("inf")}, {1: 0.2, 2: 1.0}):
                cap = _make_cap(fps=10.0, frames=[object(), object(), object()])
                writer = MagicMock()
                with patch.object(edit_video.cv2, "VideoCapture", return_value=cap), \
                     patch.object(edit_video.cv2, "VideoWriter", return_value=writer), \
                     patch.object(edit_video, "detect_faces_insightface", return_value=[]), \
                     patch.object(edit_video, "resize_with_padding", return_value=object()), \
                     patch.object(edit_video, "finalize_video") as mock_fin:
                    edit_video.generate_short_insightface(
                        in_file, out_file, 0, str(proj), str(final_dir),
                        detection_period=bad_period,
                        _preprocessed_input=in_file, _media_timing=timing,
                    )
                cap.release.assert_called_once()
                writer.release.assert_called_once()
                mock_fin.assert_called_once()

    def test_generate_short_releases_handles_on_error_and_raises_when_unopened(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir)
            final_dir = proj / "final"
            final_dir.mkdir()
            in_file = str(proj / "orig.mp4")
            out_file = str(final_dir / "temp_video_no_audio_0.mp4")
            timing = {"v_start": 0.0, "a_start": 0.0, "has_audio": False, "r_fps": 10.0, "avg_fps": 10.0}

            # 1. Unopened capture raises RuntimeError and releases cap
            for fn, extra_args in (
                (edit_video.generate_short_fallback, ()),
                (edit_video.generate_short_insightface, ()),
                (edit_video.generate_short_mediapipe, ("auto", str(proj), str(final_dir), MagicMock(), MagicMock(), MagicMock())),
                (edit_video.generate_short_haar, ()),
            ):
                unopened = _make_cap(opened=False)
                good_cascade = MagicMock()
                good_cascade.empty.return_value = False
                with patch.object(edit_video.cv2, "VideoCapture", return_value=unopened), \
                     patch.object(edit_video.cv2, "CascadeClassifier", return_value=good_cascade):
                    with self.assertRaises(RuntimeError):
                        if fn is edit_video.generate_short_mediapipe:
                            fn(
                                in_file, out_file, 0, *extra_args,
                                _preprocessed_input=in_file, _media_timing=timing,
                            )
                        else:
                            fn(
                                in_file, out_file, 0, str(proj), str(final_dir),
                                _preprocessed_input=in_file, _media_timing=timing,
                            )
                unopened.release.assert_called_once()

            # 2. Mid-loop error still calls cap.release() and out.release()
            cap_err_if = _make_cap(fps=10.0, frames=[object()])
            writer_err_if = MagicMock()
            writer_err_if.write.side_effect = RuntimeError("disk full")
            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap_err_if), \
                 patch.object(edit_video.cv2, "VideoWriter", return_value=writer_err_if), \
                 patch.object(edit_video, "detect_faces_insightface", return_value=[]), \
                 patch.object(edit_video, "resize_with_padding", return_value=object()):
                with self.assertRaises(RuntimeError):
                    edit_video.generate_short_insightface(
                        in_file, out_file, 0, str(proj), str(final_dir),
                        _preprocessed_input=in_file, _media_timing=timing,
                    )
            cap_err_if.release.assert_called_once()
            writer_err_if.release.assert_called_once()

            cap_err_mp = _make_cap(fps=10.0, frames=[object()])
            writer_err_mp = MagicMock()
            writer_err_mp.write.side_effect = RuntimeError("disk full")
            with patch.object(edit_video.cv2, "VideoCapture", return_value=cap_err_mp), \
                 patch.object(edit_video.cv2, "VideoWriter", return_value=writer_err_mp), \
                 patch.object(edit_video, "detect_face_or_body_two_faces", return_value=[]), \
                 patch.object(edit_video, "resize_with_padding", return_value=object()):
                with self.assertRaises(RuntimeError):
                    edit_video.generate_short_mediapipe(
                        in_file, out_file, 0, "auto", str(proj), str(final_dir),
                        MagicMock(), MagicMock(), MagicMock(),
                        _preprocessed_input=in_file, _media_timing=timing,
                    )
            cap_err_mp.release.assert_called_once()
            writer_err_mp.release.assert_called_once()

            good_cascade = MagicMock()
            good_cascade.empty.return_value = False
            good_cascade.detectMultiScale.return_value = []
            cap_err_haar = _make_cap(fps=10.0, frames=[object()])
            writer_err_haar = MagicMock()
            writer_err_haar.write.side_effect = RuntimeError("disk full")
            with patch.object(edit_video.cv2, "CascadeClassifier", return_value=good_cascade), \
                 patch.object(edit_video.cv2, "cvtColor", return_value=object()), \
                 patch.object(edit_video.cv2, "VideoCapture", return_value=cap_err_haar), \
                 patch.object(edit_video.cv2, "VideoWriter", return_value=writer_err_haar), \
                 patch.object(edit_video, "resize_with_padding", return_value=object()):
                with self.assertRaises(RuntimeError):
                    edit_video.generate_short_haar(
                        in_file, out_file, 0, str(proj), str(final_dir),
                        _preprocessed_input=in_file, _media_timing=timing,
                    )
            cap_err_haar.release.assert_called_once()
            writer_err_haar.release.assert_called_once()


if __name__ == "__main__":
    unittest.main()
