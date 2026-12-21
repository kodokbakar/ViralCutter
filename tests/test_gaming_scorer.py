from pathlib import Path
import os
import json
import math
import pytest
from unittest.mock import patch, MagicMock

from scripts.gaming_scorer import (
    fuse_gaming_scores,
    apply_non_maximum_suppression,
    generate_gaming_windows,
    generate_gaming_hook_title,
    run_gaming_clipping_pipeline,
    refine_gaming_candidates_with_llm,
    _ensure_heuristic_titles,
)


def test_fuse_gaming_scores():
    audio_events = [{"timestamp": 30.0, "score": 80.0}]
    keyword_events = [{"timestamp": 30.0, "score": 90.0}]
    face_events = [{"timestamp": 30.0, "score": 70.0}]

    fused = fuse_gaming_scores(audio_events, keyword_events, face_events)
    assert len(fused) == 1
    # 80*0.5 + 70*0.3 + 90*0.2 = 79.0; with convergence boost (+15%): 79.0 * 1.15 = 90.9
    assert fused[0]["score"] == pytest.approx(90.9, abs=1.0)
    assert fused[0]["converged"] is True
    assert fused[0]["timestamp"] == 30.0


def test_fuse_gaming_scores_without_face():
    # When facecam is missing or score is 0: audio=0.70, kw=0.30
    audio_events = [{"timestamp": 25.0, "score": 80.0}]
    keyword_events = [{"timestamp": 25.0, "score": 60.0}]
    face_events = [{"timestamp": 25.0, "score": 0.0}]

    fused = fuse_gaming_scores(audio_events, keyword_events, face_events)
    assert len(fused) == 1
    # 80*0.7 + 60*0.3 = 74.0; with convergence boost (+15%): 74.0 * 1.15 = 85.1
    assert fused[0]["score"] == pytest.approx(85.1, abs=1.0)
    assert fused[0]["converged"] is True
    assert fused[0]["timestamp"] == 25.0

def test_fuse_gaming_scores_with_numpy_or_tuples():
    import numpy as np
    audio_events = [{"timestamp": 30.0, "score": 80.0}]
    keyword_events = tuple([{"timestamp": 30.0, "score": 90.0}])
    face_events = np.array([{"timestamp": 30.0, "score": 70.0}], dtype=object)

    fused = fuse_gaming_scores(audio_events, keyword_events, face_events)
    assert len(fused) == 1
    assert fused[0]["score"] == pytest.approx(90.9, abs=1.0)
    assert fused[0]["converged"] is True


def test_fuse_gaming_scores_edge_cases():
    # Empty inputs
    assert fuse_gaming_scores([], []) == []
    assert fuse_gaming_scores(None, None) == []

    # Corrupted / boolean / NaN / Inf inputs
    audio_events = [
        {"timestamp": True, "score": 80.0},  # True shouldn't be 1.0 timestamp
        {"timestamp": float("nan"), "score": 50.0},
        {"timestamp": 40.0, "score": float("inf")},
        "not_a_dict",
    ]
    fused = fuse_gaming_scores(audio_events, [])
    # Only valid timestamp is 40.0, score inf clamped or defaulted safely
    assert len(fused) <= 2


def test_fuse_gaming_scores_keyword_fallback_when_audio_empty():
    keyword_events = [{"timestamp": 45.0, "score": 85.0, "matched_words": ["clutch"]}]
    fused = fuse_gaming_scores([], keyword_events)
    assert len(fused) == 1
    assert fused[0]["timestamp"] == 45.0
    assert fused[0]["keywords"] == ["clutch"]


def test_apply_non_maximum_suppression():
    candidates = [
        {"timestamp": 100.0, "score": 95.0},
        {"timestamp": 110.0, "score": 85.0},  # Within 45s of 100.0, lower score -> suppress
        {"timestamp": 200.0, "score": 90.0},  # Independent
    ]
    kept = apply_non_maximum_suppression(candidates, radius_sec=45.0)
    assert len(kept) == 2
    assert kept[0]["timestamp"] == 100.0
    assert kept[1]["timestamp"] == 200.0


def test_apply_non_maximum_suppression_unsorted():
    # Unsorted input: higher score candidate appears later, NMS should still retain highest score
    candidates = [
        {"timestamp": 110.0, "score": 70.0},
        {"timestamp": 100.0, "score": 95.0},
    ]
    kept = apply_non_maximum_suppression(candidates, radius_sec=45.0)
    assert len(kept) == 1
    assert kept[0]["timestamp"] == 100.0
    assert kept[0]["score"] == 95.0


def test_apply_non_maximum_suppression_edge_cases():
    assert apply_non_maximum_suppression([]) == []
    assert apply_non_maximum_suppression(None) == []

    # Non-positive radius
    candidates = [
        {"timestamp": 10.0, "score": 90.0},
        {"timestamp": 12.0, "score": 80.0},
    ]
    kept = apply_non_maximum_suppression(candidates, radius_sec=0.0)
    assert len(kept) == 2

def test_apply_non_maximum_suppression_numpy_array():
    import numpy as np
    candidates = np.array([
        {"timestamp": 100.0, "score": 95.0},
        {"timestamp": 110.0, "score": 85.0},
    ], dtype=object)
    kept = apply_non_maximum_suppression(candidates, radius_sec=45.0)
    assert len(kept) == 1
    assert kept[0]["timestamp"] == 100.0

def test_generate_gaming_windows_numpy_array():
    import numpy as np
    peaks = np.array([{"timestamp": 50.0, "score": 88.0, "keywords": ["clutch"]}], dtype=object)
    windows = generate_gaming_windows(peaks, video_duration=120.0)
    assert len(windows) == 1
    assert windows[0]["score"] == 88


def test_generate_gaming_windows():
    # Peak at 50s. Pre-roll 18s -> start 32s. Post-roll 10s -> end 60s. Duration 28s.
    peaks = [{"timestamp": 50.0, "score": 88.0, "keywords": ["clutch"]}]
    windows = generate_gaming_windows(
        peaks,
        video_duration=120.0,
        min_duration=20.0,
        max_duration=60.0
    )
    assert len(windows) == 1
    w = windows[0]
    assert 30.0 <= w["start_time"] <= 35.0
    assert 58.0 <= w["end_time"] <= 62.0
    assert w["duration"] >= 20.0
    assert "hook_title" in w
    assert len(w["hook_title"].split()) >= 3
    assert "rubric" in w
    assert w["rubric"]["hook_strength"] <= 10.0
    assert w.get("keywords") == ["clutch"]

def test_generate_gaming_windows_boundary_clamping():
    # Peak at 5s, video duration 100s. Window must not start before 0.0 and duration >= 20.0
    peaks = [{"timestamp": 5.0, "score": 80.0}]
    windows = generate_gaming_windows(
        peaks,
        video_duration=100.0,
        min_duration=20.0,
        max_duration=60.0
    )
    assert len(windows) == 1
    assert windows[0]["start_time"] == 0.0
    assert windows[0]["duration"] >= 20.0
    assert windows[0]["end_time"] <= 100.0

    # Peak near end: 98s on a 100s video
    peaks_end = [{"timestamp": 98.0, "score": 85.0}]
    windows_end = generate_gaming_windows(
        peaks_end,
        video_duration=100.0,
        min_duration=20.0,
        max_duration=60.0
    )
    assert len(windows_end) == 1
    assert windows_end[0]["end_time"] == 100.0
    assert windows_end[0]["duration"] >= 20.0
    assert windows_end[0]["start_time"] <= 80.0


def test_generate_gaming_windows_short_video():
    # Video shorter than min_duration: clamped to video_duration
    peaks = [{"timestamp": 8.0, "score": 75.0}]
    windows = generate_gaming_windows(
        peaks,
        video_duration=15.0,
        min_duration=20.0,
        max_duration=60.0
    )
    assert len(windows) == 1
    assert windows[0]["start_time"] == 0.0
    assert windows[0]["end_time"] == 15.0
    assert windows[0]["duration"] == 15.0


def test_generate_gaming_hook_title():
    title_id = generate_gaming_hook_title(keywords=["anjir", "gila"], language="id")
    assert title_id == title_id.upper()
    assert 3 <= len(title_id.split()) <= 6

    title_en = generate_gaming_hook_title(keywords=["clutch"], language="en")
    assert title_en == title_en.upper()
    assert 3 <= len(title_en.split()) <= 6

    # Default / fallback language
    title_default = generate_gaming_hook_title(keywords=None, language="unknown")
    assert title_default == title_default.upper()
    assert 3 <= len(title_default.split()) <= 6

def test_generate_gaming_hook_title_numpy_array():
    import numpy as np
    kws = np.array(["clutch", "epic"])
    title = generate_gaming_hook_title(keywords=kws, language="en")
    assert title == title.upper()
    assert 3 <= len(title.split()) <= 6


def test_generate_gaming_windows_tuple_and_set_keywords():
    peaks = [
        {"timestamp": 40.0, "score": 80.0, "keywords": ("clutch", "gila")},
        {"timestamp": 80.0, "score": 85.0, "keywords": {"clutch", "epic"}},
    ]
    windows = generate_gaming_windows(peaks, video_duration=120.0)
    assert len(windows) == 2
    assert "hook_title" in windows[0]
    assert "hook_title" in windows[1]
    assert windows[0]["keywords"] == ["clutch", "gila"]
    assert set(windows[1]["keywords"]) == {"clutch", "epic"}
    assert isinstance(windows[1]["keywords"], list)


@patch("scripts.gaming_facecam_detector.detect_facecam_reactions")
@patch("scripts.gaming_keyword_detector.scan_shout_keywords")
@patch("scripts.gaming_audio_detector.detect_audio_events")
@patch("scripts.gaming_audio_detector.extract_audio_rms_curve")
def test_run_gaming_clipping_pipeline(mock_rms, mock_audio_ev, mock_kw, mock_face, tmp_path):
    mock_rms.return_value = ([0.1] * 100, 0.1, 0.02)
    mock_audio_ev.return_value = [
        {"timestamp": 30.0, "score": 85.0},
        {"timestamp": 90.0, "score": 75.0},
    ]
    mock_kw.return_value = [
        {"timestamp": 30.0, "score": 90.0, "matched_words": ["gila"]}
    ]
    mock_face.return_value = [
        {"timestamp": 30.0, "score": 80.0, "mar": 0.15, "motion_velocity": 12.0}
    ]

    project_folder = str(tmp_path / "proj")
    dummy_video = str(tmp_path / "game.mp4")
    with open(dummy_video, "w") as f:
        f.write("dummy")

    result = run_gaming_clipping_pipeline(
        video_path=dummy_video,
        project_folder=project_folder,
        transcript_words=[{"word": "gila", "start": 29.5, "end": 30.2}],
        video_duration=120.0,
        num_segments=2,
        language="id"
    )

    assert "segments" in result
    assert len(result["segments"]) == 2
    # Verify viral_segments.json was written to project_folder
    out_file = os.path.join(project_folder, "viral_segments.json")
    assert os.path.exists(out_file)
    with open(out_file, "r", encoding="utf-8") as f:
        saved_data = json.load(f)
    assert "segments" in saved_data
    assert len(saved_data["segments"]) == 2
    assert saved_data["segments"][0]["score"] > 0
    assert "hook_title" in saved_data["segments"][0]
    assert saved_data["segments"][0]["keywords"] == ["gila"]
    assert saved_data["segments"][1]["keywords"] == []


def test_run_gaming_clipping_pipeline_missing_video(tmp_path):
    project_folder = str(tmp_path / "proj_missing")
    result = run_gaming_clipping_pipeline(
        video_path="non_existent_video.mp4",
        project_folder=project_folder,
        transcript_words=[],
        video_duration=60.0
    )
    assert "segments" in result
    assert result["segments"] == []
    out_file = os.path.join(project_folder, "viral_segments.json")
    assert os.path.exists(out_file)


@patch("scripts.gaming_facecam_detector.detect_facecam_reactions")
@patch("scripts.gaming_keyword_detector.scan_shout_keywords")
@patch("scripts.gaming_audio_detector.detect_audio_events")
@patch("scripts.gaming_audio_detector.extract_audio_rms_curve")
def test_run_gaming_clipping_pipeline_numpy_transcript_words(mock_rms, mock_audio_ev, mock_kw, mock_face, tmp_path):
    import numpy as np
    mock_rms.return_value = ([0.1] * 50, 0.1, 0.02)
    mock_audio_ev.return_value = [{"timestamp": 25.0, "score": 80.0}]
    mock_kw.return_value = []
    mock_face.return_value = []

    words = np.array([{"word": "clutch", "start": 24.0, "end": 25.0}], dtype=object)
    dummy_vid = tmp_path / "vid.mp4"
    dummy_vid.write_text("test")

    result = run_gaming_clipping_pipeline(
        video_path=str(dummy_vid),
        project_folder=str(tmp_path),
        transcript_words=words,
        video_duration=60.0
    )
    assert len(result["segments"]) == 1


@patch("scripts.gaming_facecam_detector.detect_facecam_reactions")
@patch("scripts.gaming_keyword_detector.scan_shout_keywords")
@patch("scripts.gaming_audio_detector.detect_audio_events")
@patch("scripts.gaming_audio_detector.extract_audio_rms_curve")
def test_run_gaming_clipping_pipeline_num_segments_none(mock_rms, mock_audio_ev, mock_kw, mock_face, tmp_path):
    mock_rms.return_value = ([0.1] * 50, 0.1, 0.02)
    mock_audio_ev.return_value = [{"timestamp": 25.0, "score": 80.0}]
    mock_kw.return_value = []
    mock_face.return_value = []

    dummy_vid = tmp_path / "vid.mp4"
    dummy_vid.write_text("test")

    result = run_gaming_clipping_pipeline(
        video_path=str(dummy_vid),
        project_folder=str(tmp_path),
        transcript_words=[],
        video_duration=60.0,
        num_segments=None
    )
    assert len(result["segments"]) == 1


@patch("scripts.gaming_facecam_detector.detect_facecam_reactions")
@patch("scripts.gaming_keyword_detector.scan_shout_keywords")
@patch("scripts.gaming_audio_detector.detect_audio_events")
@patch("scripts.gaming_audio_detector.extract_audio_rms_curve")
def test_run_gaming_clipping_pipeline_pathlib_path(mock_rms, mock_audio_ev, mock_kw, mock_face, tmp_path):
    mock_rms.return_value = ([0.1] * 50, 0.1, 0.02)
    mock_audio_ev.return_value = [{"timestamp": 25.0, "score": 80.0}]
    mock_kw.return_value = []
    mock_face.return_value = []

    proj_path = Path(tmp_path / "pathlib_proj")
    vid_path = Path(tmp_path / "pathlib_vid.mp4")
    vid_path.write_text("dummy")

    result = run_gaming_clipping_pipeline(
        video_path=vid_path,
        project_folder=proj_path,
        transcript_words=[],
        video_duration=60.0
    )
    assert len(result["segments"]) == 1
    assert (proj_path / "viral_segments.json").exists()

def test_generate_gaming_windows_anchoring_max_dur_less_than_pre_roll():
    # Peak at 40.0s, pre_roll 20.0s, max_dur 15.0s (< pre_roll)
    peaks = [{"timestamp": 40.0, "score": 90.0, "keywords": ["clutch"]}]
    windows = generate_gaming_windows(
        peaks,
        video_duration=100.0,
        min_duration=10.0,
        max_duration=15.0,
        pre_roll=20.0,
        post_roll=10.0
    )
    assert len(windows) == 1
    seg = windows[0]
    # Invariant: peak timestamp must always be included in [start, end]
    assert seg["start_time"] <= 40.0 <= seg["end_time"]
    assert seg["duration"] <= 15.0
    # Output segments must have "title" alongside "hook_title"
    assert "title" in seg
    assert "hook_title" in seg
    assert seg["title"] == seg["hook_title"]


def test_fuse_gaming_scores_preserves_standalone_keyword_peaks():
    audio_events = [{"timestamp": 20.0, "score": 80.0}]
    keyword_events = [{"timestamp": 85.0, "score": 95.0, "matched_words": ["epic"]}]
    face_events = []

    fused = fuse_gaming_scores(audio_events, keyword_events, face_events)
    assert len(fused) == 2
    timestamps = {c["timestamp"] for c in fused}
    assert 20.0 in timestamps
    assert 85.0 in timestamps

    kw_cand = next(c for c in fused if c["timestamp"] == 85.0)
    assert kw_cand["keyword_score"] == 95.0
    assert "epic" in kw_cand["keywords"]


def test_fuse_gaming_scores_isolated_audio_penalty():
    audio_events = [{"timestamp": 50.0, "score": 80.0}]
    # Isolated loud audio spike without keyword or face reaction
    fused = fuse_gaming_scores(audio_events, [], [], isolated_audio_penalty=0.5)
    assert len(fused) == 1
    # 80.0 * 0.70 = 56.0; penalized by 0.5 -> 28.0
    assert fused[0]["score"] == pytest.approx(28.0, abs=0.5)
    assert fused[0]["isolated_audio"] is True
    assert fused[0]["converged"] is False


def test_fuse_gaming_scores_speech_prevents_isolated_penalty():
    audio_events = [{"timestamp": 50.0, "score": 80.0}]
    # Audio spike without keyword, but speech occurs around 50.0s
    speech_words = [{"word": "halo", "start": 49.0, "end": 51.0}]
    fused = fuse_gaming_scores(audio_events, [], [], speech_events=speech_words, isolated_audio_penalty=0.5)
    assert len(fused) == 1
    # Should NOT be penalized as isolated audio junk
    assert fused[0]["score"] == pytest.approx(56.0, abs=0.5)
    assert fused[0]["isolated_audio"] is False


def test_fuse_gaming_scores_converged_event():
    audio_events = [{"timestamp": 35.0, "score": 80.0}]
    keyword_events = [{"timestamp": 35.0, "score": 60.0, "matched_words": ["gila"]}]
    face_events = [{"timestamp": 35.0, "score": 70.0}]
    fused = fuse_gaming_scores(audio_events, keyword_events, face_events, convergence_boost=1.15)
    assert len(fused) == 1
    assert fused[0]["converged"] is True
    assert fused[0]["isolated_audio"] is False
    # (80*0.5 + 70*0.3 + 60*0.2) = 40 + 21 + 12 = 73.0; 73.0 * 1.15 = 83.95 -> 84.0
    assert fused[0]["score"] == pytest.approx(84.0, abs=1.0)


def test_generate_gaming_windows_adaptive_speech_boundary():
    peaks = [{"timestamp": 40.0, "score": 90.0, "keywords": ["clutch"]}]
    # Words: speech before peak with a natural pause at 24.0s (gap between 23.5 and 24.5 is 1.0s)
    # Pre-roll 18.0s -> ideal start is 22.0s. Nearest pause is at word start 24.5s.
    # Speech after peak ends at 48.0s with post-reaction pause (gap > 0.4s). Post-roll 10s -> ideal end 50.0s.
    transcript_words = [
        {"word": "awal", "start": 15.0, "end": 18.0},
        {"word": "kalimat", "start": 18.2, "end": 23.5},
        # 1.0s pause from 23.5 to 24.5
        {"word": "ayo", "start": 24.5, "end": 26.0},
        {"word": "rush", "start": 26.2, "end": 28.0},
        {"word": "b", "start": 38.0, "end": 40.5},
        {"word": "nice", "start": 41.0, "end": 43.0},
        {"word": "clutch", "start": 43.5, "end": 48.0},
        # 2.0s pause from 48.0 to 50.0
        {"word": "lanjut", "start": 50.0, "end": 52.0},
    ]

    windows = generate_gaming_windows(
        peaks,
        video_duration=120.0,
        min_duration=20.0,
        max_duration=60.0,
        pre_roll=18.0,
        post_roll=10.0,
        transcript_words=transcript_words,
    )
    assert len(windows) == 1
    seg = windows[0]
    # Snapped start to natural speech pause at 24.5s
    assert seg["start_time"] == pytest.approx(24.5, abs=0.5)
    # Snapped end to reaction conclusion at 48.0s
    assert seg["end_time"] == pytest.approx(48.0, abs=0.5)
    assert seg["start_time"] <= 40.0 <= seg["end_time"]


def test_generate_gaming_windows_adaptive_fallback_empty_transcript():
    peaks = [{"timestamp": 40.0, "score": 90.0, "keywords": ["clutch"]}]
    windows = generate_gaming_windows(
        peaks,
        video_duration=100.0,
        min_duration=20.0,
        max_duration=60.0,
        pre_roll=18.0,
        post_roll=10.0,
        transcript_words=None,
    )
    assert len(windows) == 1
    seg = windows[0]
    assert seg["start_time"] == pytest.approx(22.0, abs=0.1)
    assert seg["end_time"] == pytest.approx(50.0, abs=0.1)


def test_refine_gaming_candidates_with_llm_offline():
    candidates = [{"start_time": 10.0, "end_time": 40.0, "score": 80, "title": "CATALOG TITLE"}]
    # Offline mode returns candidates untouched
    res = refine_gaming_candidates_with_llm(candidates, ai_backend="offline")
    assert res == candidates


def test_refine_gaming_candidates_with_llm_mocked():
    candidates = [
        {
            "start_time": 20.0,
            "end_time": 50.0,
            "score": 80,
            "title": "CATALOG TITLE",
            "keywords": ["clutch", "epic"],
            "rubric": {"hook_strength": 8.0, "verdict": "Old verdict"},
        }
    ]
    words = [{"word": "clutch", "start": 30.0, "end": 31.0}]

    mock_llm_json = json.dumps([
        {
            "index": 0,
            "hook_title": "DETIK DETIK CLUTCH DEWA!",
            "score": 95,
            "virality_explanation": "Incredible outplay 1v3 round with shout.",
        }
    ])

    captured_prompt = []
    def mock_query(prompt, **kwargs):
        captured_prompt.append(prompt)
        return mock_llm_json

    with patch("scripts.smart_clipping.query_ai_backend", side_effect=mock_query):
        refined = refine_gaming_candidates_with_llm(
            candidates=candidates,
            transcript_words=words,
            ai_backend="gemini",
            api_key="fake-key",
            language="id",
        )
        assert len(refined) == 1
        assert refined[0]["title"] == "DETIK DETIK CLUTCH DEWA!"
        assert refined[0]["score"] == 95
        assert refined[0]["virality_explanation"] == "Incredible outplay 1v3 round with shout."
        assert refined[0]["rubric"]["hook_strength"] == 9.5
        assert refined[0]["keywords"] == ["clutch", "epic"]
        assert len(captured_prompt) == 1
        assert "clutch" in captured_prompt[0]
        assert "epic" in captured_prompt[0]

def test_refine_gaming_candidates_with_llm_error_fallback():
    candidates = [{"start_time": 10.0, "end_time": 40.0, "score": 80, "title": "ORIGINAL TITLE"}]
    with patch("scripts.smart_clipping.query_ai_backend", side_effect=RuntimeError("API Network Timeout")):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="fake-key")
        assert res[0]["title"] == "ORIGINAL TITLE"
        assert res[0]["score"] == 80

def test_fuse_gaming_scores_zero_and_negative_scores():
    # Audio event with score 0.0: has_audio is False, isolated audio penalty should NOT apply
    audio_events = [{"timestamp": 10.0, "score": 0.0}]
    fused = fuse_gaming_scores(audio_events, [], [])
    assert len(fused) == 1
    assert fused[0]["score"] == 0.0
    assert fused[0]["isolated_audio"] is False
    assert fused[0]["converged"] is False

    # Audio event with negative score: treated as <= 0.0
    audio_events_neg = [{"timestamp": 10.0, "score": -10.0}]
    fused_neg = fuse_gaming_scores(audio_events_neg, [], [])
    assert len(fused_neg) == 1
    assert fused_neg[0]["score"] == 0.0
    assert fused_neg[0]["isolated_audio"] is False

    # Loud audio with zero-score keyword: kw does not count as active modality
    audio_events_loud = [{"timestamp": 10.0, "score": 80.0}]
    kw_zero = [{"timestamp": 10.0, "score": 0.0, "matched_words": []}]
    fused_isolated = fuse_gaming_scores(audio_events_loud, kw_zero, [], isolated_audio_penalty=0.6)
    assert len(fused_isolated) == 1
    assert fused_isolated[0]["isolated_audio"] is True
    assert fused_isolated[0]["converged"] is False


def test_fuse_gaming_scores_nonfinite_values():
    # NaN score safely falls back to 0.0 without propagating NaN
    audio_nan = [{"timestamp": 15.0, "score": float("nan")}]
    fused_nan = fuse_gaming_scores(audio_nan, [], [])
    assert len(fused_nan) == 1
    assert not math.isnan(fused_nan[0]["score"])
    assert fused_nan[0]["score"] == 0.0

    # Inf score safely falls back to 0.0
    audio_inf = [{"timestamp": 15.0, "score": float("inf")}]
    fused_inf = fuse_gaming_scores(audio_inf, [], [])
    assert len(fused_inf) == 1
    assert not math.isinf(fused_inf[0]["score"])
    assert fused_inf[0]["score"] == 0.0

    # NaN/Inf timestamp: event must be skipped completely
    audio_invalid_ts = [
        {"timestamp": float("nan"), "score": 90.0},
        {"timestamp": float("inf"), "score": 90.0},
        {"timestamp": float("-inf"), "score": 90.0},
    ]
    assert fuse_gaming_scores(audio_invalid_ts, [], []) == []


def test_fuse_gaming_scores_missing_and_malformed_timestamps():
    # Missing or invalid timestamp fields
    bad_events = [
        {"score": 80.0},  # missing timestamp
        {"timestamp": None, "score": 80.0},
        {"timestamp": "not_a_number", "score": 80.0},
        {"timestamp": True, "score": 80.0},  # boolean timestamp
        {"timestamp": False, "score": 80.0},
        "not_even_a_dict",
        None,
    ]
    assert fuse_gaming_scores(bad_events, [], []) == []
    assert fuse_gaming_scores([], bad_events, []) == []
    assert fuse_gaming_scores([], [], bad_events) == []


def test_fuse_gaming_scores_convergence_boost_cap_and_combinations():
    # Convergence boost cap: score must never exceed 100.0
    audio = [{"timestamp": 20.0, "score": 95.0}]
    kw = [{"timestamp": 20.0, "score": 95.0, "matched_words": ["epic"]}]
    face = [{"timestamp": 20.0, "score": 95.0}]
    # 95 * 0.5 + 95 * 0.3 + 95 * 0.2 = 95.0; 95.0 * 1.25 = 118.75 -> capped to 100.0
    fused = fuse_gaming_scores(audio, kw, face, convergence_boost=1.25)
    assert len(fused) == 1
    assert fused[0]["converged"] is True
    assert fused[0]["score"] == 100.0

    # kw + face (no audio): 2 modalities converge, no isolated audio penalty
    fused_kf = fuse_gaming_scores([], kw, face)
    assert len(fused_kf) == 1
    assert fused_kf[0]["converged"] is True
    assert fused_kf[0]["isolated_audio"] is False

    # Corrupt speech_events does not crash and handles safely
    corrupt_speech = [None, 123, "text", {"start": "nan"}, {"start": 18.0, "end": "invalid"}]
    fused_corrupt_speech = fuse_gaming_scores(audio, [], [], speech_events=corrupt_speech)
    assert len(fused_corrupt_speech) == 1
    assert fused_corrupt_speech[0]["isolated_audio"] is True

    # Valid speech event at 20.0s suppresses isolated audio penalty
    valid_speech = [{"start": 19.0, "end": 21.0}]
    fused_valid_speech = fuse_gaming_scores(audio, [], [], speech_events=valid_speech)
    assert len(fused_valid_speech) == 1
    assert fused_valid_speech[0]["isolated_audio"] is False


def test_refine_gaming_candidates_with_llm_markdown_wrapped():
    candidates = [{"start_time": 10.0, "end_time": 40.0, "score": 75, "title": "ORIGINAL TITLE"}]

    # Markdown code fence with ```json
    markdown_json = (
        "```json\n"
        "[\n"
        "  {\n"
        "    \"index\": 0,\n"
        "    \"hook_title\": \"CLUTCH DEWA GILA!\",\n"
        "    \"score\": 93,\n"
        "    \"virality_explanation\": \"Epic 1v4 comeback clutch.\"\n"
        "  }\n"
        "]\n"
        "```"
    )
    with patch("scripts.smart_clipping.query_ai_backend", return_value=markdown_json):
        refined = refine_gaming_candidates_with_llm(candidates, ai_backend="openai", api_key="test-key")
        assert refined[0]["title"] == "CLUTCH DEWA GILA!"
        assert refined[0]["score"] == 93
        assert refined[0]["virality_explanation"] == "Epic 1v4 comeback clutch."

    # Markdown code fence without language specifier
    markdown_bare = (
        "```\n"
        "[\n"
        "  {\n"
        "    \"index\": 0,\n"
        "    \"hook_title\": \"OUTPLAY LEVEL 999!\",\n"
        "    \"score\": 89\n"
        "  }\n"
        "]\n"
        "```"
    )
    with patch("scripts.smart_clipping.query_ai_backend", return_value=markdown_bare):
        refined = refine_gaming_candidates_with_llm(candidates, ai_backend="openai", api_key="test-key")
        assert refined[0]["title"] == "OUTPLAY LEVEL 999!"
        assert refined[0]["score"] == 89


def test_refine_gaming_candidates_with_llm_error_cases():
    candidates = [{"start_time": 10.0, "end_time": 40.0, "score": 75, "title": "BASE TITLE"}]

    # 1. Invalid JSON
    with patch("scripts.smart_clipping.query_ai_backend", return_value="Invalid response { not json"):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="key")
        assert res[0]["title"] == "BASE TITLE"

    # 2. Timeout exception
    with patch("scripts.smart_clipping.query_ai_backend", side_effect=TimeoutError("Request timed out after 30s")):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="key")
        assert res[0]["title"] == "BASE TITLE"

    # 3. Rate limit 429
    with patch("scripts.smart_clipping.query_ai_backend", side_effect=RuntimeError("429 Too Many Requests: Quota exceeded")):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="key")
        assert res[0]["title"] == "BASE TITLE"

    # 4. Empty and whitespace responses
    for empty_resp in ["", "   ", "\n\n"]:
        with patch("scripts.smart_clipping.query_ai_backend", return_value=empty_resp):
            res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="key")
            assert res[0]["title"] == "BASE TITLE"

    # 5. Non-list JSON (e.g. error object returned as JSON)
    with patch("scripts.smart_clipping.query_ai_backend", return_value='{"error": "rate_limited", "code": 429}'):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="key")
        assert res[0]["title"] == "BASE TITLE"

    # 6. Empty topics / empty list
    with patch("scripts.smart_clipping.query_ai_backend", return_value="[]"):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="key")
        assert res[0]["title"] == "BASE TITLE"

    # 7. Malformed item indices and scores in JSON
    bad_items = json.dumps([
        {"index": 999, "hook_title": "OUT OF RANGE"},
        {"index": "not_int", "hook_title": "BAD INDEX"},
        {"index": 0, "score": 250},  # out of [0, 100] bounds
    ])
    with patch("scripts.smart_clipping.query_ai_backend", return_value=bad_items):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="key")
        assert res[0]["title"] == "BASE TITLE"
        assert res[0]["score"] == 75  # score not corrupted


def test_generate_gaming_windows_empty_and_corrupt_transcript():
    peaks = [{"timestamp": 50.0, "score": 85.0}]

    # None, empty list, non-iterable, and corrupt items
    for bad_transcript in [
        None,
        [],
        "corrupt_string_not_list",
        [None, 123, "bad", {"start": "nan"}, {"start": 40.0, "end": 20.0}],  # reversed start > end
    ]:
        windows = generate_gaming_windows(
            peaks=peaks,
            video_duration=120.0,
            min_duration=20.0,
            max_duration=60.0,
            pre_roll=18.0,
            post_roll=10.0,
            transcript_words=bad_transcript,
        )
        assert len(windows) == 1
        win = windows[0]
        assert win["start_time"] == pytest.approx(32.0, abs=0.1)
        assert win["end_time"] == pytest.approx(60.0, abs=0.1)
        assert win["duration"] == pytest.approx(28.0, abs=0.1)
        assert win["start_time"] <= 50.0 <= win["end_time"]


def test_generate_gaming_windows_duration_clamping_edge_cases():
    peaks = [{"timestamp": 5.0, "score": 90.0}]

    # 1. Video duration smaller than min_duration (10.0s < 20.0s)
    windows_short = generate_gaming_windows(
        peaks=peaks,
        video_duration=10.0,
        min_duration=20.0,
        max_duration=60.0,
    )
    assert len(windows_short) == 1
    win_short = windows_short[0]
    assert win_short["start_time"] == 0.0
    assert win_short["end_time"] == 10.0
    assert win_short["duration"] == 10.0

    # 2. Peak at boundary start (ts=1.0s, video_duration=100.0s, min_duration=20.0s)
    peaks_start = [{"timestamp": 1.0, "score": 90.0}]
    windows_start = generate_gaming_windows(
        peaks=peaks_start,
        video_duration=100.0,
        min_duration=20.0,
        max_duration=60.0,
    )
    assert len(windows_start) == 1
    win_st = windows_start[0]
    assert win_st["start_time"] == 0.0
    assert win_st["duration"] >= 20.0
    assert win_st["start_time"] <= 1.0 <= win_st["end_time"]

    # 3. Peak at boundary end (ts=99.0s, video_duration=100.0s, min_duration=20.0s)
    peaks_end = [{"timestamp": 99.0, "score": 90.0}]
    windows_end = generate_gaming_windows(
        peaks=peaks_end,
        video_duration=100.0,
        min_duration=20.0,
        max_duration=60.0,
    )
    assert len(windows_end) == 1
    win_en = windows_end[0]
    assert win_en["end_time"] == 100.0
    assert win_en["duration"] >= 20.0
    assert win_en["start_time"] <= 99.0 <= win_en["end_time"]

    # 4. Total roll exceeds max_duration (clamped to max_duration)
    peaks_mid = [{"timestamp": 100.0, "score": 90.0}]
    windows_max = generate_gaming_windows(
        peaks=peaks_mid,
        video_duration=200.0,
        min_duration=20.0,
        max_duration=40.0,
        pre_roll=50.0,
        post_roll=50.0,
    )
    assert len(windows_max) == 1
    win_max = windows_max[0]
    assert win_max["duration"] <= 40.0
    assert win_max["start_time"] <= 100.0 <= win_max["end_time"]


def test_generate_gaming_windows_clutch_silence_buildup():
    # Peak at 50.0s. Silence from 20.0s to 27.0s (7 seconds >= 5.0s, z = -0.5)
    # Default pre-roll (18s) would start at 32.0s, but silence buildup expands start to 20.0s
    peaks = [{"timestamp": 50.0, "score": 92.0, "keywords": ["clutch"]}]
    sr = 10.0
    total_samples = int(120.0 * sr)
    z_scores = [0.0] * total_samples
    # Set silence run Z = -0.5 from 20.0s to 27.0s (indices 200 to 270)
    for i in range(200, 270):
        z_scores[i] = -0.5

    windows = generate_gaming_windows(
        peaks=peaks,
        video_duration=120.0,
        min_duration=20.0,
        max_duration=60.0,
        pre_roll=18.0,
        post_roll=10.0,
        audio_zscores=z_scores,
        sample_rate_hz=sr,
    )
    assert len(windows) == 1
    w = windows[0]
    # start_time should be expanded to include silence buildup (around 20.0s)
    assert w["start_time"] == pytest.approx(20.0, abs=0.5)
    assert w["end_time"] == pytest.approx(60.0, abs=0.5)
    assert w["duration"] == pytest.approx(40.0, abs=1.0)


    # 5. Invalid video duration <= 0
    assert generate_gaming_windows(peaks, video_duration=0.0) == []
    assert generate_gaming_windows(peaks, video_duration=-10.0) == []


def test_generate_gaming_windows_flat_zero_audio_and_rms_edge_cases():
    from scripts.gaming_audio_detector import detect_audio_events, compute_audio_zscores

    # 1. detect_audio_events with flat zero and flat nonzero RMS curves
    assert detect_audio_events([]) == []
    assert detect_audio_events([0.0] * 200) == []
    assert detect_audio_events([0.5] * 200) == []

    # 2. compute_audio_zscores with zero std
    assert compute_audio_zscores([0.0] * 5, 0.0, 0.0) == [0.0] * 5
    assert compute_audio_zscores([0.5] * 5, 0.5, 0.0) == [0.0] * 5

    # 3. generate_gaming_windows with flat zero zscores: no silence buildup triggered
    peaks = [{"timestamp": 50.0, "score": 85.0}]
    sr = 10.0
    flat_zscores = [0.0] * int(120.0 * sr)
    windows = generate_gaming_windows(
        peaks=peaks,
        video_duration=120.0,
        min_duration=20.0,
        max_duration=60.0,
        pre_roll=18.0,
        post_roll=10.0,
        audio_zscores=flat_zscores,
        sample_rate_hz=sr,
    )
    assert len(windows) == 1
    # Without silence buildup, start should remain around default pre_roll (50 - 18 = 32.0s)
    assert windows[0]["start_time"] == pytest.approx(32.0, abs=0.5)
    assert windows[0]["end_time"] == pytest.approx(60.0, abs=0.5)


def test_generate_gaming_windows_silence_buildup_boundary_and_clamp():
    peaks = [{"timestamp": 70.0, "score": 90.0}]
    sr = 10.0
    total_samples = int(120.0 * sr)

    # 1. Silence duration shorter than 5.0 seconds (e.g. 4.0 seconds) -> should NOT trigger buildup
    short_silence = [0.0] * total_samples
    for i in range(500, 540):  # 40 samples = 4.0s (from 50.0s to 54.0s)
        short_silence[i] = -0.6
    win_short = generate_gaming_windows(
        peaks=peaks,
        video_duration=120.0,
        min_duration=20.0,
        max_duration=60.0,
        pre_roll=18.0,
        post_roll=10.0,
        audio_zscores=short_silence,
        sample_rate_hz=sr,
    )
    assert len(win_short) == 1
    # Start time is untouched by short silence
    assert win_short[0]["start_time"] == pytest.approx(52.0, abs=0.5)

    # 2. Silence buildup starting very early, exceeding max_duration (e.g. 60s)
    long_silence = [0.0] * total_samples
    for i in range(50, 600):  # from 5.0s to 60.0s (55s silence)
        long_silence[i] = -0.5
    win_clamped = generate_gaming_windows(
        peaks=peaks,
        video_duration=120.0,
        min_duration=20.0,
        max_duration=40.0,
        pre_roll=18.0,
        post_roll=10.0,
        audio_zscores=long_silence,
        sample_rate_hz=sr,
    )
    assert len(win_clamped) == 1
    # Must be clamped so (end_time - start_time) <= max_duration (40.0s)
    assert win_clamped[0]["duration"] <= 40.0
    assert win_clamped[0]["start_time"] <= 70.0 <= win_clamped[0]["end_time"]


@patch("scripts.gaming_facecam_detector.detect_facecam_reactions")
@patch("scripts.gaming_keyword_detector.scan_shout_keywords")
@patch("scripts.gaming_audio_detector.detect_audio_events")
@patch("scripts.gaming_audio_detector.extract_audio_rms_curve")
def test_run_gaming_clipping_pipeline_passes_project_folder_to_rms(mock_rms, mock_audio_ev, mock_kw, mock_face, tmp_path):
    mock_rms.return_value = ([0.1] * 50, 0.1, 0.02)
    mock_audio_ev.return_value = [{"timestamp": 25.0, "score": 80.0}]
    mock_kw.return_value = []
    mock_face.return_value = []

    proj_dir = tmp_path / "rms_pipe_proj"
    proj_dir.mkdir()
    vid_file = proj_dir / "vid.mp4"
    vid_file.write_text("dummy")

    result = run_gaming_clipping_pipeline(
        video_path=str(vid_file),
        project_folder=str(proj_dir),
        transcript_words=[],
        video_duration=60.0,
    )
    assert len(result["segments"]) == 1
    assert mock_rms.called
    kwargs = mock_rms.call_args[1]
    assert kwargs.get("project_folder") == str(proj_dir)


def test_run_gaming_clipping_pipeline_facecam_none_early_exit(tmp_path):
    dummy_video = tmp_path / "game_no_facecam.mp4"
    dummy_video.write_bytes(b"dummy")

    with patch("scripts.gaming_audio_detector.extract_audio_rms_curve", return_value=([0.1] * 100, 0.1, 0.02)), \
         patch("scripts.gaming_audio_detector.detect_audio_events", return_value=[{"timestamp": 25.0, "score": 80.0}]), \
         patch("scripts.gaming_keyword_detector.scan_shout_keywords", return_value=[{"timestamp": 25.0, "score": 60.0, "matched_words": ["clutch"]}]), \
         patch("scripts.gaming_facecam_detector.auto_detect_facecam_box") as mock_auto, \
         patch("scripts.gaming_facecam_detector.detect_facecam_reactions") as mock_detect:

        for disabled_mode in ["none", "off", "no", "false", None]:
            result = run_gaming_clipping_pipeline(
                video_path=str(dummy_video),
                project_folder=str(tmp_path / f"proj_{disabled_mode}"),
                transcript_words=[{"word": "clutch", "start": 24.5, "end": 25.5}],
                video_duration=60.0,
                num_segments=1,
                facecam_crop=disabled_mode,
            )
            assert len(result["segments"]) == 1

        # Neither auto detection nor reaction detection should be called
        assert not mock_auto.called
        assert not mock_detect.called


def test_run_gaming_clipping_pipeline_facecam_auto_undetected(tmp_path):
    dummy_video = tmp_path / "game_absent_facecam.mp4"
    dummy_video.write_bytes(b"dummy")

    with patch("scripts.gaming_audio_detector.extract_audio_rms_curve", return_value=([0.1] * 100, 0.1, 0.02)), \
         patch("scripts.gaming_audio_detector.detect_audio_events", return_value=[{"timestamp": 25.0, "score": 80.0}]), \
         patch("scripts.gaming_keyword_detector.scan_shout_keywords", return_value=[{"timestamp": 25.0, "score": 60.0, "matched_words": ["clutch"]}]), \
         patch("scripts.gaming_facecam_detector.auto_detect_facecam_box", return_value=None) as mock_auto, \
         patch("scripts.gaming_facecam_detector.detect_facecam_reactions") as mock_detect:

        result = run_gaming_clipping_pipeline(
            video_path=str(dummy_video),
            project_folder=str(tmp_path / "proj_auto_none"),
            transcript_words=[{"word": "clutch", "start": 24.5, "end": 25.5}],
            video_duration=60.0,
            num_segments=1,
            facecam_crop="auto",
        )
        assert len(result["segments"]) == 1
        # auto_detect_facecam_box was queried, but returned None so reaction frames were never sought
        assert mock_auto.called
        assert not mock_detect.called


def test_run_gaming_clipping_pipeline_facecam_auto_detected(tmp_path):
    dummy_video = tmp_path / "game_with_facecam.mp4"
    dummy_video.write_bytes(b"dummy")

    box = "0.68,0.05,0.28,0.22"
    with patch("scripts.gaming_audio_detector.extract_audio_rms_curve", return_value=([0.1] * 100, 0.1, 0.02)), \
         patch("scripts.gaming_audio_detector.detect_audio_events", return_value=[{"timestamp": 25.0, "score": 80.0}]), \
         patch("scripts.gaming_keyword_detector.scan_shout_keywords", return_value=[{"timestamp": 25.0, "score": 60.0, "matched_words": ["clutch"]}]), \
         patch("scripts.gaming_facecam_detector.auto_detect_facecam_box", return_value=box) as mock_auto, \
         patch("scripts.gaming_facecam_detector.detect_facecam_reactions", return_value=[{"timestamp": 25.0, "score": 75.0}]) as mock_detect:

        result = run_gaming_clipping_pipeline(
            video_path=str(dummy_video),
            project_folder=str(tmp_path / "proj_auto_found"),
            transcript_words=[{"word": "clutch", "start": 24.5, "end": 25.5}],
            video_duration=60.0,
            num_segments=1,
            facecam_crop="auto",
        )
        assert len(result["segments"]) == 1
        assert mock_auto.called
        assert mock_detect.called
        assert mock_detect.call_args[1]["facecam_box_str"] == box



def test_gaming_clipping_pipeline_facecam_edge_cases(tmp_path):
    dummy_video = tmp_path / "game_edge_facecam.mp4"
    dummy_video.write_bytes(b"dummy")

    with patch("scripts.gaming_audio_detector.extract_audio_rms_curve", return_value=([0.1] * 100, 0.1, 0.02)), \
         patch("scripts.gaming_audio_detector.detect_audio_events", return_value=[{"timestamp": 15.0, "score": 85.0}]), \
         patch("scripts.gaming_keyword_detector.scan_shout_keywords", return_value=[{"timestamp": 15.0, "score": 70.0, "matched_words": ["ace"]}]), \
         patch("scripts.gaming_facecam_detector.auto_detect_facecam_box") as mock_auto, \
         patch("scripts.gaming_facecam_detector.detect_facecam_reactions") as mock_detect:

        # None or missing video path -> facecam auto detection and frame sampling skipped
        res_none_video = run_gaming_clipping_pipeline(
            video_path=None,
            project_folder=str(tmp_path / "proj_none_video"),
            transcript_words=[{"word": "ace", "start": 14.5, "end": 15.5}],
            video_duration=30.0,
            num_segments=1,
            facecam_crop="auto",
        )
        assert len(res_none_video["segments"]) == 1
        assert not mock_auto.called
        assert not mock_detect.called

        # Empty candidate events (audio and keywords return empty) -> reaction detection skipped
        with patch("scripts.gaming_audio_detector.detect_audio_events", return_value=[]), \
             patch("scripts.gaming_keyword_detector.scan_shout_keywords", return_value=[]):
            res_no_events = run_gaming_clipping_pipeline(
                video_path=str(dummy_video),
                project_folder=str(tmp_path / "proj_no_events"),
                transcript_words=[],
                video_duration=30.0,
                num_segments=1,
                facecam_crop="auto",
            )
            assert res_no_events["segments"] == []
            assert not mock_auto.called
            assert not mock_detect.called


def test_ensure_heuristic_titles():
    # Empty candidates
    assert _ensure_heuristic_titles([]) == []

    # Candidates without title and hook_title
    raw = [{"start_time": 10.0, "end_time": 30.0, "score": 80, "keywords": ["clutch"]}]
    ensured = _ensure_heuristic_titles(raw, language="id")
    assert len(ensured) == 1
    assert ensured[0]["title"]
    assert ensured[0]["hook_title"] == ensured[0]["title"]

    # Candidate with only title
    has_title = [{"start_time": 10.0, "end_time": 30.0, "title": "MY TITLE"}]
    ensured_title = _ensure_heuristic_titles(has_title)
    assert ensured_title[0]["title"] == "MY TITLE"
    assert ensured_title[0]["hook_title"] == "MY TITLE"

    # Candidate with only hook_title
    has_hook = [{"start_time": 10.0, "end_time": 30.0, "hook_title": "MY HOOK"}]
    ensured_hook = _ensure_heuristic_titles(has_hook)
    assert ensured_hook[0]["title"] == "MY HOOK"
    assert ensured_hook[0]["hook_title"] == "MY HOOK"


def test_refine_gaming_candidates_with_llm_guard_parameters_forwarding():
    candidates = [{"start_time": 10.0, "end_time": 40.0, "score": 80, "title": "OLD TITLE"}]
    mock_resp = json.dumps([{"index": 0, "hook_title": "NEW HOOK", "score": 90}])

    with patch("scripts.smart_clipping.query_ai_backend", return_value=mock_resp) as mock_query:
        # Default parameters
        res = refine_gaming_candidates_with_llm(
            candidates,
            ai_backend="gemini",
            api_key="test-key",
            language="id"
        )
        assert len(res) == 1
        assert res[0]["title"] == "NEW HOOK"
        mock_query.assert_called_once()
        kwargs = mock_query.call_args[1]
        assert kwargs.get("timeout") == 8.0
        assert kwargs.get("max_tokens") == 1024
        assert kwargs.get("max_retries") == 1
        assert kwargs.get("response_mime_type") == "application/json"

    with patch("scripts.smart_clipping.query_ai_backend", return_value=mock_resp) as mock_query:
        # Custom parameters override
        refine_gaming_candidates_with_llm(
            candidates,
            ai_backend="custom",
            api_key="custom-key",
            timeout=5.0,
            max_tokens=512,
            max_retries=2,
            language="en"
        )
        kwargs = mock_query.call_args[1]
        assert kwargs.get("timeout") == 5.0
        assert kwargs.get("max_tokens") == 512
        assert kwargs.get("max_retries") == 2
        assert kwargs.get("response_mime_type") == "application/json"


def test_refine_gaming_candidates_with_llm_timeout_fast_fail():
    candidates = [{"start_time": 10.0, "end_time": 40.0, "score": 80}]
    with patch("scripts.smart_clipping.query_ai_backend", side_effect=TimeoutError("Request timed out after 8s")):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="test-key")
        assert len(res) == 1
        assert res[0]["title"]
        assert res[0]["hook_title"] == res[0]["title"]
        assert res[0]["score"] == 80


def test_refine_gaming_candidates_with_llm_rate_limit_fast_fail():
    # Empty string or "{}" or 429 error returns heuristic immediately
    candidates = [{"start_time": 10.0, "end_time": 40.0, "score": 80, "keywords": ["gila"]}]
    for fail_resp in ["{}", "", None]:
        with patch("scripts.smart_clipping.query_ai_backend", return_value=fail_resp):
            res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="test-key")
            assert len(res) == 1
            assert res[0]["title"]
            assert res[0]["hook_title"] == res[0]["title"]


def test_refine_gaming_candidates_with_llm_malformed_json_fallback():
    candidates = [{"start_time": 10.0, "end_time": 40.0, "score": 80}]
    with patch("scripts.smart_clipping.query_ai_backend", return_value="{broken json output"):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="test-key")
        assert len(res) == 1
        assert res[0]["title"]
        assert res[0]["hook_title"] == res[0]["title"]


def test_refine_gaming_candidates_with_llm_dict_wrapped_candidates_or_segments():
    candidates = [{"start_time": 10.0, "end_time": 40.0, "score": 80, "keywords": ["clutch"]}]

    # 1. Wrapped in {"candidates": [...]}
    wrapped_cand = json.dumps({"candidates": [{"index": 0, "hook_title": "WRAPPED CANDIDATE HOOK", "score": 95}]})
    with patch("scripts.smart_clipping.query_ai_backend", return_value=wrapped_cand):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="test-key")
        assert len(res) == 1
        assert res[0]["title"] == "WRAPPED CANDIDATE HOOK"
        assert res[0]["score"] == 95

    # 2. Wrapped in {"segments": [...]}
    wrapped_seg = json.dumps({"segments": [{"index": 0, "hook_title": "WRAPPED SEGMENT HOOK", "score": 92}]})
    with patch("scripts.smart_clipping.query_ai_backend", return_value=wrapped_seg):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="test-key")
        assert len(res) == 1
        assert res[0]["title"] == "WRAPPED SEGMENT HOOK"
        assert res[0]["score"] == 92


def test_refine_gaming_candidates_unclosed_markdown_codeblock():
    candidates = [{"start_time": 10.0, "end_time": 40.0, "score": 80}]
    raw_unclosed = "<think>Analyzing clips...</think>```json\n" + json.dumps([{"index": 0, "hook_title": "UNCLOSED BLOCK CLUTCH", "score": 99}])
    with patch("scripts.smart_clipping.query_ai_backend", return_value=raw_unclosed):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="test-key")
        assert len(res) == 1
        assert res[0]["title"] == "UNCLOSED BLOCK CLUTCH"
        assert res[0]["score"] == 99


def test_refine_gaming_candidates_non_json_api_error_fallback():
    candidates = [{"start_time": 10.0, "end_time": 40.0, "score": 80, "keywords": ["clutch"]}]
    for err_resp in [
        "<html><head><title>502 Bad Gateway</title></head><body>502 Bad Gateway</body></html>",
        "Internal Server Error (500)",
        "Rate limit reached. Please retry in 20s.",
    ]:
        with patch("scripts.smart_clipping.query_ai_backend", return_value=err_resp):
            res = refine_gaming_candidates_with_llm(candidates, ai_backend="gemini", api_key="test-key")
            assert len(res) == 1
            assert res[0]["title"]
            assert res[0]["hook_title"] == res[0]["title"]
            assert res[0]["score"] == 80


def test_refine_gaming_candidates_none_and_empty_inputs():
    assert refine_gaming_candidates_with_llm(None) == []
    assert refine_gaming_candidates_with_llm([]) == []

    # _ensure_heuristic_titles with None candidates
    assert _ensure_heuristic_titles(None) == []

    # Candidate with None keywords, None title, None hook_title ensured by heuristic
    cand = [{"start_time": 10.0, "end_time": 40.0, "score": 80, "keywords": None, "title": None, "hook_title": None}]
    ensured = _ensure_heuristic_titles(cand)
    assert len(ensured) == 1
    assert ensured[0]["title"]
    assert ensured[0]["hook_title"] == ensured[0]["title"]

    # When LLM refinement fails/empty with None fields in candidate, heuristic ensures valid titles
    with patch("scripts.smart_clipping.query_ai_backend", return_value="{}"):
        res = refine_gaming_candidates_with_llm(cand, ai_backend="gemini", api_key="test-key")
        assert len(res) == 1
        assert res[0]["title"]
        assert res[0]["hook_title"] == res[0]["title"]


def test_refine_gaming_candidates_mock_network_timeout():
    import requests
    candidates = [{"start_time": 10.0, "end_time": 40.0, "score": 80}]
    with patch("scripts.smart_clipping.query_ai_backend", side_effect=requests.exceptions.ConnectTimeout("Connection timed out after 8s")):
        res = refine_gaming_candidates_with_llm(candidates, ai_backend="custom", base_url="http://10.255.255.1:11434/v1")
        assert len(res) == 1
        assert res[0]["title"]
        assert res[0]["hook_title"] == res[0]["title"]


def test_fuse_gaming_scores_four_modality_with_ocr():
    audio_events = [{"timestamp": 30.0, "score": 80.0}]
    keyword_events = [{"timestamp": 30.0, "score": 90.0, "matched_words": ["clutch"]}]
    face_events = [{"timestamp": 30.0, "score": 70.0}]
    ocr_events = [{"timestamp": 30.0, "score": 80.0, "matched_patterns": ["ACE", "HEADSHOT"]}]

    fused = fuse_gaming_scores(audio_events, keyword_events, face_events, ocr_events=ocr_events)
    assert len(fused) == 1
    # 80*0.35 + 70*0.20 + 90*0.15 + 80*0.30 = 28 + 14 + 13.5 + 24 = 79.5
    # With convergence boost 1.15 -> 91.425 -> 91.4
    assert fused[0]["score"] == pytest.approx(91.4, abs=0.2)
    assert fused[0]["ocr_score"] == 80.0
    assert fused[0]["ocr_patterns"] == ["ACE", "HEADSHOT"]
    assert fused[0]["converged"] is True
    assert fused[0]["isolated_audio"] is False


def test_fuse_gaming_scores_three_modality_no_face_with_ocr():
    audio_events = [{"timestamp": 25.0, "score": 80.0}]
    keyword_events = [{"timestamp": 25.0, "score": 60.0}]
    ocr_events = [{"timestamp": 25.0, "score": 70.0, "matched_patterns": ["TRIPLE KILL"]}]

    fused = fuse_gaming_scores(audio_events, keyword_events, [], ocr_events=ocr_events)
    assert len(fused) == 1
    # 80*0.50 + 60*0.20 + 70*0.30 = 40 + 12 + 21 = 73.0
    # With convergence boost 1.15 -> 83.95 -> 84.0
    assert fused[0]["score"] == pytest.approx(84.0, abs=0.2)
    assert fused[0]["ocr_score"] == 70.0
    assert fused[0]["ocr_patterns"] == ["TRIPLE KILL"]
    assert fused[0]["converged"] is True


def test_fuse_gaming_scores_ocr_suppresses_isolated_audio_penalty_and_converges():
    audio_events = [{"timestamp": 40.0, "score": 80.0}]
    ocr_events = [{"timestamp": 40.0, "score": 95.0, "matched_patterns": ["ACE"]}]

    fused = fuse_gaming_scores(audio_events, [], [], isolated_audio_penalty=0.5, ocr_events=ocr_events)
    assert len(fused) == 1
    # 80*0.50 + 95*0.30 = 68.5; converged boost 1.15 -> 78.775 -> 78.8
    assert fused[0]["isolated_audio"] is False
    assert fused[0]["converged"] is True
    assert fused[0]["score"] == pytest.approx(78.8, abs=0.2)


def test_fuse_gaming_scores_quiet_clutch_rescue_and_noise_threshold():
    # Silent ACE (o=95) -> max(28.5, 95*0.65=61.75) -> 61.8
    high_ocr = [{"timestamp": 60.0, "score": 95.0, "matched_patterns": ["ACE"]}]
    fused_high = fuse_gaming_scores([], [], [], ocr_events=high_ocr)
    assert len(fused_high) == 1
    assert fused_high[0]["timestamp"] == 60.0
    assert fused_high[0]["score"] == pytest.approx(61.8, abs=0.1)
    assert fused_high[0]["ocr_patterns"] == ["ACE"]
    assert fused_high[0]["converged"] is False

    # Weak silent hit (o=55 < 60) -> 55*0.30 = 16.5 (no rescue)
    low_ocr = [{"timestamp": 75.0, "score": 55.0, "matched_patterns": ["DEAD"]}]
    fused_low = fuse_gaming_scores([], [], [], ocr_events=low_ocr)
    assert len(fused_low) == 1
    assert fused_low[0]["score"] == pytest.approx(16.5, abs=0.1)


@patch("scripts.gaming_ocr_detector.release_ocr_engine")
@patch("scripts.gaming_ocr_detector.detect_killfeed_events")
@patch("scripts.gaming_keyword_detector.scan_shout_keywords")
@patch("scripts.gaming_audio_detector.detect_audio_events")
@patch("scripts.gaming_audio_detector.extract_audio_rms_curve")
def test_run_gaming_clipping_pipeline_skips_ocr_when_disabled_or_missing_box(
    mock_rms, mock_audio_ev, mock_kw, mock_detect_ocr, mock_release_ocr, tmp_path
):
    mock_rms.return_value = ([0.1] * 50, 0.1, 0.02)
    mock_audio_ev.return_value = [{"timestamp": 25.0, "score": 80.0}]
    mock_kw.return_value = []
    vid = tmp_path / "vid.mp4"
    vid.write_text("dummy")

    run_gaming_clipping_pipeline(
        video_path=str(vid),
        project_folder=str(tmp_path),
        transcript_words=[],
        video_duration=60.0,
        killfeed_box="0.7,0.05,0.25,0.12",
        killfeed_ocr=False,
    )
    run_gaming_clipping_pipeline(
        video_path=str(vid),
        project_folder=str(tmp_path),
        transcript_words=[],
        video_duration=60.0,
        killfeed_box=None,
        killfeed_ocr=True,
    )
    mock_detect_ocr.assert_not_called()
    mock_release_ocr.assert_not_called()


@patch("scripts.gaming_ocr_detector.release_ocr_engine")
@patch("scripts.gaming_ocr_detector.detect_killfeed_events")
@patch("scripts.gaming_keyword_detector.scan_shout_keywords")
@patch("scripts.gaming_audio_detector.detect_audio_events")
@patch("scripts.gaming_audio_detector.extract_audio_rms_curve")
def test_run_gaming_clipping_pipeline_ocr_enabled_and_error_fallback(
    mock_rms, mock_audio_ev, mock_kw, mock_detect_ocr, mock_release_ocr, tmp_path
):
    mock_rms.return_value = ([0.1] * 50, 0.1, 0.02)
    mock_audio_ev.return_value = []
    mock_kw.return_value = []
    mock_detect_ocr.return_value = [{"timestamp": 30.0, "score": 95.0, "matched_patterns": ["ACE"]}]

    vid = tmp_path / "vid.mp4"
    vid.write_text("dummy")

    res = run_gaming_clipping_pipeline(
        video_path=str(vid),
        project_folder=str(tmp_path),
        transcript_words=[],
        video_duration=60.0,
        killfeed_box="0.7,0.05,0.25,0.12",
        killfeed_ocr=True,
        ocr_stride_sec=0.5,
    )
    assert len(res["segments"]) == 1
    assert res["segments"][0]["score"] == 62
    mock_detect_ocr.assert_called_once_with(
        video_path=str(vid),
        killfeed_box_str="0.7,0.05,0.25,0.12",
        sample_stride_sec=0.5,
        max_timestamp=60.0,
    )
    mock_release_ocr.assert_called_once()

    # Fallback cleanly when OCR detector raises
    mock_detect_ocr.side_effect = RuntimeError("boom")
    mock_audio_ev.return_value = [{"timestamp": 25.0, "score": 80.0}]
    res_fb = run_gaming_clipping_pipeline(
        video_path=str(vid),
        project_folder=str(tmp_path),
        transcript_words=[],
        video_duration=60.0,
        killfeed_box="0.7,0.05,0.25,0.12",
        killfeed_ocr=True,
    )
    assert len(res_fb["segments"]) == 1
    assert mock_release_ocr.call_count == 2

