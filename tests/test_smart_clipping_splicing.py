import os
import pytest
from unittest.mock import patch
from scripts.smart_clipping import (
    build_ffmpeg_cut_command,
    build_ffmpeg_splice_command,
    probe_media_stream_info,
    splice_topic_segments,
    extract_audio_for_transcription,
)

def test_build_ffmpeg_cut_command():
    cmd = build_ffmpeg_cut_command("input.mp4", 10.5, 25.0, "sub_1.mp4")
    assert cmd[0] == "ffmpeg"
    assert "-ss" in cmd
    assert "10.500" in cmd
    assert "-to" in cmd
    assert "25.000" in cmd
    assert "sub_1.mp4" in cmd

@patch("subprocess.run")
def test_splice_topic_segments_multi(mock_run, tmp_path):
    video = str(tmp_path / "input.mp4")
    out = str(tmp_path / "output.mp4")
    segments = [(1.0, 5.0), (12.0, 20.0), (30.0, 40.0)]

    splice_topic_segments(video, segments, out, temp_dir=str(tmp_path))
    # Single-pass filter_complex executes 1 ffmpeg process with zero subseg_*.mp4 files
    assert mock_run.call_count == 1
    cmd = mock_run.call_args[0][0]
    assert "-filter_complex" in cmd
    fg = cmd[cmd.index("-filter_complex") + 1]
    assert "concat=n=3:v=1:a=1" in fg
    assert "afade=" in fg
    assert not list(tmp_path.glob("subseg_*.mp4"))

@patch("subprocess.run")
def test_splice_topic_segments_single(mock_run, tmp_path):
    video = str(tmp_path / "input.mp4")
    out = str(tmp_path / "output.mp4")
    segments = [(1.0, 5.0)]

    splice_topic_segments(video, segments, out, temp_dir=str(tmp_path))
    assert mock_run.call_count == 1

@patch("subprocess.run")
def test_extract_audio_for_transcription(mock_run, tmp_path):
    video = str(tmp_path / "input.mp4")
    out_wav = str(tmp_path / "audio.wav")

    extract_audio_for_transcription(video, out_wav)
    assert mock_run.call_count == 1
    call_args = mock_run.call_args[0][0]
    assert call_args[0] == "ffmpeg"
    assert "-ar" in call_args
    assert "16000" in call_args

def test_build_ffmpeg_cut_command_hardware_encoder():
    """Verify build_ffmpeg_cut_command accepts hardware encoder options (h264_nvenc)."""
    cmd = build_ffmpeg_cut_command(
        "input.mp4", 10.5, 25.0, "sub_1.mp4",
        video_codec="h264_nvenc",
        preset="p1"
    )
    assert "-c:v" in cmd
    codec_idx = cmd.index("-c:v")
    assert cmd[codec_idx + 1] == "h264_nvenc"
    assert "-preset" in cmd
    preset_idx = cmd.index("-preset")
    assert cmd[preset_idx + 1] == "p1"
    assert "-b:v" in cmd

@patch("subprocess.run")
def test_splice_topic_segments_supports_video_codec(mock_run, tmp_path):
    """Verify splice_topic_segments forwards video_codec into single-pass command."""
    video = str(tmp_path / "input.mp4")
    out = str(tmp_path / "output.mp4")
    segments = [(1.0, 5.0), (12.0, 20.0)]

    splice_topic_segments(video, segments, out, temp_dir=str(tmp_path), video_codec="h264_nvenc")
    assert mock_run.call_count == 1
    cmd = mock_run.call_args[0][0]
    assert "-c:v" in cmd
    assert cmd[cmd.index("-c:v") + 1] == "h264_nvenc"


def test_build_ffmpeg_cut_command_custom_nvenc_preset():
    """Verify build_ffmpeg_cut_command uses custom preset with h264_nvenc."""
    cmd = build_ffmpeg_cut_command(
        "input.mp4", 5.0, 15.0, "sub.mp4",
        video_codec="h264_nvenc",
        preset="p4"
    )
    assert "-c:v" in cmd
    assert cmd[cmd.index("-c:v") + 1] == "h264_nvenc"
    assert "-preset" in cmd
    assert cmd[cmd.index("-preset") + 1] == "p4"
    assert "-b:v" in cmd
    assert cmd[cmd.index("-b:v") + 1] == "5M"


def test_build_ffmpeg_cut_command_fallback_codec_and_preset():
    """Verify build_ffmpeg_cut_command handles software fallback codec and preset."""
    cmd = build_ffmpeg_cut_command(
        "input.mp4", 0.0, 10.0, "out.mp4",
        video_codec="libx264",
        preset="veryfast"
    )
    assert "-c:v" in cmd
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert "-preset" in cmd
    assert cmd[cmd.index("-preset") + 1] == "veryfast"
    assert "-crf" in cmd
    assert cmd[cmd.index("-crf") + 1] == "18"


def test_build_ffmpeg_cut_command_default_fallback():
    """Verify build_ffmpeg_cut_command defaults to libx264 fast with crf 18 when unspecified."""
    cmd = build_ffmpeg_cut_command("input.mp4", 0.0, 10.0, "out.mp4")
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert cmd[cmd.index("-preset") + 1] == "fast"
    assert cmd[cmd.index("-crf") + 1] == "18"


@patch("subprocess.run")
def test_splice_topic_segments_forwards_custom_preset_and_codec(mock_run, tmp_path):
    """Verify splice_topic_segments forwards custom preset and video_codec in single pass."""
    video = str(tmp_path / "input.mp4")
    out = str(tmp_path / "output.mp4")
    segments = [(1.0, 5.0), (12.0, 20.0)]

    splice_topic_segments(
        video, segments, out,
        temp_dir=str(tmp_path),
        video_codec="h264_nvenc",
        preset="p5"
    )
    assert mock_run.call_count == 1
    cmd = mock_run.call_args[0][0]
    assert "-filter_complex" in cmd
    assert "concat=n=2:v=1:a=1" in cmd[cmd.index("-filter_complex") + 1]
    assert "-c:v" in cmd
    assert cmd[cmd.index("-c:v") + 1] == "h264_nvenc"
    assert "-preset" in cmd
    assert cmd[cmd.index("-preset") + 1] == "p5"
    assert "-c:a" in cmd
    assert cmd[cmd.index("-c:a") + 1] == "aac"


@patch("subprocess.run")
def test_splice_topic_segments_single_segment_forwards_codec_and_preset(mock_run, tmp_path):
    """Verify single slice forwarding to build_ffmpeg_cut_command."""
    video = str(tmp_path / "input.mp4")
    out = str(tmp_path / "output.mp4")

    splice_topic_segments(
        video, [(2.0, 8.0)], out,
        temp_dir=str(tmp_path),
        video_codec="h264_nvenc",
        preset="p2"
    )
    assert mock_run.call_count == 1
    cmd = mock_run.call_args[0][0]
    assert cmd[cmd.index("-c:v") + 1] == "h264_nvenc"
    assert cmd[cmd.index("-preset") + 1] == "p2"


def test_cut_segments_hardware_encoder_nvenc_and_fallback(tmp_path):
    """Verify cut_segments.cut passes detected video_codec to splice_topic_segments."""
    from scripts import cut_segments
    project_folder = str(tmp_path)
    (tmp_path / "input.mp4").write_bytes(b"dummy")

    segments_data = {
        "segments": [
            {
                "title": "Clip",
                "score": 90,
                "start_time": 0.0,
                "duration": 10.0,
                "segments_to_splice": [(0.0, 5.0), (10.0, 15.0)],
            }
        ]
    }

    # Test NVENC supported
    with patch("scripts.cut_segments.check_nvenc_support", return_value=True), \
         patch("scripts.smart_clipping.splice_topic_segments") as mock_splice, \
         patch("scripts.cut_json.cut_json_transcript"):
        cut_segments.cut(segments_data, project_folder=project_folder, skip_video=False)
        assert mock_splice.call_count == 1
        assert mock_splice.call_args[1]["video_codec"] == "h264_nvenc"

    # Test NVENC fallback to libx264
    with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
         patch("scripts.smart_clipping.splice_topic_segments") as mock_splice, \
         patch("scripts.cut_json.cut_json_transcript"):
        cut_segments.cut(segments_data, project_folder=project_folder, skip_video=False)
        assert mock_splice.call_count == 1
        assert mock_splice.call_args[1]["video_codec"] == "libx264"


def test_check_nvenc_support():
    """Verify check_nvenc_support returns True on nvenc support and False otherwise."""
    import subprocess
    from scripts.cut_segments import check_nvenc_support

    class MockCompletedProcess:
        def __init__(self, stdout):
            self.stdout = stdout

    with patch("subprocess.run", return_value=MockCompletedProcess(" V..... h264_nvenc NVIDIA NVENC H.264 encoder")):
        assert check_nvenc_support() is True

    with patch("subprocess.run", return_value=MockCompletedProcess(" V..... libx264 libx264 H.264 / AVC")):
        assert check_nvenc_support() is False

    with patch("subprocess.run", side_effect=FileNotFoundError):
        assert check_nvenc_support() is False


def test_normalize_splice_intervals_merges_snap_margin_overlaps():
    from scripts.smart_clipping import normalize_splice_intervals

    merged = normalize_splice_intervals(
        [(1.0, 5.05), (4.95, 10.0)],
        min_duration=5.0,
        max_duration=90.0,
    )
    assert merged == [(1.0, 10.0)]

    touching = normalize_splice_intervals(
        [(1.0, 4.0), (4.0, 8.0), (8.0, 11.0)],
        min_duration=5.0,
        max_duration=90.0,
    )
    assert touching == [(1.0, 11.0)]


def test_normalize_splice_intervals_preserves_cold_open_and_clips_duplicate_overlap():
    from scripts.smart_clipping import normalize_splice_intervals

    # Cold-open hook (45..50) first, core (10..30), payoff (42..48) overlapping hook -> payoff clipped to (42..45)
    normalized = normalize_splice_intervals(
        [(45.0, 50.0), (10.0, 30.0), (42.0, 48.0)],
        min_duration=15.0,
        max_duration=90.0,
    )
    assert normalized == [(45.0, 50.0), (10.0, 30.0), (42.0, 45.0)]


def test_normalize_splice_intervals_enforces_min_and_max_duration():
    from scripts.smart_clipping import normalize_splice_intervals

    # Exceeds max_duration=30s -> trimmed from tail down to <= 30s
    words = [
        {"word": "awal", "start": 0.0, "end": 5.0},
        {"word": "tengah", "start": 10.0, "end": 18.0},
        {"word": "akhir.", "start": 20.0, "end": 24.5},
        {"word": "kepanjangan", "start": 25.0, "end": 35.0},
    ]
    trimmed = normalize_splice_intervals(
        [(0.0, 10.0), (20.0, 45.0)],
        min_duration=10.0,
        max_duration=30.0,
        words=words,
    )
    total_trimmed = sum(e - s for s, e in trimmed)
    assert total_trimmed <= 30.0
    assert trimmed[-1][1] <= 40.0

    # Shorter than min_duration=15s -> extended forward up to max_media_end=22.0, then prepended toward 0.0
    extended = normalize_splice_intervals(
        [(5.0, 10.0), (15.0, 20.0)],
        min_duration=15.0,
        max_duration=90.0,
        max_media_end=22.0,
    )
    total_extended = sum(e - s for s, e in extended)
    assert total_extended == pytest.approx(15.0, abs=0.01)
    assert extended[-1][1] <= 22.0
    assert extended[0][0] >= 0.0


def test_run_smart_clipping_pipeline_multi_core_and_continuous_cold_open(tmp_path):
    import json
    from scripts.smart_clipping import run_smart_clipping_pipeline

    llm_resp = json.dumps({
        "topics": [{
            "title": "Cold Open Multi Core",
            "score": 92,
            "segments": {
                "hook": {"start_time": 45.0, "end_time": 50.0, "text": "Cold open hook."},
                "core": [
                    {"start_time": 25.0, "end_time": 35.0, "text": "Core two."},
                    {"start_time": 10.0, "end_time": 20.0, "text": "Core one."},
                ],
                "payoff": {"start_time": 40.0, "end_time": 47.0, "text": "Payoff."},
            }
        }]
    })

    with patch("scripts.create_viral_segments.load_transcript", return_value=[]), \
         patch("scripts.create_viral_segments.preprocess_transcript_for_ai", return_value="dummy"), \
         patch("scripts.smart_clipping.query_ai_backend", return_value=llm_resp), \
         patch("scripts.smart_clipping.compute_audio_energy_score", return_value=80.0):
        splice_res = run_smart_clipping_pipeline(
            project_folder=str(tmp_path),
            min_duration=15.0,
            max_duration=90.0,
            mode="splice",
            remove_dead_air=False,
        )
        seg = splice_res["segments"][0]
        # Hook first, ordered cores, payoff clipped against cold-open hook (40..45)
        assert seg["segments_to_splice"] == [(45.0, 50.0), (10.0, 20.0), (25.0, 35.0), (40.0, 45.0)]
        assert seg["duration"] == pytest.approx(30.0, abs=0.01)

        cont_res = run_smart_clipping_pipeline(
            project_folder=str(tmp_path),
            min_duration=15.0,
            max_duration=90.0,
            mode="continuous",
            remove_dead_air=False,
        )
        cont_seg = cont_res["segments"][0]
        assert cont_seg["segments_to_splice"] == [(10.0, 50.0)]
        assert cont_seg["start_time"] == 10.0
        assert cont_seg["end_time"] == 50.0


def test_normalize_splice_intervals_skips_non_numeric_and_inverted_bounds():
    from scripts.smart_clipping import normalize_splice_intervals

    assert normalize_splice_intervals([]) == []
    assert normalize_splice_intervals([(10.0, 5.0), (5.0, 5.0)]) == []

    cleaned = normalize_splice_intervals(
        [("bad", 10.0), (None, 5.0), (1.0,), (20.0, 10.0), (5.0, 5.0), (-2.0, 15.0)],
        min_duration=10.0,
        max_duration=90.0,
    )
    assert cleaned == [(0.0, 15.0)]


def test_normalize_splice_intervals_tail_trim_resnaps_to_word_and_pops_tiny_tail():
    from scripts.smart_clipping import normalize_splice_intervals

    # Last slice target_end=40.0; word "selesai." ends at 38.8 (+0.05 = 38.85, Tier 0)
    # vs closer plain word "terus" at 39.7 (+0.05 = 39.75, Tier 2) -> prefers Tier 0 38.85 <= 40.0
    words = [
        {"word": "Mulai.", "start": 20.0, "end": 21.0},
        {"word": "selesai.", "start": 38.0, "end": 38.8},
        {"word": "terus", "start": 39.0, "end": 39.7},
        {"word": "lagi", "start": 39.8, "end": 41.0},
    ]
    trimmed = normalize_splice_intervals(
        [(0.0, 10.0), (20.0, 45.0)],
        min_duration=10.0,
        max_duration=30.0,
        words=words,
    )
    assert trimmed == [(0.0, 10.0), (20.0, 38.85)]
    assert sum(e - s for s, e in trimmed) <= 30.0

    # Trailing slice whose remaining_dur < min_slice_duration (0.3s) is popped cleanly
    popped = normalize_splice_intervals(
        [(0.0, 29.9), (40.0, 50.0)],
        min_duration=10.0,
        max_duration=30.0,
    )
    assert popped == [(0.0, 29.9)]


def test_normalize_splice_intervals_shortfall_and_cold_open_extension():
    from scripts.smart_clipping import normalize_splice_intervals

    # Unresolvable shortfall: media ends at 10.0, total reaches 8.0 < min_duration=15.0 without inventing > max_media_end
    shortfall = normalize_splice_intervals(
        [(1.0, 4.0), (6.0, 9.0)],
        min_duration=15.0,
        max_duration=90.0,
        max_media_end=10.0,
    )
    assert shortfall == [(0.0, 4.0), (6.0, 10.0)]
    assert sum(e - s for s, e in shortfall) == pytest.approx(8.0, abs=0.01)

    # Cold-open bounded extension must not cross into earlier cold-open hook at 45.0
    cold_ext = normalize_splice_intervals(
        [(45.0, 48.0), (10.0, 12.0)],
        min_duration=15.0,
        max_duration=90.0,
        max_media_end=50.0,
    )
    assert cold_ext == [(45.0, 48.0), (10.0, 22.0)]
    assert sum(e - s for s, e in cold_ext) == pytest.approx(15.0, abs=0.01)

    # Incoming interval spanning an earlier cold-open slice splits without duplicating covered frames
    split = normalize_splice_intervals(
        [(45.0, 50.0), (40.0, 60.0)],
        min_duration=15.0,
        max_duration=90.0,
    )
    assert split == [(45.0, 50.0), (40.0, 45.0), (50.0, 60.0)]


@patch("subprocess.run")
def test_splice_topic_segments_silent_video_no_audio(mock_run, tmp_path):
    video = str(tmp_path / "silent.mp4")
    out = str(tmp_path / "out.mp4")
    segments = [(1.0, 4.0), (8.0, 12.0)]

    splice_topic_segments(video, segments, out, temp_dir=str(tmp_path), has_audio=False)
    assert mock_run.call_count == 1
    cmd = mock_run.call_args[0][0]
    fg = cmd[cmd.index("-filter_complex") + 1]
    assert "concat=n=2:v=1:a=0[outv]" in fg
    assert "[0:a]" not in fg
    assert "[outa]" not in fg
    assert "-an" in cmd
    assert "-c:a" not in cmd

    cut_cmd = build_ffmpeg_cut_command(video, 1.0, 4.0, out, has_audio=False)
    assert "-an" in cut_cmd
    assert "-c:a" not in cut_cmd


def test_probe_media_stream_info_mock_and_silent_fallback(tmp_path):
    missing = str(tmp_path / "missing.mp4")
    assert probe_media_stream_info(missing)["has_audio"] is True

    real_file = tmp_path / "vid.mp4"
    real_file.write_bytes(b"0123456789")

    # Mocked non-str stdout falls back safely to has_audio=True
    with patch("subprocess.run") as mock_run:
        assert probe_media_stream_info(str(real_file))["has_audio"] is True
        assert mock_run.call_count == 1

    # Valid ffprobe JSON without audio stream reports has_audio=False and video metadata
    class _Proc:
        returncode = 0
        stdout = '{"streams": [{"codec_type": "video", "width": 1280, "height": 720, "sample_aspect_ratio": "1:1"}]}'

    with patch("subprocess.run", return_value=_Proc()):
        info = probe_media_stream_info(str(real_file))
        assert info == {"has_audio": False, "width": 1280, "height": 720, "sar": "1:1"}


@patch("subprocess.run")
def test_splice_topic_segments_chunked_fallback_high_slice_count(mock_run, tmp_path):
    video = str(tmp_path / "long.mp4")
    out = str(tmp_path / "out.mp4")
    segments = [(float(i * 2), float(i * 2 + 1)) for i in range(25)]

    splice_topic_segments(video, segments, out, has_audio=True, max_slices_per_pass=10)
    # 25 slices with max_slices_per_pass=10 -> 3 chunks + 1 concat = 4 calls
    assert mock_run.call_count == 4
    concat_cmd = mock_run.call_args_list[-1][0][0]
    assert "-f" in concat_cmd and concat_cmd[concat_cmd.index("-f") + 1] == "concat"
    assert "-c" in concat_cmd and concat_cmd[concat_cmd.index("-c") + 1] == "copy"
    # Auto-created temp_splice_* directory is cleaned up
    assert not list(tmp_path.glob("temp_splice_*"))


@patch("subprocess.run")
def test_splice_topic_segments_filter_script_fallback_long_command(mock_run, tmp_path):
    video = str(tmp_path / "input_source_video.mp4")
    out = str(tmp_path / "out.mp4")
    # 250 slices in one pass exceeds the 24000-char command length threshold
    segments = [(float(i * 2), float(i * 2 + 1)) for i in range(250)]

    splice_topic_segments(video, segments, out, has_audio=True, max_slices_per_pass=300)
    assert mock_run.call_count == 1
    cmd = mock_run.call_args[0][0]
    assert "-filter_complex_script" in cmd
    assert "-filter_complex" not in cmd
    assert not list(tmp_path.glob("temp_splice_*"))


def test_build_ffmpeg_splice_command_punch_in_zoom():
    cmd = build_ffmpeg_splice_command(
        "input.mp4",
        [(0.0, 2.0), (5.0, 7.0), (10.0, 12.0)],
        "out.mp4",
        punch_in_zoom=True,
        punch_in_scale=1.08,
        video_width=1920,
        video_height=1080,
        video_sar="1:1",
    )
    fg = cmd[cmd.index("-filter_complex") + 1]
    assert "[0:v]trim=duration=2.000,setpts=PTS-STARTPTS,setsar=1/1[v0]" in fg
    assert "crop=w='trunc(iw/1.0800/2)*2':h='trunc(ih/1.0800/2)*2'" in fg
    assert "scale=1920:1080:flags=lanczos,setsar=1/1[v1]" in fg
    assert "[2:v]trim=duration=2.000,setpts=PTS-STARTPTS,setsar=1/1[v2]" in fg

    # Fallback when video_width/height unavailable must never emit scale=None:None
    cmd_no_dims = build_ffmpeg_splice_command(
        "input.mp4",
        [(0.0, 2.0), (5.0, 7.0)],
        "out.mp4",
        punch_in_zoom=True,
    )
    fg_no_dims = cmd_no_dims[cmd_no_dims.index("-filter_complex") + 1]
    assert "None" not in fg_no_dims
    assert "setsar=1/1[v1]" in fg_no_dims


def test_build_ffmpeg_splice_command_j_cut_clamps_near_zero_and_gap():
    cmd = build_ffmpeg_splice_command(
        "input.mp4",
        [(10.0, 12.0), (0.05, 2.05), (5.0, 7.0)],
        "out.mp4",
        j_cut_sec=0.20,
        l_cut_sec=0.15,
    )
    # Cold open second slice s_1=0.05 clamps eff_j_1 <= 0.05 so in_start >= 0.000
    ss_indices = [idx for idx, tok in enumerate(cmd) if tok == "-ss"]
    in_starts = [float(cmd[idx + 1]) for idx in ss_indices]
    assert all(st >= 0.0 for st in in_starts)
    assert in_starts[1] == pytest.approx(0.0, abs=1e-6)

    fg = cmd[cmd.index("-filter_complex") + 1]
    assert "concat=n=3:v=1:a=0[outv]" in fg
    assert "adelay=0:all=1" not in fg
    assert "adelay=" in fg
    assert "amix=inputs=3:duration=longest:normalize=0,atrim=duration=6.000,asetpts=PTS-STARTPTS[outa]" in fg


def test_cut_segments_forwards_transition_options(tmp_path):
    from scripts import cut_segments

    project_folder = str(tmp_path)
    (tmp_path / "input.mp4").write_bytes(b"dummy")
    segments_data = {
        "segments": [
            {
                "title": "Styled Clip",
                "score": 90,
                "start_time": 0.0,
                "duration": 10.0,
                "segments_to_splice": [(0.0, 5.0), (10.0, 15.0)],
                "punch_in_zoom": True,
                "j_cut_sec": 0.15,
            }
        ]
    }
    with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
         patch("scripts.smart_clipping.splice_topic_segments") as mock_splice, \
         patch("scripts.cut_json.cut_json_transcript"):
        cut_segments.cut(
            segments_data,
            project_folder=project_folder,
            skip_video=False,
            audio_fade_ms=25.0,
        )
        mock_splice.assert_called_once()
        _, kwargs = mock_splice.call_args
        assert kwargs["audio_fade_ms"] == 25.0
        assert kwargs["punch_in_zoom"] is True
        assert kwargs["j_cut_sec"] == 0.15
        assert "l_cut_sec" not in kwargs


def test_build_ffmpeg_splice_command_audio_fade_zero_and_tiny_slice_clamping():
    cmd_no_fade = build_ffmpeg_splice_command(
        "input.mp4",
        [(0.0, 2.0), (4.0, 6.0)],
        "out.mp4",
        audio_fade_ms=0.0,
    )
    fg_no_fade = cmd_no_fade[cmd_no_fade.index("-filter_complex") + 1]
    assert "afade=" not in fg_no_fade
    assert "concat=n=2:v=1:a=1[outv][outa]" in fg_no_fade

    # Tiny slice (0.06s): 50ms fade clamps to 0.06 * 0.25 = 0.015s;
    # ultra-tiny slice (0.01s): 0.01 * 0.25 = 0.0025s < 0.005s -> afade skipped on slice 1
    cmd_tiny = build_ffmpeg_splice_command(
        "input.mp4",
        [(0.0, 0.06), (1.0, 1.01), (2.0, 4.0)],
        "out.mp4",
        audio_fade_ms=50.0,
    )
    fg_tiny = cmd_tiny[cmd_tiny.index("-filter_complex") + 1]
    parts = fg_tiny.split(";")
    a0_part = next(p for p in parts if p.endswith("[a0]"))
    a1_part = next(p for p in parts if p.endswith("[a1]"))
    assert "afade=t=out:st=0.045:d=0.015:curve=qsin" in a0_part
    assert "afade=" not in a1_part


def test_splice_topic_segments_cleans_temp_dir_on_error(tmp_path):
    import subprocess

    video = str(tmp_path / "long.mp4")
    out = str(tmp_path / "out.mp4")
    segments = [(float(i * 2), float(i * 2 + 1)) for i in range(12)]

    with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "ffmpeg")):
        with pytest.raises(subprocess.CalledProcessError):
            splice_topic_segments(video, segments, out, has_audio=True, max_slices_per_pass=5)

    assert not list(tmp_path.glob("temp_splice_*"))


def test_build_ffmpeg_splice_command_punch_in_zoom_offset_scale_clamp_and_sar():
    # slice_index_offset=3 -> slice 0 (global 3, odd) zooms; slice 1 (global 4, even) does not
    cmd = build_ffmpeg_splice_command(
        "input.mp4",
        [(0.0, 2.0), (5.0, 7.0)],
        "out.mp4",
        punch_in_zoom=True,
        punch_in_scale=2.0,  # clamps to 1.35
        video_width=1280,
        video_height=720,
        video_sar="4:3",
        slice_index_offset=3,
    )
    fg = cmd[cmd.index("-filter_complex") + 1]
    parts = fg.split(";")
    v0 = next(p for p in parts if p.endswith("[v0]"))
    v1 = next(p for p in parts if p.endswith("[v1]"))
    assert "crop=w='trunc(iw/1.3500/2)*2':h='trunc(ih/1.3500/2)*2'" in v0
    assert "scale=1280:720:flags=lanczos,setsar=4/3[v0]" in v0
    assert "crop=" not in v1
    assert "setsar=4/3[v1]" in v1

    # punch_in_scale <= 1.0 clamps to 1.0 -> no crop emitted
    cmd_min = build_ffmpeg_splice_command(
        "input.mp4",
        [(0.0, 2.0), (5.0, 7.0)],
        "out.mp4",
        punch_in_zoom=True,
        punch_in_scale=0.8,
        video_width=1280,
        video_height=720,
    )
    fg_min = cmd_min[cmd_min.index("-filter_complex") + 1]
    assert "crop=" not in fg_min


def test_splice_topic_segments_chunked_punch_in_zoom_preserves_slice_offset(tmp_path):
    video = str(tmp_path / "src.mp4")
    out = str(tmp_path / "out.mp4")
    segments = [(float(i * 2), float(i * 2 + 1)) for i in range(5)]
    fake_info = {"has_audio": True, "width": 1920, "height": 1080, "sar": "1:1"}

    with patch("scripts.smart_clipping.probe_media_stream_info", return_value=fake_info), \
         patch("subprocess.run") as mock_run:
        splice_topic_segments(
            video,
            segments,
            out,
            punch_in_zoom=True,
            max_slices_per_pass=3,
        )
        # 5 slices with max_slices_per_pass=3 -> chunk 0 (3 slices) + chunk 1 (2 slices) + concat = 3
        assert mock_run.call_count == 3
        chunk0_cmd = mock_run.call_args_list[0][0][0]
        chunk1_cmd = mock_run.call_args_list[1][0][0]
        fg0 = chunk0_cmd[chunk0_cmd.index("-filter_complex") + 1]
        fg1 = chunk1_cmd[chunk1_cmd.index("-filter_complex") + 1]

        # Chunk 0 (offset=0): v0 even, v1 odd (zoomed), v2 even
        assert "crop=" not in next(p for p in fg0.split(";") if p.endswith("[v0]"))
        assert "crop=" in next(p for p in fg0.split(";") if p.endswith("[v1]"))
        assert "crop=" not in next(p for p in fg0.split(";") if p.endswith("[v2]"))

        # Chunk 1 (offset=3): v0 is global slice 3 (odd -> zoomed), v1 is global slice 4 (even)
        assert "crop=" in next(p for p in fg1.split(";") if p.endswith("[v0]"))
        assert "crop=" not in next(p for p in fg1.split(";") if p.endswith("[v1]"))
    assert not list(tmp_path.glob("temp_splice_*"))


def test_build_ffmpeg_splice_command_jl_cut_gap_duration_media_limits_and_l_only():
    # L-cut only + 0.25*L duration clamp + gap clamp + media_duration clamp
    # Slice 0: (1.0, 1.4) L=0.4 (0.25*L=0.10); Slice 1: (1.44, 3.0) gap=0.04 -> eff_l_0 clamped to 0.04
    cmd = build_ffmpeg_splice_command(
        "input.mp4",
        [(1.0, 1.4), (1.44, 3.0), (5.0, 7.0)],
        "out.mp4",
        j_cut_sec=0.0,
        l_cut_sec=0.25,
        media_duration=5.05,
    )
    t_indices = [idx for idx, tok in enumerate(cmd) if tok == "-t"]
    in_durs = [float(cmd[idx + 1]) for idx in t_indices]
    # Slice 0 core=0.40 + clamped eff_l_0=0.04 -> 0.44
    assert in_durs[0] == pytest.approx(0.44, abs=1e-6)
    # Slice 1 core=1.56 + eff_l_1 clamped by 0.25*L=0.39, gap=2.0, media_duration=5.05-3.0=2.05 -> 0.25
    assert in_durs[1] == pytest.approx(1.81, abs=1e-6)
    # Slice 2 is last -> eff_l_2=0.0 -> 2.00
    assert in_durs[2] == pytest.approx(2.00, abs=1e-6)

    fg = cmd[cmd.index("-filter_complex") + 1]
    assert "adelay=400:all=1" in fg
    assert "adelay=1960:all=1" in fg
    assert "amix=inputs=3:duration=longest:normalize=0,atrim=duration=3.960,asetpts=PTS-STARTPTS[outa]" in fg


def test_cut_segments_forwards_response_level_opts_and_scale(tmp_path):
    from scripts import cut_segments

    project_folder = str(tmp_path)
    (tmp_path / "input.mp4").write_bytes(b"dummy")
    segments_data = {
        "l_cut_sec": 0.12,
        "punch_in_scale": 1.20,
        "segments": [
            {
                "title": "Response Opts Clip",
                "score": 85,
                "start_time": 0.0,
                "duration": 10.0,
                "segments_to_splice": [(0.0, 5.0), (10.0, 15.0)],
            }
        ],
    }
    with patch("scripts.cut_segments.check_nvenc_support", return_value=False), \
         patch("scripts.smart_clipping.splice_topic_segments") as mock_splice, \
         patch("scripts.cut_json.cut_json_transcript"):
        cut_segments.cut(
            segments_data,
            project_folder=project_folder,
            skip_video=False,
            punch_in_scale=1.15,
        )
        _, kwargs = mock_splice.call_args
        assert kwargs["l_cut_sec"] == 0.12
        assert kwargs["punch_in_scale"] == 1.15


