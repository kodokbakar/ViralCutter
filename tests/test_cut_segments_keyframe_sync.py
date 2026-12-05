import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from scripts import cut_segments


def _make_probe_proc(payload=None, returncode=0, stdout=None):
    proc = MagicMock()
    proc.returncode = returncode
    if stdout is not None:
        proc.stdout = stdout
    elif payload is not None:
        proc.stdout = json.dumps(payload)
    else:
        proc.stdout = ""
    return proc


class TestCutSegmentsKeyframeSync(unittest.TestCase):
    def _setup_project(self, tmpdir: str, words=None):
        project = Path(tmpdir)
        (project / "input.mp4").write_bytes(b"fake source video")
        (project / "cuts").mkdir(exist_ok=True)
        (project / "subs").mkdir(exist_ok=True)
        transcript = {
            "segments": [
                {
                    "start": 6.0,
                    "end": 32.0,
                    "text": "pre_word target_word late_word",
                    "words": words
                    if words is not None
                    else [
                        {"word": "pre_word", "start": 8.0, "end": 8.5},
                        {"word": "target_word", "start": 10.5, "end": 11.2},
                        {"word": "late_word", "start": 28.0, "end": 29.0},
                    ],
                }
            ]
        }
        (project / "input.json").write_text(json.dumps(transcript), encoding="utf-8")
        return project

    def test_standard_keyframe_snap_back_shifts_transcript(self):
        """Scenario 1: start_time=10.0, t_kf=6.0, out_duration=24.0 -> transcript shifts by -6.0."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project = self._setup_project(tmpdir)
            out_file = project / "cuts" / "001_90_Keyframe_Clip_original_scale.mp4"
            ffprobe_cmds = []

            def fake_run(cmd, *args, **kwargs):
                if cmd[0] == "ffmpeg":
                    out_file.write_bytes(b"stream-copied clip")
                    return _make_probe_proc(returncode=0)
                if cmd[0] == "ffprobe":
                    ffprobe_cmds.append(cmd)
                    if "-read_intervals" in cmd:
                        return _make_probe_proc(
                            {
                                "streams": [{"start_time": "0.000000"}],
                                "packets": [
                                    {"pts_time": "2.000000", "flags": "K__"},
                                    {"pts_time": "6.000000", "flags": "K__"},
                                    {"pts_time": "10.200000", "flags": "___"},
                                    {"pts_time": "14.000000", "flags": "K__"},
                                ],
                            }
                        )
                    return _make_probe_proc(
                        {
                            "streams": [
                                {"codec_type": "video", "start_time": "0.000000"},
                                {"codec_type": "audio", "start_time": "0.000000"},
                            ],
                            "format": {"duration": "24.000000"},
                        }
                    )
                raise AssertionError(f"Unexpected command: {cmd}")

            segments_data = {
                "segments": [
                    {
                        "title": "Keyframe Clip",
                        "score": 90,
                        "start_time": 10.0,
                        "duration": 20.0,
                    }
                ]
            }

            with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
                 patch("subprocess.run", side_effect=fake_run):
                cut_segments.cut(segments_data, project_folder=str(project), skip_video=False)

            self.assertEqual(len(ffprobe_cmds), 2)
            subs = json.loads(
                (project / "subs" / "001_90_Keyframe_Clip_processed.json").read_text(encoding="utf-8")
            )
            words = {w["word"]: w for seg in subs["segments"] for w in seg["words"]}
            self.assertAlmostEqual(words["pre_word"]["start"], 2.0, places=3)
            self.assertAlmostEqual(words["target_word"]["start"], 4.5, places=3)
            self.assertAlmostEqual(words["late_word"]["start"], 22.0, places=3)

    def test_audio_vs_video_start_pts_difference_and_silent_video(self):
        """Scenario 2: a_start>v_start fallback, small v_start>a_start adjustment, and silent video."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project = self._setup_project(tmpdir)
            out_file = project / "cuts" / "clip.mp4"
            out_file.write_bytes(b"clip bytes")

            # 2a: keyframe_start=None, a_start=3.5, v_start=0.0, duration=23.5 -> (6.5, 30.0)
            def fake_probe_a_delay(cmd, *args, **kwargs):
                if "-read_intervals" in cmd:
                    return _make_probe_proc({"streams": [{"start_time": "0.0"}], "packets": []})
                return _make_probe_proc(
                    {
                        "streams": [
                            {"codec_type": "video", "start_time": "0.000"},
                            {"codec_type": "audio", "start_time": "3.500"},
                        ],
                        "format": {"duration": "23.500"},
                    }
                )

            with patch("subprocess.run", side_effect=fake_probe_a_delay):
                win = cut_segments._resolve_effective_cut_window(
                    str(project / "input.mp4"), str(out_file), 10.0, 20.0, True, False
                )
            self.assertEqual(win, (6.5, 30.0))

            # 2b: keyframe_start=6.0, v_start=0.04, a_start=0.0, duration=24.0 -> (5.96, 29.96)
            def fake_probe_v_offset(cmd, *args, **kwargs):
                if "-read_intervals" in cmd:
                    return _make_probe_proc(
                        {
                            "streams": [{"start_time": "0.0"}],
                            "packets": [{"pts_time": "6.000", "flags": "K"}],
                        }
                    )
                return _make_probe_proc(
                    {
                        "streams": [
                            {"codec_type": "video", "start_time": "0.040"},
                            {"codec_type": "audio", "start_time": "0.000"},
                        ],
                        "format": {"duration": "24.000"},
                    }
                )

            with patch("subprocess.run", side_effect=fake_probe_v_offset):
                win = cut_segments._resolve_effective_cut_window(
                    str(project / "input.mp4"), str(out_file), 10.0, 20.0, True, False
                )
            self.assertEqual(win, (5.96, 29.96))

            # 2c: silent video (a_start=None) with keyframe_start=6.0 -> (6.0, 30.0)
            def fake_probe_silent(cmd, *args, **kwargs):
                if "-read_intervals" in cmd:
                    return _make_probe_proc(
                        {
                            "streams": [{"start_time": "0.0"}],
                            "packets": [{"pts_time": "6.000", "flags": "K"}],
                        }
                    )
                return _make_probe_proc(
                    {
                        "streams": [{"codec_type": "video", "start_time": "0.000"}],
                        "format": {"duration": "24.000"},
                    }
                )

            with patch("subprocess.run", side_effect=fake_probe_silent):
                win = cut_segments._resolve_effective_cut_window(
                    str(project / "input.mp4"), str(out_file), 10.0, 20.0, True, False
                )
            self.assertEqual(win, (6.0, 30.0))

    def test_stream_copy_failure_reencode_fallback_skips_ffprobe(self):
        """Scenario 3: copy_success=False -> zero ffprobe calls, exact (10.0, 30.0)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project = self._setup_project(tmpdir)
            out_file = project / "cuts" / "001_90_Fallback_Clip_original_scale.mp4"
            cmds = []

            def fake_run(cmd, *args, **kwargs):
                cmds.append(cmd)
                if len(cmds) == 1:
                    raise subprocess.CalledProcessError(1, cmd, stderr="copy failed")
                out_file.write_bytes(b"reencoded clip")
                return _make_probe_proc(returncode=0)

            segments_data = {
                "segments": [
                    {
                        "title": "Fallback Clip",
                        "score": 90,
                        "start_time": 10.0,
                        "duration": 20.0,
                    }
                ]
            }

            with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
                 patch("subprocess.run", side_effect=fake_run), \
                 patch("scripts.cut_json.cut_json_transcript") as mock_cut_json:
                cut_segments.cut(segments_data, project_folder=str(project), skip_video=False)

            self.assertEqual(len(cmds), 2)
            self.assertTrue(all(c[0] == "ffmpeg" for c in cmds))
            mock_cut_json.assert_called_once()
            args, _ = mock_cut_json.call_args
            self.assertEqual((args[2], args[3]), (10.0, 30.0))

    def test_ffprobe_errors_and_invalid_outputs_fallback_gracefully(self):
        """Scenario 4: FileNotFoundError, non-zero exit, 'N/A', and invalid JSON -> (10.0, 30.0)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project = self._setup_project(tmpdir)
            out_file = project / "cuts" / "clip.mp4"
            out_file.write_bytes(b"clip bytes")

            with patch("subprocess.run", side_effect=FileNotFoundError("ffprobe missing")):
                self.assertEqual(
                    cut_segments._resolve_effective_cut_window(
                        str(project / "input.mp4"), str(out_file), 10.0, 20.0, True, False
                    ),
                    (10.0, 30.0),
                )

            with patch("subprocess.run", return_value=_make_probe_proc(returncode=1, stdout="")):
                self.assertEqual(
                    cut_segments._resolve_effective_cut_window(
                        str(project / "input.mp4"), str(out_file), 10.0, 20.0, True, False
                    ),
                    (10.0, 30.0),
                )

            na_payload = {
                "streams": [
                    {"codec_type": "video", "start_time": "N/A"},
                    {"codec_type": "audio", "start_time": "N/A"},
                ],
                "format": {"duration": "N/A"},
                "packets": [{"pts_time": "N/A", "dts_time": "N/A", "flags": "K"}],
            }
            with patch("subprocess.run", return_value=_make_probe_proc(na_payload)):
                self.assertEqual(
                    cut_segments._resolve_effective_cut_window(
                        str(project / "input.mp4"), str(out_file), 10.0, 20.0, True, False
                    ),
                    (10.0, 30.0),
                )

            with patch("subprocess.run", return_value=_make_probe_proc(stdout="{not valid json")):
                self.assertEqual(
                    cut_segments._resolve_effective_cut_window(
                        str(project / "input.mp4"), str(out_file), 10.0, 20.0, True, False
                    ),
                    (10.0, 30.0),
                )

    def test_start_time_zero_skips_ffprobe(self):
        """Scenario 5: start_time=0.0 -> zero ffprobe calls."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project = self._setup_project(tmpdir)
            out_file = project / "cuts" / "001_90_Zero_Start_original_scale.mp4"
            cmds = []

            def fake_run(cmd, *args, **kwargs):
                cmds.append(cmd)
                out_file.write_bytes(b"clip bytes")
                return _make_probe_proc(returncode=0)

            segments_data = {
                "segments": [
                    {
                        "title": "Zero Start",
                        "score": 90,
                        "start_time": 0.0,
                        "duration": 20.0,
                    }
                ]
            }

            with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
                 patch("subprocess.run", side_effect=fake_run), \
                 patch("scripts.cut_json.cut_json_transcript") as mock_cut_json:
                cut_segments.cut(segments_data, project_folder=str(project), skip_video=False)

            self.assertEqual(len(cmds), 1)
            self.assertEqual(cmds[0][0], "ffmpeg")
            args, _ = mock_cut_json.call_args
            self.assertEqual((args[2], args[3]), (0.0, 20.0))

    def test_skip_video_true_missing_vs_existing_output(self):
        """Scenario 6: skip_video=True skips ffprobe if output missing, probes if output exists."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project = self._setup_project(tmpdir)
            out_file = project / "cuts" / "001_90_Skip_Video_original_scale.mp4"
            segments_data = {
                "segments": [
                    {
                        "title": "Skip Video",
                        "score": 90,
                        "start_time": 10.0,
                        "duration": 20.0,
                    }
                ]
            }

            # 6a: Missing output -> zero ffprobe calls
            with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
                 patch("subprocess.run") as mock_run, \
                 patch("scripts.cut_json.cut_json_transcript") as mock_cut_json:
                cut_segments.cut(segments_data, project_folder=str(project), skip_video=True)
            mock_run.assert_not_called()
            args, _ = mock_cut_json.call_args
            self.assertEqual((args[2], args[3]), (10.0, 30.0))

            # 6b: Existing non-empty output -> probes and adjusts
            out_file.write_bytes(b"existing stream-copied clip")
            ffprobe_cmds = []

            def fake_probe(cmd, *args, **kwargs):
                ffprobe_cmds.append(cmd)
                if "-read_intervals" in cmd:
                    return _make_probe_proc(
                        {
                            "streams": [{"start_time": "0.0"}],
                            "packets": [{"pts_time": "6.0", "flags": "K"}],
                        }
                    )
                return _make_probe_proc(
                    {
                        "streams": [
                            {"codec_type": "video", "start_time": "0.0"},
                            {"codec_type": "audio", "start_time": "0.0"},
                        ],
                        "format": {"duration": "24.0"},
                    }
                )

            with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
                 patch("subprocess.run", side_effect=fake_probe), \
                 patch("scripts.cut_json.cut_json_transcript") as mock_cut_json:
                cut_segments.cut(segments_data, project_folder=str(project), skip_video=True)
            self.assertEqual(len(ffprobe_cmds), 2)
            args, _ = mock_cut_json.call_args
            self.assertEqual((args[2], args[3]), (6.0, 30.0))

    def test_single_slice_adjusts_while_multi_slice_untouched(self):
        """Scenario 7: len(segments_to_splice)==1 adjusts slice; len>1 untouched."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project = self._setup_project(tmpdir)
            single_out = project / "cuts" / "001_90_Single_Slice_original_scale.mp4"
            ffprobe_cmds = []

            def fake_run(cmd, *args, **kwargs):
                if cmd[0] == "ffmpeg":
                    single_out.write_bytes(b"single slice clip")
                    return _make_probe_proc(returncode=0)
                ffprobe_cmds.append(cmd)
                if "-read_intervals" in cmd:
                    return _make_probe_proc(
                        {
                            "streams": [{"start_time": "0.0"}],
                            "packets": [{"pts_time": "6.0", "flags": "K"}],
                        }
                    )
                return _make_probe_proc(
                    {
                        "streams": [
                            {"codec_type": "video", "start_time": "0.0"},
                            {"codec_type": "audio", "start_time": "0.0"},
                        ],
                        "format": {"duration": "24.0"},
                    }
                )

            single_data = {
                "segments": [
                    {
                        "title": "Single Slice",
                        "score": 90,
                        "start_time": 10.0,
                        "duration": 20.0,
                        "segments_to_splice": [(10.0, 30.0)],
                    }
                ]
            }

            with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
                 patch("subprocess.run", side_effect=fake_run), \
                 patch("scripts.cut_json.cut_json_transcript") as mock_cut_json:
                cut_segments.cut(single_data, project_folder=str(project), skip_video=False)

            self.assertEqual(len(ffprobe_cmds), 2)
            args, kwargs = mock_cut_json.call_args
            self.assertEqual((args[2], args[3]), (6.0, 30.0))
            self.assertEqual(kwargs["segments_to_splice"], [(6.0, 30.0)])

            # Multi-slice: untouched and zero ffprobe calls
            multi_data = {
                "segments": [
                    {
                        "title": "Multi Slice",
                        "score": 90,
                        "start_time": 10.0,
                        "duration": 20.0,
                        "segments_to_splice": [(10.0, 20.0), (25.0, 35.0)],
                    }
                ]
            }

            with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
                 patch("scripts.smart_clipping.splice_topic_segments"), \
                 patch("subprocess.run") as mock_run, \
                 patch("scripts.cut_json.cut_json_transcript") as mock_cut_json:
                cut_segments.cut(multi_data, project_folder=str(project), skip_video=False)

            mock_run.assert_not_called()
            args, kwargs = mock_cut_json.call_args
            self.assertEqual((args[2], args[3]), (10.0, 30.0))
            self.assertEqual(kwargs["segments_to_splice"], [(10.0, 20.0), (25.0, 35.0)])

    def test_eof_duration_clamping(self):
        """Scenario 8: out_duration=19.0, t_kf=6.0 -> effective_end=25.0."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project = self._setup_project(tmpdir)
            out_file = project / "cuts" / "clip.mp4"
            out_file.write_bytes(b"short eof clip")

            def fake_probe(cmd, *args, **kwargs):
                if "-read_intervals" in cmd:
                    return _make_probe_proc(
                        {
                            "streams": [{"start_time": "0.0"}],
                            "packets": [{"pts_time": "6.0", "flags": "K"}],
                        }
                    )
                return _make_probe_proc(
                    {
                        "streams": [
                            {"codec_type": "video", "start_time": "0.0"},
                            {"codec_type": "audio", "start_time": "0.0"},
                        ],
                        "format": {"duration": "19.0"},
                    }
                )

            with patch("subprocess.run", side_effect=fake_probe):
                win = cut_segments._resolve_effective_cut_window(
                    str(project / "input.mp4"), str(out_file), 10.0, 20.0, True, False
                )
            self.assertEqual(win, (6.0, 25.0))

    def test_mocked_ffmpeg_without_output_file_makes_zero_ffprobe_calls(self):
        """Scenario 9: mocked subprocess.run not writing output_path triggers only 1 ffmpeg call."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project = self._setup_project(tmpdir)
            segments_data = {
                "segments": [
                    {
                        "title": "Continuous Clip",
                        "score": 95,
                        "start_time": 10.0,
                        "duration": 25.0,
                    }
                ]
            }

            with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
                 patch("subprocess.run") as mock_run, \
                 patch("scripts.cut_json.cut_json_transcript") as mock_cut_json:
                cut_segments.cut(segments_data, project_folder=str(project), skip_video=False)

            mock_run.assert_called_once()
            self.assertEqual(mock_run.call_args[0][0][0], "ffmpeg")
            args, _ = mock_cut_json.call_args
            self.assertEqual((args[2], args[3]), (10.0, 35.0))

    def test_probe_preceding_keyframe_lookback_and_dts_fallback(self):
        """30s empty window expands to 120s; stream_start offset and dts_time fallback are honored."""
        calls = []

        def fake_probe(cmd, *args, **kwargs):
            calls.append(cmd)
            if len(calls) == 1:
                return _make_probe_proc({"streams": [{"start_time": "10.0"}], "packets": []})
            return _make_probe_proc(
                {
                    "streams": [{"start_time": "10.0"}],
                    "packets": [
                        {"dts_time": "125.000", "flags": "K_"},
                        {"pts_time": "165.000", "flags": "K_"},
                    ],
                }
            )

        with patch("subprocess.run", side_effect=fake_probe):
            kf = cut_segments._probe_preceding_keyframe("input.mp4", 150.0)

        self.assertEqual(len(calls), 2)
        self.assertIn("120.000%150.100", calls[0])
        self.assertIn("30.000%150.100", calls[1])
        self.assertAlmostEqual(kf, 115.0, places=3)

    def test_probe_preceding_keyframe_nonzero_stream_start_na_pts_and_early_break(self):
        """Non-zero stream.start_time, pts_time='N/A'->dts_time fallback, and early break at 0."""
        # Case A: stream.start_time=100.0, pkt.pts_time=106.0 -> rel_ts=6.0
        payload_pts = {
            "streams": [{"start_time": "100.000"}],
            "packets": [
                {"pts_time": "106.000", "flags": "K_"},
                {"pts_time": "112.000", "flags": "K_"},
            ],
        }
        with patch("subprocess.run", return_value=_make_probe_proc(payload_pts)):
            kf = cut_segments._probe_preceding_keyframe("input.mp4", 10.0)
        self.assertAlmostEqual(kf, 6.0, places=3)

        # Case B: pts_time='N/A' falls back to dts_time with non-zero stream.start_time
        payload_na_pts = {
            "streams": [{"start_time": "100.000"}],
            "packets": [
                {"pts_time": "N/A", "dts_time": "106.000", "flags": "K"},
            ],
        }
        with patch("subprocess.run", return_value=_make_probe_proc(payload_na_pts)):
            kf = cut_segments._probe_preceding_keyframe("input.mp4", 10.0)
        self.assertAlmostEqual(kf, 6.0, places=3)

        # Case C: target <= 30s with no packets breaks after 1 probe (window_start <= 0.0)
        calls = []

        def fake_empty(cmd, *args, **kwargs):
            calls.append(cmd)
            return _make_probe_proc({"streams": [{"start_time": "0.0"}], "packets": []})

        with patch("subprocess.run", side_effect=fake_empty):
            kf = cut_segments._probe_preceding_keyframe("input.mp4", 20.0)
        self.assertIsNone(kf)
        self.assertEqual(len(calls), 1)
        self.assertIn("0.000%20.100", calls[0])

    def test_start_time_hhmmss_and_int_milliseconds(self):
        """HH:MM:SS string and integer ms start_time/duration normalize cleanly for keyframe sync."""
        for label, start_val, dur_val in [
            ("HHMMSS", "00:00:10", 20.0),
            ("IntMs", 10000, 20000),
        ]:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmpdir:
                project = self._setup_project(tmpdir)
                out_file = project / "cuts" / f"001_90_{label}_original_scale.mp4"
                ffmpeg_cmds = []

                def fake_run(cmd, *args, **kwargs):
                    if cmd[0] == "ffmpeg":
                        ffmpeg_cmds.append(cmd)
                        out_file.write_bytes(b"stream-copied clip")
                        return _make_probe_proc(returncode=0)
                    if "-read_intervals" in cmd:
                        return _make_probe_proc(
                            {
                                "streams": [{"start_time": "0.0"}],
                                "packets": [{"pts_time": "6.000", "flags": "K"}],
                            }
                        )
                    return _make_probe_proc(
                        {
                            "streams": [
                                {"codec_type": "video", "start_time": "0.000"},
                                {"codec_type": "audio", "start_time": "0.000"},
                            ],
                            "format": {"duration": "24.000"},
                        }
                    )

                segments_data = {
                    "segments": [
                        {
                            "title": label,
                            "score": 90,
                            "start_time": start_val,
                            "duration": dur_val,
                        }
                    ]
                }

                with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
                     patch("subprocess.run", side_effect=fake_run), \
                     patch("scripts.cut_json.cut_json_transcript") as mock_cut_json:
                    cut_segments.cut(segments_data, project_folder=str(project), skip_video=False)

                self.assertEqual(len(ffmpeg_cmds), 1)
                if label == "IntMs":
                    self.assertEqual(ffmpeg_cmds[0][ffmpeg_cmds[0].index("-ss") + 1], "10.000")
                    self.assertEqual(ffmpeg_cmds[0][ffmpeg_cmds[0].index("-t") + 1], "20.000")
                args, _ = mock_cut_json.call_args
                self.assertEqual((args[2], args[3]), (6.0, 30.0))

    def test_multiple_segments_mixed_stream_copy_reencode_and_splice(self):
        """Single cut() call with stream-copy snap, re-encode fallback, and multi-slice."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project = self._setup_project(tmpdir)
            out1 = project / "cuts" / "001_90_Seg_One_original_scale.mp4"
            out2 = project / "cuts" / "002_85_Seg_Two_original_scale.mp4"
            ffprobe_cmds = []

            def fake_run(cmd, *args, **kwargs):
                if cmd[0] == "ffmpeg":
                    out_target = cmd[-1]
                    if out_target == str(out1):
                        out1.write_bytes(b"seg1 stream copy")
                        return _make_probe_proc(returncode=0)
                    if out_target == str(out2):
                        if cmd[cmd.index("-c:v") + 1] == "copy":
                            raise subprocess.CalledProcessError(1, cmd, stderr="copy failed")
                        out2.write_bytes(b"seg2 reencoded")
                        return _make_probe_proc(returncode=0)
                    raise AssertionError(f"Unexpected ffmpeg target: {out_target}")

                ffprobe_cmds.append(cmd)
                if "-read_intervals" in cmd:
                    return _make_probe_proc(
                        {
                            "streams": [{"start_time": "0.0"}],
                            "packets": [{"pts_time": "6.000", "flags": "K"}],
                        }
                    )
                return _make_probe_proc(
                    {
                        "streams": [
                            {"codec_type": "video", "start_time": "0.000"},
                            {"codec_type": "audio", "start_time": "0.000"},
                        ],
                        "format": {"duration": "24.000"},
                    }
                )

            segments_data = {
                "segments": [
                    {
                        "title": "Seg One",
                        "score": 90,
                        "start_time": 10.0,
                        "duration": 20.0,
                    },
                    {
                        "title": "Seg Two",
                        "score": 85,
                        "start_time": 40.0,
                        "duration": 15.0,
                    },
                    {
                        "title": "Seg Three",
                        "score": 95,
                        "start_time": 60.0,
                        "duration": 20.0,
                        "segments_to_splice": [(60.0, 70.0), (80.0, 90.0)],
                    },
                ]
            }

            with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
                 patch("scripts.smart_clipping.splice_topic_segments") as mock_splice, \
                 patch("subprocess.run", side_effect=fake_run), \
                 patch("scripts.cut_json.cut_json_transcript") as mock_cut_json:
                cut_segments.cut(segments_data, project_folder=str(project), skip_video=False)

            # Only segment 1 triggered ffprobe (2 calls); segments 2 and 3 triggered 0 ffprobe calls
            self.assertEqual(len(ffprobe_cmds), 2)
            mock_splice.assert_called_once()
            self.assertEqual(mock_cut_json.call_count, 3)

            call1_args, call1_kwargs = mock_cut_json.call_args_list[0]
            self.assertEqual((call1_args[2], call1_args[3]), (6.0, 30.0))
            self.assertIsNone(call1_kwargs["segments_to_splice"])

            call2_args, call2_kwargs = mock_cut_json.call_args_list[1]
            self.assertEqual((call2_args[2], call2_args[3]), (40.0, 55.0))
            self.assertIsNone(call2_kwargs["segments_to_splice"])

            call3_args, call3_kwargs = mock_cut_json.call_args_list[2]
            self.assertEqual((call3_args[2], call3_args[3]), (60.0, 80.0))
            self.assertEqual(call3_kwargs["segments_to_splice"], [(60.0, 70.0), (80.0, 90.0)])

    def test_continuous_cut_does_not_import_smart_clipping(self):
        """Continuous cuts must work cleanly without importing scripts.smart_clipping."""
        with tempfile.TemporaryDirectory() as tmpdir:
            project = self._setup_project(tmpdir)
            out_file = project / "cuts" / "001_90_No_Heavy_Import_original_scale.mp4"

            def fake_run(cmd, *args, **kwargs):
                if cmd[0] == "ffmpeg":
                    out_file.write_bytes(b"stream copy")
                    return _make_probe_proc(returncode=0)
                if "-read_intervals" in cmd:
                    return _make_probe_proc(
                        {
                            "streams": [{"start_time": "0.0"}],
                            "packets": [{"pts_time": "6.000", "flags": "K"}],
                        }
                    )
                return _make_probe_proc(
                    {
                        "streams": [
                            {"codec_type": "video", "start_time": "0.000"},
                            {"codec_type": "audio", "start_time": "0.000"},
                        ],
                        "format": {"duration": "24.000"},
                    }
                )

            segments_data = {
                "segments": [
                    {
                        "title": "No Heavy Import",
                        "score": 90,
                        "start_time": 10.0,
                        "duration": 20.0,
                    }
                ]
            }

            with patch.dict(sys.modules, {"scripts.smart_clipping": None}), \
                 patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
                 patch("subprocess.run", side_effect=fake_run), \
                 patch("scripts.cut_json.cut_json_transcript") as mock_cut_json:
                cut_segments.cut(segments_data, project_folder=str(project), skip_video=False)

            args, _ = mock_cut_json.call_args
            self.assertEqual((args[2], args[3]), (6.0, 30.0))


if __name__ == "__main__":
    unittest.main()
