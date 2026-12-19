import json
import os
import subprocess
import pytest
from scripts.cut_json import cut_json_transcript
from scripts.smart_clipping import (
    probe_media_stream_info,
    snap_narrative_topic_segments,
    splice_topic_segments,
)

def create_synthetic_video(output_path: str, duration: int = 15, include_audio: bool = True):
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi",
        "-i", f"testsrc=duration={duration}:size=320x240:rate=30",
    ]
    if include_audio:
        cmd.extend([
            "-f", "lavfi",
            "-i", f"sine=frequency=1000:duration={duration}",
        ])
    cmd.extend(["-c:v", "libx264"])
    if include_audio:
        cmd.extend(["-c:a", "aac"])
    cmd.append(output_path)
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

def test_smart_clipping_end_to_end(tmp_path):
    video_path = str(tmp_path / "test_long_video.mp4")
    create_synthetic_video(video_path, duration=15)
    assert os.path.exists(video_path)

    topic = {
        "title": "Synthetic Test Topic",
        "rationale": "Verify splicing",
        "target_duration": 8.0,
        "segments": {
            "hook": {"start_time": 1.0, "end_time": 3.0, "text": "Hook text"},
            "core": {"start_time": 5.0, "end_time": 8.0, "text": "Core text"},
            "payoff": {"start_time": 11.0, "end_time": 13.0, "text": "Payoff text"}
        }
    }

    words = [
        {"word": "Hook", "start": 0.95, "end": 1.5, "score": 0.9},
        {"word": "text", "start": 2.5, "end": 2.95, "score": 0.9},
        {"word": "Core", "start": 4.95, "end": 5.5, "score": 0.9},
        {"word": "text", "start": 7.5, "end": 7.95, "score": 0.9},
        {"word": "Payoff", "start": 10.95, "end": 11.5, "score": 0.9},
        {"word": "text", "start": 12.5, "end": 12.95, "score": 0.9},
    ]

    snapped = snap_narrative_topic_segments(topic, words, margin=0.05)
    hook = snapped["segments"]["hook"]
    core = snapped["segments"]["core"]
    payoff = snapped["segments"]["payoff"]

    segments_to_splice = [
        (hook["snapped_start"], hook["snapped_end"]),
        (core["snapped_start"], core["snapped_end"]),
        (payoff["snapped_start"], payoff["snapped_end"]),
    ]

    output_clip = str(tmp_path / "final_smart_clip.mp4")
    result_path = splice_topic_segments(video_path, segments_to_splice, output_clip)

    assert os.path.exists(result_path)
    assert os.path.getsize(result_path) > 1000

    # Probe duration of spliced output
    probe_cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        result_path
    ]
    res = subprocess.run(probe_cmd, capture_output=True, text=True, check=True)
    dur = float(res.stdout.strip())
    # Spliced segments: ~2.1s + ~3.1s + ~2.1s = ~7.3s
    assert 6.0 <= dur <= 9.0


def test_smart_clipping_e2e_single_pass_cold_open_punch_in_j_cut_and_subtitle_sync(tmp_path):
    video_path = str(tmp_path / "cold_open_src.mp4")
    create_synthetic_video(video_path, duration=14, include_audio=True)

    # Non-monotonic cold-open slice order: 2s + 2s + 3s = 7.0s
    segments_to_splice = [(11.0, 13.0), (1.0, 3.0), (5.0, 8.0)]
    output_clip = str(tmp_path / "cold_open_out.mp4")

    result_path = splice_topic_segments(
        video_path,
        segments_to_splice,
        output_clip,
        audio_fade_ms=20.0,
        punch_in_zoom=True,
        punch_in_scale=1.10,
        j_cut_sec=0.15,
        l_cut_sec=0.10,
    )
    assert os.path.exists(result_path)

    probe = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type,width,height",
            "-of", "json",
            result_path,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(probe.stdout)
    dur = float(info["format"]["duration"])
    assert dur == pytest.approx(7.0, abs=0.15)

    stream_types = {s["codec_type"] for s in info["streams"]}
    assert {"video", "audio"} <= stream_types
    v_stream = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert v_stream["width"] == 320
    assert v_stream["height"] == 240

    # Verify cut_json_transcript maps words cleanly to the 0..7s zero-drift timeline
    in_json = tmp_path / "input.json"
    out_json = tmp_path / "processed.json"
    in_json.write_text(
        json.dumps({
            "segments": [{
                "start": 0.0,
                "end": 14.0,
                "text": "core_word payoff_word",
                "words": [
                    {"word": "core_word", "start": 1.5, "end": 2.0},
                    {"word": "payoff_word", "start": 11.5, "end": 12.2},
                ],
            }]
        }),
        encoding="utf-8",
    )
    cut_json_transcript(str(in_json), str(out_json), 1.0, 13.0, segments_to_splice=segments_to_splice)
    sub_data = json.loads(out_json.read_text(encoding="utf-8"))
    words_out = {w["word"]: w for seg in sub_data["segments"] for w in seg.get("words", [])}
    assert words_out["payoff_word"]["start"] == pytest.approx(0.5, abs=0.02)
    assert words_out["core_word"]["start"] == pytest.approx(2.5, abs=0.02)


def test_smart_clipping_e2e_silent_video_only(tmp_path):
    video_path = str(tmp_path / "silent_src.mp4")
    create_synthetic_video(video_path, duration=10, include_audio=False)

    probed = probe_media_stream_info(video_path)
    assert probed["has_audio"] is False

    output_clip = str(tmp_path / "silent_out.mp4")
    result_path = splice_topic_segments(video_path, [(1.0, 3.0), (6.0, 8.0)], output_clip)
    assert os.path.exists(result_path)

    probe = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type",
            "-of", "json",
            result_path,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(probe.stdout)
    assert float(info["format"]["duration"]) == pytest.approx(4.0, abs=0.15)
    assert [s["codec_type"] for s in info["streams"]] == ["video"]


def test_smart_clipping_e2e_chunked_fallback_and_audio_fade_zero_real_ffmpeg(tmp_path):
    video_path = str(tmp_path / "chunk_src.mp4")
    create_synthetic_video(video_path, duration=9, include_audio=True)

    # 4 slices with max_slices_per_pass=3 forces chunk 0 (3 slices) + chunk 1 (1 trailing slice)
    segments_to_splice = [(0.5, 1.5), (2.5, 3.5), (4.5, 5.5), (6.5, 7.5)]
    output_clip = str(tmp_path / "chunk_out.mp4")

    result_path = splice_topic_segments(
        video_path,
        segments_to_splice,
        output_clip,
        audio_fade_ms=0.0,
        punch_in_zoom=True,
        punch_in_scale=1.10,
        max_slices_per_pass=3,
    )
    assert os.path.exists(result_path)
    assert not list(tmp_path.glob("temp_splice_*"))

    probe = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type,width,height",
            "-of", "json",
            result_path,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(probe.stdout)
    assert float(info["format"]["duration"]) == pytest.approx(4.0, abs=0.20)
    assert {"video", "audio"} <= {s["codec_type"] for s in info["streams"]}
    v_stream = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert v_stream["width"] == 320
    assert v_stream["height"] == 240

