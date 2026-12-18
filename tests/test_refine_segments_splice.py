import json
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

from scripts import refine_segments


def test_refine_skips_padding_and_outer_clamping_for_multi_slice(tmp_path):
    project_folder = str(tmp_path)
    (tmp_path / "input.json").write_text(
        json.dumps({
            "segments": [
                {
                    "start": 5.0,
                    "end": 180.0,
                    "text": "Kalimat satu. Kalimat dua.",
                    "words": [
                        {"word": "Kalimat", "start": 8.0, "end": 9.0},
                        {"word": "satu.", "start": 9.5, "end": 10.5},
                        {"word": "Kalimat", "start": 140.0, "end": 141.0},
                        {"word": "dua.", "start": 141.5, "end": 143.0},
                    ],
                }
            ]
        }),
        encoding="utf-8",
    )

    slices = [(10.0, 20.0), (40.0, 55.0), (150.0, 165.0)]  # total = 40s <= 90s, outer span = 155s > 90s
    viral_segments = {
        "segments": [
            {
                "title": "Multi Slice Clip",
                "score": 92,
                "start_time": 10.0,
                "end_time": 165.0,
                "duration": 40.0,
                "segments_to_splice": slices,
            }
        ]
    }

    with patch("scripts.refine_segments.get_project_video_duration", return_value=200.0):
        refined = refine_segments.refine_to_sentence_boundaries(
            viral_segments,
            project_folder=project_folder,
            min_duration=15.0,
            max_duration=90.0,
            pre_roll=1.25,
            post_roll=0.75,
        )

    seg = refined["segments"][0]
    assert seg["segments_to_splice"] == slices
    assert seg["start_time"] == 10.0
    assert seg["end_time"] == 165.0
    assert seg["duration"] == 40.0
    assert seg["roll_padded"] is False
    assert seg["sentence_snapped"] is False


def test_refine_disjoint_interleaved_spliced_topics_not_dropped(tmp_path):
    project_folder = str(tmp_path)
    (tmp_path / "input.json").write_text(json.dumps({"segments": []}), encoding="utf-8")

    # Interleaved outer bounds [10..120] vs [30..70], but zero slice overlap!
    seg_a = {
        "title": "Topic A",
        "score": 95,
        "start_time": 10.0,
        "end_time": 120.0,
        "duration": 25.0,
        "segments_to_splice": [(10.0, 15.0), (100.0, 120.0)],
    }
    seg_b = {
        "title": "Topic B",
        "score": 88,
        "start_time": 30.0,
        "end_time": 70.0,
        "duration": 30.0,
        "segments_to_splice": [(30.0, 50.0), (60.0, 70.0)],
    }
    # Small overlap (<=40%) with seg_a: overlaps 5s out of 25s = 20% -> kept without outer-trimming slices
    seg_c_small_overlap = {
        "title": "Topic C Small Overlap",
        "score": 80,
        "start_time": 10.0,
        "end_time": 80.0,
        "duration": 25.0,
        "segments_to_splice": [(10.0, 15.0), (70.0, 90.0)],
    }
    # Heavy slice overlap (>40%) with seg_a: overlaps 15s out of 20s = 75% -> dropped
    seg_d_heavy_overlap = {
        "title": "Topic D Heavy Overlap",
        "score": 70,
        "start_time": 100.0,
        "end_time": 125.0,
        "duration": 20.0,
        "segments_to_splice": [(100.0, 115.0), (120.0, 125.0)],
    }

    with patch("scripts.refine_segments.get_project_video_duration", return_value=200.0):
        refined = refine_segments.refine_to_sentence_boundaries(
            {"segments": [seg_a, seg_b, seg_c_small_overlap, seg_d_heavy_overlap]},
            project_folder=project_folder,
            min_duration=15.0,
            max_duration=90.0,
        )

    titles = [s["title"] for s in refined["segments"]]
    assert titles == ["Topic A", "Topic B", "Topic C Small Overlap"]
    # Topic C slices must never be outer-trimmed
    assert refined["segments"][2]["segments_to_splice"] == [(10.0, 15.0), (70.0, 90.0)]


def test_refine_single_slice_syncs_or_preserves_for_cut_segments(tmp_path):
    project_folder = str(tmp_path)
    (tmp_path / "input.json").write_text(json.dumps({"segments": []}), encoding="utf-8")

    # 1-slice continuous smart-clipped segments stay synced between start_time/duration and segments_to_splice[0]
    seg_high = {
        "title": "Continuous High",
        "score": 95,
        "start_time": 10.0,
        "end_time": 30.0,
        "duration": 20.0,
        "segments_to_splice": [(10.0, 30.0)],
    }
    seg_overlap = {
        "title": "Continuous Slight Overlap",
        "score": 85,
        "start_time": 25.0,
        "end_time": 55.0,
        "duration": 30.0,
        "segments_to_splice": [(25.0, 55.0)],
    }

    with patch("scripts.refine_segments.get_project_video_duration", return_value=100.0):
        refined = refine_segments.refine_to_sentence_boundaries(
            {"segments": [seg_high, seg_overlap]},
            project_folder=project_folder,
            min_duration=15.0,
            max_duration=90.0,
        )

    assert len(refined["segments"]) == 2
    first, second = refined["segments"]
    assert first["segments_to_splice"] == [(10.0, 30.0)]
    assert first["start_time"] == 10.0
    assert first["end_time"] == 30.0
    assert first["duration"] == 20.0
    assert first["roll_padded"] is False

    # Trimmed 1-slice segment must keep segments_to_splice[0] synced for cut_segments DEC-013
    assert second["start_time"] == 30.0
    assert second["end_time"] == 55.0
    assert second["duration"] == 25.0
    assert second["segments_to_splice"] == [(30.0, 55.0)]


def test_refine_still_runs_on_smart_clipping_fallback_segments(tmp_path):
    project_folder = str(tmp_path)
    (tmp_path / "input.json").write_text(
        json.dumps({
            "segments": [
                {
                    "start": 8.0,
                    "end": 35.0,
                    "text": "Kalimat pembuka. Isi utama.",
                    "words": [
                        {"word": "Kalimat", "start": 8.5, "end": 9.0},
                        {"word": "pembuka.", "start": 9.1, "end": 10.0},
                        {"word": "Isi", "start": 10.2, "end": 10.6},
                        {"word": "utama.", "start": 10.7, "end": 31.0},
                    ],
                }
            ]
        }),
        encoding="utf-8",
    )

    fallback_segments = {
        "segments": [
            {
                "title": "Fallback Standard Segment",
                "score": 88,
                "start_time": 10.0,
                "end_time": 30.0,
                "duration": 20.0,
            }
        ]
    }

    with patch("scripts.refine_segments.get_project_video_duration", return_value=60.0):
        refined = refine_segments.refine_to_sentence_boundaries(
            fallback_segments,
            project_folder=project_folder,
            min_duration=15.0,
            max_duration=90.0,
            pre_roll=1.25,
            post_roll=0.75,
        )

    seg = refined["segments"][0]
    assert seg["roll_padded"] is True
    assert seg["sentence_snapped"] is True
    assert seg["start_time"] == pytest.approx(8.5, abs=0.01)
    assert seg["end_time"] == pytest.approx(31.0, abs=0.01)


def _import_main_improved_with_stubs():
    """Imports main_improved cleanly in lightweight unit-test environments without yt_dlp/torch/cv2."""
    stub_names = [
        "yt_dlp",
        "torch",
        "cv2",
        "mediapipe",
        "whisperx",
        "faster_whisper",
        "tqdm",
        "tqdm.asyncio",
        "moviepy",
        "moviepy.editor",
        "scripts.download_video",
        "scripts.transcribe_video",
        "scripts.transcribe_cuts",
        "scripts.face_detection",
        "scripts.edit_video",
        "scripts.adjust_subtitles",
        "scripts.burn_subtitles",
        "scripts.subtitle_fonts",
        "scripts.watermark",
        "scripts.organize_output",
        "scripts.translate_json",
        "scripts.upload_drive",
        "scripts.gaming_scorer",
        "scripts.gaming_facecam_detector",
        "scripts.gaming_split",
    ]
    patched = {}
    for name in stub_names:
        if name not in sys.modules:
            mod = types.ModuleType(name)
            if name == "scripts.transcribe_video":
                mod.transcribe = lambda *a, **kw: ("dummy.srt", "dummy.tsv")
                mod.get_audio_duration = lambda *a, **kw: 60.0
            elif name == "scripts.download_video":
                mod.download = lambda *a, **kw: None
            elif name == "scripts.edit_video":
                mod.edit = lambda *a, **kw: None
            elif name == "scripts.burn_subtitles":
                mod.burn = lambda *a, **kw: None
            elif name == "scripts.adjust_subtitles":
                mod.adjust = lambda *a, **kw: None
            elif name == "scripts.face_detection":
                mod.detect = lambda *a, **kw: None
            elif name == "scripts.gaming_facecam_detector":
                mod.auto_detect_facecam_box = lambda *a, **kw: "0,0,100,100"
            elif name == "scripts.translate_json":
                mod.translate = lambda *a, **kw: None
            elif name == "scripts.transcribe_cuts":
                mod.transcribe = lambda *a, **kw: None
            elif name == "scripts.watermark":
                mod.build_config = lambda **kw: {"mode": "disabled"}
                mod.add_watermark = lambda *a, **kw: None
                mod.persist_image_asset = lambda p, d: p
            elif name == "scripts.organize_output":
                mod.organize = lambda *a, **kw: None
            patched[name] = mod
    return patched


def test_main_smart_clipping_passes_themes_and_viral_mode(tmp_path, monkeypatch):
    stubs = _import_main_improved_with_stubs()
    for name, mod in stubs.items():
        monkeypatch.setitem(sys.modules, name, mod)

    import main_improved

    from scripts import smart_clipping, create_viral_segments

    def _run_case(extra_flags, expect_viral_mode, expect_themes):
        proj = tmp_path / f"proj_{expect_viral_mode}_{len(extra_flags)}"
        proj.mkdir(exist_ok=True)
        (proj / "input.mp4").write_bytes(b"dummy")
        (proj / "input.json").write_text(json.dumps({"segments": []}), encoding="utf-8")

        argv = [
            "main_improved.py",
            "--project-path", str(proj),
            "--pipeline-mode", "podcast",
            "--smart-clipping",
            "--skip-prompts",
            "--workflow", "2",
            *extra_flags,
        ]
        monkeypatch.setattr(sys, "argv", argv)
        monkeypatch.setattr("scripts.cut_segments.cut", lambda *a, **kw: None)
        monkeypatch.setattr("scripts.refine_segments.get_project_video_duration", lambda *a, **kw: 100.0)
        monkeypatch.setattr(main_improved, "extract_cached_audio", lambda *a, **kw: None)
        monkeypatch.setattr("builtins.input", lambda *a, **kw: (_ for _ in ()).throw(AssertionError(f"Unexpected input(): {a}")))

        mock_smart = MagicMock(
            return_value={
                "segments": [
                    {
                        "title": "Themed Clip",
                        "score": 90,
                        "start_time": 10.0,
                        "end_time": 40.0,
                        "duration": 20.0,
                        "segments_to_splice": [(10.0, 20.0), (30.0, 40.0)],
                    }
                ]
            }
        )
        with patch.object(smart_clipping, "run_smart_clipping_pipeline", mock_smart):
            with pytest.raises(SystemExit) as exc_info:
                main_improved.main()

        assert exc_info.value.code == 0
        mock_smart.assert_called_once()
        kwargs = mock_smart.call_args.kwargs
        assert kwargs["viral_mode"] is expect_viral_mode
        assert kwargs["themes"] == expect_themes

        # Step 3.6 must keep both viral_segments.txt and viral_segments.json synced
        txt_data = json.loads((proj / "viral_segments.txt").read_text(encoding="utf-8"))
        json_data = json.loads((proj / "viral_segments.json").read_text(encoding="utf-8"))
        assert txt_data == json_data
        assert txt_data["segments"][0]["duration"] == 20.0

    # 1. --smart-clipping --themes "finance,ai" -> viral_mode=False, themes="finance,ai"
    _run_case(["--themes", "finance,ai"], expect_viral_mode=False, expect_themes="finance,ai")

    # 2. --smart-clipping --viral --themes "stale" -> viral_mode=True, smart_clipping ignores stale themes
    _run_case(["--viral", "--themes", "stale"], expect_viral_mode=True, expect_themes="stale")

    # Also verify real run_smart_clipping_pipeline ignores stale themes when viral_mode=True and forwards to fallback
    proj_fb = tmp_path / "proj_fallback"
    proj_fb.mkdir()
    with patch("scripts.create_viral_segments.load_transcript", return_value=[]), \
         patch("scripts.create_viral_segments.preprocess_transcript_for_ai", return_value="sample"), \
         patch("scripts.smart_clipping.query_ai_backend", return_value="not json") as mock_q, \
         patch.object(create_viral_segments, "create", return_value={"segments": [{"title": "fb"}]}) as mock_create:
        res_viral = smart_clipping.run_smart_clipping_pipeline(
            project_folder=str(proj_fb),
            viral_mode=True,
            themes="stale_theme",
        )
        assert "stale_theme" not in mock_q.call_args.kwargs["prompt"]
        assert mock_create.call_args.args[1] is True
        assert mock_create.call_args.args[2] == ""
        assert res_viral == {"segments": [{"title": "fb"}]}

        mock_q.reset_mock()
        mock_create.reset_mock()
        res_themed = smart_clipping.run_smart_clipping_pipeline(
            project_folder=str(proj_fb),
            viral_mode=False,
            themes="finance,ai",
        )
        assert "finance,ai" in mock_q.call_args.kwargs["prompt"]
        assert mock_create.call_args.args[1] is False
        assert mock_create.call_args.args[2] == "finance,ai"
        assert res_themed == {"segments": [{"title": "fb"}]}


def test_refine_sub_segments_legacy_key_and_non_fallback_themes_guard(tmp_path):
    project_folder = str(tmp_path)
    (tmp_path / "input.json").write_text(json.dumps({"segments": []}), encoding="utf-8")

    seg_multi = {
        "title": "Legacy Multi SubSegments",
        "score": 94,
        "start_time": 0.0,
        "end_time": 10.0,
        "duration": 99.0,  # Intentionally stale; must resync to sub_segments
        "sub_segments": [(10.0, 20.0), (140.0, 155.0)],
    }
    seg_one_overlap = {
        "title": "One Slice SubSegments",
        "score": 85,
        "start_time": 15.0,
        "end_time": 40.0,
        "duration": 25.0,
        "sub_segments": [(15.0, 40.0)],  # overlaps 5s with seg_multi (20% <= 40%) -> kept without outer trim against 155
    }

    with patch("scripts.refine_segments.get_project_video_duration", return_value=200.0):
        refined = refine_segments.refine_to_sentence_boundaries(
            {"segments": [seg_multi, seg_one_overlap]},
            project_folder=project_folder,
            min_duration=15.0,
            max_duration=90.0,
        )

    assert len(refined["segments"]) == 2
    assert refined["segments"][0]["start_time"] == 10.0
    assert refined["segments"][0]["end_time"] == 155.0
    assert refined["segments"][0]["duration"] == 25.0
    assert refined["segments"][0]["sub_segments"] == [(10.0, 20.0), (140.0, 155.0)]
    assert refined["segments"][1]["sub_segments"] == [(15.0, 40.0)]

    # Non-fallback pipeline run ignores stale themes when viral_mode=True
    from scripts import smart_clipping

    llm_ok = json.dumps({
        "topics": [{
            "title": "Valid Topic",
            "score": 90,
            "segments": {
                "hook": {"start_time": 0.0, "end_time": 5.0, "text": "Hook."},
                "core": [{"start_time": 6.0, "end_time": 20.0, "text": "Core."}],
                "payoff": {"start_time": 22.0, "end_time": 30.0, "text": "Payoff."},
            },
        }]
    })
    with patch("scripts.create_viral_segments.load_transcript", return_value=[]), \
         patch("scripts.create_viral_segments.preprocess_transcript_for_ai", return_value="sample"), \
         patch("scripts.smart_clipping.query_ai_backend", return_value=llm_ok) as mock_q, \
         patch("scripts.smart_clipping.compute_audio_energy_score", return_value=80.0):
        res = smart_clipping.run_smart_clipping_pipeline(
            project_folder=str(tmp_path / "proj_non_fb"),
            viral_mode=True,
            themes="stale_theme",
            min_duration=15.0,
            max_duration=90.0,
        )
    assert len(res["segments"]) == 1
    assert "stale_theme" not in mock_q.call_args.kwargs["prompt"]

