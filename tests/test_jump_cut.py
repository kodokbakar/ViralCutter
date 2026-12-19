import json
import math
import os
import struct
import wave
from unittest.mock import patch

import pytest
from scripts import smart_clipping
from scripts.smart_clipping import remove_dead_air_from_segment

WORDS_WITH_PAUSE = [
    {"word": "Halo", "start": 1.0, "end": 1.5, "score": 0.95},
    {"word": "teman", "start": 1.6, "end": 2.0, "score": 0.92},
    # 1.5s silence gap between 2.0 and 3.5
    {"word": "hari", "start": 3.5, "end": 3.8, "score": 0.94},
    {"word": "ini", "start": 3.9, "end": 4.2, "score": 0.96},
]

def test_remove_dead_air_splits_on_long_silence():
    # Segment from 0.9 to 4.3 with a 1.5s pause between word 2 and word 3
    slices = remove_dead_air_from_segment(
        start_time=0.9,
        end_time=4.3,
        words=WORDS_WITH_PAUSE,
        silence_threshold=0.6,
        pad=0.08
    )
    # Should produce 2 active slices:
    # Slice 1: approx 0.9 to 2.08
    # Slice 2: approx 3.45 to 4.3
    assert len(slices) == 2
    s1, e1 = slices[0]
    s2, e2 = slices[1]
    assert s1 == pytest.approx(0.9, abs=0.05)
    assert e1 == pytest.approx(2.08, abs=0.05)
    assert s2 == pytest.approx(3.45, abs=0.05)
    assert e2 == pytest.approx(4.3, abs=0.05)
    # The gap between e1 and s2 (silence) was removed:
    assert s2 > e1

def test_remove_dead_air_keeps_normal_speech_continuous():
    normal_words = [
        {"word": "Halo", "start": 1.0, "end": 1.4, "score": 0.95},
        {"word": "semuanya", "start": 1.5, "end": 1.9, "score": 0.92},
        {"word": "selamat", "start": 2.0, "end": 2.4, "score": 0.90},
    ]
    slices = remove_dead_air_from_segment(
        start_time=0.9,
        end_time=2.5,
        words=normal_words,
        silence_threshold=0.6
    )
    assert len(slices) == 1
    assert slices[0][0] == pytest.approx(0.9, abs=0.05)
    assert slices[0][1] == pytest.approx(2.5, abs=0.05)

def test_remove_dead_air_empty_words_fallback():
    slices = remove_dead_air_from_segment(
        start_time=10.0,
        end_time=25.0,
        words=[],
        silence_threshold=0.6
    )
    assert len(slices) == 1
    assert slices[0] == (10.0, 25.0)


def _write_synthetic_wav(path, duration_sec: float, segments_amp):
    """
    Writes a 16kHz mono 16-bit PCM WAV with sine tones for specified (start, end, amp) ranges.
    amp is in 0.0..1.0.
    """
    sr = 16000
    n_samples = int(duration_sec * sr)
    samples = [0] * n_samples
    for s, e, amp in segments_amp:
        i0 = max(0, int(s * sr))
        i1 = min(n_samples, int(e * sr))
        peak = int(amp * 32000)
        for idx in range(i0, i1):
            samples[idx] = int(peak * math.sin(2.0 * math.pi * 440.0 * (idx / sr)))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(struct.pack(f"<{n_samples}h", *samples))


def test_remove_dead_air_target_pause_and_pad_compatibility():
    # Default target_pause=0.18 -> 0.09s padding each side
    slices_default = remove_dead_air_from_segment(
        start_time=0.9,
        end_time=4.3,
        words=WORDS_WITH_PAUSE,
        silence_threshold=0.6,
    )
    assert len(slices_default) == 2
    assert slices_default[0][1] == pytest.approx(2.09, abs=0.005)
    assert slices_default[1][0] == pytest.approx(3.41, abs=0.005)

    # Custom target_pause=0.30 -> 0.15s padding each side
    slices_custom = remove_dead_air_from_segment(
        start_time=0.9,
        end_time=4.3,
        words=WORDS_WITH_PAUSE,
        silence_threshold=0.6,
        target_pause=0.30,
    )
    assert len(slices_custom) == 2
    assert slices_custom[0][1] == pytest.approx(2.15, abs=0.005)
    assert slices_custom[1][0] == pytest.approx(3.35, abs=0.005)

    # Explicit non-default pad=0.20 with default target_pause honors pad=0.20
    slices_pad = remove_dead_air_from_segment(
        start_time=0.9,
        end_time=4.3,
        words=WORDS_WITH_PAUSE,
        silence_threshold=0.6,
        pad=0.20,
    )
    assert len(slices_pad) == 2
    assert slices_pad[0][1] == pytest.approx(2.20, abs=0.005)
    assert slices_pad[1][0] == pytest.approx(3.30, abs=0.005)

    # Does NOT split when silence_threshold < gap <= target_pause (never overlaps)
    short_gap_words = [
        {"word": "One", "start": 1.0, "end": 1.5},
        {"word": "Two", "start": 1.75, "end": 2.3},
    ]
    no_split = remove_dead_air_from_segment(
        start_time=0.9,
        end_time=2.5,
        words=short_gap_words,
        silence_threshold=0.15,
        target_pause=0.30,
    )
    assert no_split == [(0.9, 2.5)]


def test_remove_dead_air_audio_energy_guard_preserves_burst_and_cuts_silence(tmp_path):
    wav_path = tmp_path / "audio_16k.wav"
    words = [
        {"word": "Start", "start": 0.5, "end": 1.2},
        # Gap 1 (1.2..2.7, 1.5s): contains 0.4s audible burst (~0.3x speech) -> MUST keep
        {"word": "Middle", "start": 2.7, "end": 3.5},
        # Gap 2 (3.5..5.0, 1.5s): true silence -> MUST cut
        {"word": "End", "start": 5.0, "end": 5.8},
    ]
    _write_synthetic_wav(
        wav_path,
        duration_sec=6.2,
        segments_amp=[
            (0.5, 1.2, 0.6),
            (1.7, 2.1, 0.2),  # 0.4s audible non-speech burst (e.g., laugh/sigh)
            (2.7, 3.5, 0.6),
            (5.0, 5.8, 0.6),
        ],
    )

    slices = remove_dead_air_from_segment(
        start_time=0.4,
        end_time=6.0,
        words=words,
        silence_threshold=0.6,
        target_pause=0.18,
        audio_path=str(wav_path),
    )
    assert len(slices) == 2
    # First slice spans across the preserved audible gap through "Middle"
    assert slices[0] == (0.4, pytest.approx(3.59, abs=0.01))
    assert slices[1] == (pytest.approx(4.91, abs=0.01), 6.0)


def test_remove_dead_air_audio_energy_guard_ignores_single_frame_click(tmp_path):
    wav_path = tmp_path / "click_16k.wav"
    _write_synthetic_wav(
        wav_path,
        duration_sec=4.5,
        segments_amp=[
            (1.0, 2.0, 0.6),
            (2.62, 2.68, 0.5),  # Single <100ms transient click inside 1.5s gap
            (3.5, 4.2, 0.6),
        ],
    )
    slices = remove_dead_air_from_segment(
        start_time=0.9,
        end_time=4.3,
        words=WORDS_WITH_PAUSE,
        silence_threshold=0.6,
        target_pause=0.18,
        audio_path=str(wav_path),
        min_burst_frames=2,
    )
    assert len(slices) == 2


def test_remove_dead_air_missing_or_dummy_audio_skips_subprocess(tmp_path):
    dummy_mp4 = tmp_path / "dummy.mp4"
    dummy_mp4.write_bytes(b"fake video content")

    with patch("subprocess.run") as mock_run:
        slices_missing = remove_dead_air_from_segment(
            0.9, 4.3, WORDS_WITH_PAUSE, audio_path=str(tmp_path / "nope.wav")
        )
        slices_dummy = remove_dead_air_from_segment(
            0.9, 4.3, WORDS_WITH_PAUSE, audio_path=str(dummy_mp4)
        )
        assert len(slices_missing) == 2
        assert len(slices_dummy) == 2
        mock_run.assert_not_called()


def test_run_smart_clipping_pipeline_computes_rms_once_and_cli_flags_declared(tmp_path):
    wav_path = tmp_path / "audio_16k.wav"
    _write_synthetic_wav(
        wav_path,
        duration_sec=22.0,
        segments_amp=[(1.0, 4.0, 0.6), (6.0, 9.0, 0.6), (11.0, 19.0, 0.6)],
    )
    transcript = {
        "segments": [
            {
                "start": 1.0,
                "end": 19.0,
                "text": "One two three four five six",
                "words": [
                    {"word": "One", "start": 1.0, "end": 3.5},
                    {"word": "two", "start": 6.0, "end": 9.0},
                    {"word": "three", "start": 11.0, "end": 19.0},
                ],
            }
        ]
    }
    (tmp_path / "input.json").write_text(json.dumps(transcript), encoding="utf-8")

    llm_resp = json.dumps({
        "topics": [
            {
                "title": "Topic A",
                "score": 90,
                "segments": {
                    "hook": {"start_time": 1.0, "end_time": 4.0, "text": "One"},
                    "core": {"start_time": 6.0, "end_time": 19.0, "text": "two three"},
                },
            },
            {
                "title": "Topic B",
                "score": 88,
                "segments": {
                    "hook": {"start_time": 11.0, "end_time": 14.0, "text": "three"},
                    "core": {"start_time": 14.0, "end_time": 19.0, "text": "three"},
                },
            },
        ]
    })

    from scripts import gaming_audio_detector
    with patch("scripts.create_viral_segments.load_transcript", return_value=[]), \
         patch("scripts.create_viral_segments.preprocess_transcript_for_ai", return_value="dummy"), \
         patch("scripts.smart_clipping.query_ai_backend", return_value=llm_resp), \
         patch("scripts.smart_clipping.compute_audio_energy_score", return_value=80.0), \
         patch.object(
             gaming_audio_detector,
             "extract_audio_rms_curve",
             wraps=gaming_audio_detector.extract_audio_rms_curve,
         ) as spy_rms:
        res = smart_clipping.run_smart_clipping_pipeline(
            project_folder=str(tmp_path),
            min_duration=5.0,
            max_duration=60.0,
            remove_dead_air=True,
            target_pause=0.18,
            audio_energy_guard=True,
        )
        assert len(res["segments"]) >= 1
        assert spy_rms.call_count == 1

    # Verify new CLI flags are defined in main_improved.py without triggering heavy imports
    main_src = open(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "main_improved.py"),
        "r",
        encoding="utf-8",
    ).read()
    for flag in (
        "--smart-target-pause",
        "--smart-audio-energy-guard",
        "--smart-audio-fade-ms",
        "--smart-punch-in-zoom",
        "--smart-j-cut",
        "--smart-l-cut",
    ):
        assert flag in main_src


def test_run_smart_clipping_pipeline_guard_disabled_and_forwards_transitions(tmp_path):
    wav_path = tmp_path / "audio_16k.wav"
    _write_synthetic_wav(
        wav_path,
        duration_sec=10.0,
        segments_amp=[
            (1.0, 2.0, 0.6),
            (2.4, 3.0, 0.3),  # audible burst in gap; guard=False must still cut it
            (3.5, 4.5, 0.6),
        ],
    )
    (tmp_path / "input.mp4").write_bytes(b"fake video content")
    transcript = {
        "segments": [
            {
                "start": 1.0,
                "end": 4.5,
                "text": "Start end",
                "words": [
                    {"word": "Start", "start": 1.0, "end": 2.0},
                    {"word": "end", "start": 3.5, "end": 4.5},
                ],
            }
        ]
    }
    (tmp_path / "input.json").write_text(json.dumps(transcript), encoding="utf-8")

    llm_resp = json.dumps({
        "topics": [
            {
                "title": "Transition Test",
                "score": 90,
                "segments": {
                    "hook": {"start_time": 1.0, "end_time": 4.5, "text": "Start end"},
                },
            }
        ]
    })

    from scripts import gaming_audio_detector
    with patch("scripts.create_viral_segments.load_transcript", return_value=[]), \
         patch("scripts.create_viral_segments.preprocess_transcript_for_ai", return_value="dummy"), \
         patch("scripts.smart_clipping.query_ai_backend", return_value=llm_resp), \
         patch("scripts.smart_clipping.compute_audio_energy_score", return_value=80.0), \
         patch("scripts.smart_clipping.splice_topic_segments") as mock_splice, \
         patch.object(
             gaming_audio_detector,
             "extract_audio_rms_curve",
             wraps=gaming_audio_detector.extract_audio_rms_curve,
         ) as spy_rms:
        res = smart_clipping.run_smart_clipping_pipeline(
            project_folder=str(tmp_path),
            min_duration=2.0,
            max_duration=60.0,
            remove_dead_air=True,
            silence_threshold=0.6,
            target_pause=0.18,
            audio_energy_guard=False,
            render_clips=True,
            audio_fade_ms=0.0,
            punch_in_zoom=True,
            punch_in_scale=1.12,
            j_cut_sec=0.12,
            l_cut_sec=0.08,
        )

        assert spy_rms.call_count == 0
        seg = res["segments"][0]
        assert len(seg["segments_to_splice"]) == 2
        assert seg["audio_fade_ms"] == 0.0
        assert seg["punch_in_zoom"] is True
        assert seg["punch_in_scale"] == 1.12
        assert seg["j_cut_sec"] == 0.12
        assert seg["l_cut_sec"] == 0.08

        mock_splice.assert_called_once()
        _, kwargs = mock_splice.call_args
        assert kwargs["audio_fade_ms"] == 0.0
        assert kwargs["punch_in_zoom"] is True
        assert kwargs["punch_in_scale"] == 1.12
        assert kwargs["j_cut_sec"] == 0.12
        assert kwargs["l_cut_sec"] == 0.08

