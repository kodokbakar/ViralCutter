"""Tests for MCP pipeline tools, float coercion, security boundaries, and CLI hooks."""

import builtins
import inspect
import json
import os
import re
import sys
import threading
import types
import warnings
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from viralcutter_mcp.catalog import build_registry
from viralcutter_mcp.registry import validate_schema
from viralcutter_mcp.security import (
    SecurityError,
    ValidationError,
    redact_sensitive_text,
    resolve_input_video_path,
    resolve_project_dir,
    sanitize_project_name,
)
from viralcutter_mcp.services import jobs, projects, segments, subtitles, transcript

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_sample_project(virals_dir: Path, name: str = "demo_proj") -> Path:
    proj = virals_dir / name
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "input.mp4").write_bytes(b"fake-mp4-data")
    input_json = {
        "language": "id",
        "segments": [
            {
                "start": 0.0,
                "end": 10.0,
                "text": "Rahasia bisnis ini bikin omzet naik 85 persen!",
                "words": [
                    {"word": "Rahasia", "start": 0.2, "end": 0.8},
                    {"word": "bisnis", "start": 0.9, "end": 1.4},
                    {"word": "ini", "start": 1.5, "end": 1.8},
                    {"word": "bikin", "start": 1.9, "end": 2.3},
                    {"word": "omzet", "start": 2.4, "end": 2.9},
                    {"word": "naik", "start": 3.0, "end": 3.4},
                    {"word": "85", "start": 3.5, "end": 3.9},
                    {"word": "persen!", "start": 4.0, "end": 4.6},
                ],
            },
            {
                "start": 12.0,
                "end": 28.0,
                "text": "Banyak orang gagal karena tidak paham pola ini dan langsung menyerah.",
                "words": [
                    {"word": "Banyak", "start": 12.1, "end": 12.6},
                    {"word": "orang", "start": 12.7, "end": 13.1},
                    {"word": "gagal", "start": 13.2, "end": 13.7},
                    {"word": "karena", "start": 13.8, "end": 14.3},
                    {"word": "tidak", "start": 14.4, "end": 14.8},
                    {"word": "paham", "start": 14.9, "end": 15.4},
                    {"word": "pola", "start": 15.5, "end": 16.0},
                    {"word": "ini", "start": 16.1, "end": 16.5},
                    {"word": "anjir", "start": 20.0, "end": 20.5},
                    {"word": "gila", "start": 20.6, "end": 21.1},
                    {"word": "clutch!", "start": 21.2, "end": 21.9},
                ],
            },
        ],
    }
    (proj / "input.json").write_text(json.dumps(input_json), encoding="utf-8")
    return proj


def test_save_viral_segments_float_coercion_and_dual_files(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))
    proj = _make_sample_project(tmp_path, "podcast_proj")

    res = segments.save_viral_segments(
        project_name="podcast_proj",
        mode="podcast",
        segments=[
            {
                "title": "Omzet Naik 85 Persen",
                "ai_hook_title": "Tips untuk RAHASIA OMZET NAIK DRASTIS?!",
                "start": 0,  # int! must become float so cut_segments.py:245 never divides by 1000
                "end": 28,
                "explanation": "Strong opening hook with concrete numbers.",
                "score": 91,
                "broll_items": [
                    {
                        "trigger_phrase": "naik 85 persen",
                        "start_offset": 10.0,
                        "duration": 3.5,
                        "template_id": "sleek_stat_badge",
                        "data": {"target_number": "85", "suffix": "%", "label": "Omzet"},
                    }
                ],
            }
        ],
    )

    assert res["status"] == "saved"
    assert res["count"] == 1
    seg = res["segments"][0]
    assert type(seg["start_time"]) is float
    assert type(seg["end_time"]) is float
    assert type(seg["duration"]) is float
    assert seg["start_time"] == 0.0
    assert seg["end_time"] == 28.0
    assert seg["pre_refined"] is True
    assert not seg["hook_title"].startswith("TIPS UNTUK")
    assert seg["hook_title"].isupper()
    assert seg["rubric"]["composite_score"] == 91
    assert seg["broll_items"][0]["audio_snapped"] is True

    txt_data = json.loads((proj / "viral_segments.txt").read_text(encoding="utf-8"))
    json_data = json.loads((proj / "viral_segments.json").read_text(encoding="utf-8"))
    assert txt_data == json_data
    assert type(txt_data["segments"][0]["start_time"]) is float


def test_save_viral_segments_smart_clipping_and_raw_refs(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))
    _make_sample_project(tmp_path, "smart_proj")

    res = segments.save_viral_segments(
        project_name="smart_proj",
        mode="smart_clipping",
        segments=[
            {
                "title": "Spliced Topic",
                "hook_title": "KENAPA BANYAK GAGAL?!",
                "hook": {"start_time": 0, "end_time": 5, "text": "Rahasia bisnis ini"},
                "core": {"start_time": 12, "end_time": 17, "text": "Banyak orang gagal"},
                "payoff": {"start_time": 20, "end_time": 22, "text": "gila clutch"},
            }
        ],
    )
    seg = res["segments"][0]
    assert len(seg["segments_to_splice"]) == 3
    for s, e in seg["segments_to_splice"]:
        assert type(s) is float
        assert type(e) is float
    assert seg["pre_refined"] is True

    raw_res = segments.save_viral_segments(
        project_name="smart_proj",
        mode="podcast",
        min_duration=15.0,
        max_duration=60.0,
        segments=[
            {
                "title": "Raw Ref Clip",
                "start_time_ref": "(0s)",
                "start_text": "Rahasia bisnis ini",
                "end_text": "langsung menyerah",
                "score": 88,
            }
        ],
    )
    raw_seg = raw_res["segments"][0]
    assert type(raw_seg["start_time"]) is float
    assert raw_seg["duration"] >= 15.0


def test_read_transcript_formats_and_overlap_chunking(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))
    _make_sample_project(tmp_path, "tr_proj")

    tagged = transcript.read_transcript("tr_proj", format="tagged", chunk_size=65)
    assert "(0s)" in tagged["text"]
    assert tagged["total_chunks"] >= 2
    assert tagged["has_more"] is True

    chunk1 = transcript.read_transcript("tr_proj", format="tagged", chunk_index=1, chunk_size=65)
    assert chunk1["chunk_index"] == 1
    assert len(chunk1["text"]) > 0

    words_res = transcript.read_transcript("tr_proj", format="words")
    assert words_res["count"] >= 10
    assert words_res["words"][0]["word"] == "Rahasia"

    srt_res = transcript.read_transcript("tr_proj", format="srt")
    assert "-->" in srt_res["text"]


def test_analysis_guide_and_gaming_signals_and_catalogs(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))
    proj = _make_sample_project(tmp_path, "gaming_proj")
    rms_cache = {
        "version": 1,
        "chunk_sec": 0.1,
        "vocal_bandpass": True,
        "low_cut": 200,
        "high_cut": 3500,
        "rms_values": [10.0] * 200 + [500.0, 600.0, 550.0] + [10.0] * 100,
        "mean": 25.0,
        "std": 45.0,
    }
    (proj / "rms_cache.json").write_text(json.dumps(rms_cache), encoding="utf-8")

    for mode in ("podcast", "smart_clipping", "gaming"):
        guide = transcript.get_analysis_guide(mode=mode)
        assert guide["mode"] == mode
        assert len(guide["rules"]) >= 4
        assert "output_schema" in guide

    gaming = transcript.analyze_gaming_signals("gaming_proj", num_segments=2, min_duration=10, max_duration=30)
    assert gaming["signals_summary"]["audio_events_count"] >= 1
    assert gaming["signals_summary"]["keyword_events_count"] >= 1
    assert len(gaming["segments"]) >= 1

    brolls = transcript.list_broll_templates()
    assert brolls["count"] >= 7

    presets = transcript.list_subtitle_presets()
    assert "Hormozi (Classic)" in presets["preset_names"]
    assert len(presets["fonts"]) == 5


def test_project_and_subtitle_tools_and_security(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))
    proj = _make_sample_project(tmp_path, "sub_proj")

    assert projects.list_projects()["count"] == 1
    detail = projects.get_project("sub_proj")
    assert detail["has_transcript"] is True

    subs_dir = proj / "subs"
    subs_dir.mkdir(exist_ok=True)
    upd = subtitles.update_clip_subtitles(
        project_name="sub_proj",
        filename="clip_001.srt",
        cues=[{"start": 0.0, "end": 2.5, "text": "Edited Subtitle Line"}],
    )
    assert upd["status"] == "updated"
    read_back = subtitles.read_clip_subtitles("sub_proj", "clip_001.srt")
    assert read_back["cues"][0]["text"] == "Edited Subtitle Line"

    with pytest.raises(ValidationError):
        subtitles.read_clip_subtitles("sub_proj", "../input.json")
    with pytest.raises(ValidationError):
        sanitize_project_name("../evil")
    with pytest.raises(SecurityError):
        resolve_input_video_path(str(REPO_ROOT / "api_config.json"), transport_mode="stdio")
    with pytest.raises(SecurityError):
        resolve_input_video_path(str(tmp_path.parent / "outside.mp4"), transport_mode="http")

    with pytest.raises(ValidationError):
        projects.delete_project("sub_proj", confirm=False)

    projects.rename_project("sub_proj", "sub_proj_v2")
    renamed_proj = tmp_path / "sub_proj_v2"
    (renamed_proj / "burned_sub").mkdir(exist_ok=True)
    (renamed_proj / "burned_sub" / "001_91_Test_Clip.mp4").write_bytes(b"mp4")
    segments.save_viral_segments("sub_proj_v2", [{"title": "Test Clip", "start_time": 0, "end_time": 20, "score": 91}])

    clips_res = projects.list_clips("sub_proj_v2")
    assert clips_res["count"] == 1
    assert clips_res["clips"][0]["score"] == 91.0

    exp = projects.export_project("sub_proj_v2")
    assert Path(exp["zip_path"]).is_file()
    projects.delete_project("sub_proj_v2", confirm=True)
    assert projects.list_projects()["count"] == 0


def test_redaction_and_hex_to_ass_color(monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_MCP_TOKEN", "mcp-tok-xyz987")
    raw = (
        "Running main_improved.py --api-key AIzaSySecretKey123456 "
        "Authorization: Bearer mcp-tok-xyz987 sk-proj-abcdef1234567890"
    )
    clean = redact_sensitive_text(raw)
    assert "AIzaSySecretKey123456" not in clean
    assert "mcp-tok-xyz987" not in clean
    assert "sk-proj-abcdef1234567890" not in clean

    assert jobs.hex_to_ass_color("#FFD700") == "&H0000D7FF&"
    assert jobs.hex_to_ass_color("#00FF00") == "&H0000FF00&"
    assert jobs.hex_to_ass_color("#F0A") == "&H00AA00FF&"
    cfg = jobs.build_subtitle_config(subtitle_preset="Hormozi (Classic)")
    assert cfg["highlight_color"] == "&H0000FF00&"
    assert cfg["base_color"] == "&H00FFFFFF&"

    custom_cfg = jobs.build_subtitle_config(
        subtitle_preset="Hormozi (Classic)",
        subtitle_config={
            "font_name": "Poppins-ExtraBold",
            "font_size": 42,
            "bold": False,
            "italic": True,
            "uppercase": "true",
            "highlight_color": "#0F8",
        },
    )
    assert custom_cfg["font"] == "Poppins-ExtraBold"
    assert custom_cfg["base_size"] == 42
    assert custom_cfg["bold"] == 0
    assert custom_cfg["italic"] == 1
    assert custom_cfg["uppercase"] is True
    assert custom_cfg["highlight_color"] == "&H0088FF00&"


def test_prepare_render_reburn_with_mocked_job_manager(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))
    proj = _make_sample_project(tmp_path, "job_proj")
    (proj / "subs").mkdir(exist_ok=True)
    (proj / "subs" / "001.json").write_text(json.dumps({"segments": []}), encoding="utf-8")

    started_requests = []

    class _FakeJob:
        def __init__(self, job_id, req):
            self.job_id = job_id
            self.request = req
            self.status = "running"
            self.output_dir = str(proj)
            self.lock = threading.RLock()
            self.events = [
                {
                    "id": 0,
                    "event": "log",
                    "data": {
                        "message": "Started --api-key SECRET123",
                        "extra_cmd": "Authorization: Bearer mcp-tok-leak99",
                        "nested": ["sk-proj-secret1234567890"],
                    },
                }
            ]

        def to_status_response(self):
            m = MagicMock()
            m.model_dump.return_value = {
                "job_id": self.job_id,
                "status": self.status,
                "stage": "Starting",
                "percent": 0,
                "output_dir": self.output_dir,
                "error": "AIzaSySecretKey123456",
            }
            return m

    fake_jm = MagicMock()
    fake_jm.lock = threading.RLock()
    fake_job = _FakeJob("job_001", None)

    def _fake_start(req):
        started_requests.append(req)
        return fake_job

    fake_jm.start_job.side_effect = _fake_start
    fake_jm.get_job.return_value = fake_job
    fake_jm.get_active_job.return_value = fake_job
    fake_jm.jobs = {"job_001": fake_job}
    fake_jm.is_running.return_value = True
    fake_jm.cancel_job_sync.return_value = True

    fake_jm_mod = types.ModuleType("webui.backend.core.job_manager")
    fake_jm_mod.job_manager = fake_jm

    # Reload webui.backend.config / schemas against VIRALCUTTER_OUTPUT_DIR=tmp_path
    import webui.backend.config as wb_cfg
    import webui.backend.schemas.jobs as wb_schemas
    from webui.backend.core.job_manager import JobConflictError

    fake_jm_mod.JobConflictError = JobConflictError
    monkeypatch.setattr(wb_cfg, "VIRALS_DIR", tmp_path)
    monkeypatch.setattr(wb_schemas, "VIRALS_DIR", tmp_path)
    monkeypatch.setitem(sys.modules, "webui.backend.core.job_manager", fake_jm_mod)

    p_res = jobs.prepare_video(url="https://youtube.com/watch?v=abc")
    assert p_res["job_id"] == "job_001"
    assert "AIzaSySecretKey123456" not in str(p_res)
    assert started_requests[-1].transcribe_only is True
    assert started_requests[-1].ai_backend == "manual"

    # Reject protected 'uploads' project_name when importing video_path
    local_vid = tmp_path / "clip_in.mp4"
    local_vid.write_bytes(b"mp4")
    with pytest.raises(SecurityError):
        jobs.prepare_video(video_path=str(local_vid), project_name="uploads")

    # Reject combining project_name with url / gdrive_url / gdrive_file_id
    for bad_kwargs in (
        {"project_name": "job_proj", "url": "https://youtube.com/watch?v=abc"},
        {"project_name": "job_proj", "gdrive_url": "https://drive.google.com/file/d/123"},
        {"project_name": "job_proj", "gdrive_file_id": "file123"},
    ):
        with pytest.raises(ValidationError):
            jobs.prepare_video(**bad_kwargs)

    with pytest.raises(FileNotFoundError):
        jobs.render_clips(project_name="job_proj")

    segments.save_viral_segments("job_proj", [{"title": "Clip 1", "start_time": 0, "end_time": 20}])
    r_res = jobs.render_clips(project_name="job_proj", subtitle_preset="Hormozi (Classic)")
    assert r_res["segment_count"] == 1
    assert started_requests[-1].use_existing_segments is True
    assert started_requests[-1].subtitle_config["highlight_color"] == "&H0000FF00&"

    jobs.reburn_subtitles(project_name="job_proj")
    assert started_requests[-1].workflow == "3"
    assert started_requests[-1].burn_only is True
    assert started_requests[-1].use_existing_segments is True

    # reburn_subtitles requires *.json in subs/ (not just any file like .srt)
    (proj / "subs" / "001.json").unlink()
    (proj / "subs" / "001.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        jobs.reburn_subtitles(project_name="job_proj")

    logs = jobs.get_job_logs(job_id="job_001")
    ev_data = logs["events"][0]["data"]
    assert "SECRET123" not in ev_data["message"]
    assert "mcp-tok-leak99" not in ev_data["extra_cmd"]
    assert "sk-proj-secret1234567890" not in ev_data["nested"][0]
    assert "[REDACTED]" in ev_data["message"]

    # Secret redaction in get_job_status and get_system_info
    status_res = jobs.get_job_status(job_id="job_001")
    assert "AIzaSySecretKey123456" not in str(status_res)
    sys_info = projects.get_system_info()
    assert "AIzaSySecretKey123456" not in str(sys_info["active_job"])

    # JobConflictError propagates when start_job raises
    from webui.backend.core.job_manager import JobConflictError

    fake_jm.start_job.side_effect = JobConflictError("A job is currently in progress")
    with pytest.raises(JobConflictError):
        jobs.prepare_video(url="https://youtube.com/watch?v=conflict")

    # wait=True completes cleanly and HTTP wait=True caps excessive timeout
    fake_jm.start_job.side_effect = _fake_start
    fake_job.status = "completed"
    wait_res = jobs.prepare_video(url="https://youtube.com/watch?v=done", wait=True, timeout=5.0)
    assert wait_res["timed_out"] is False
    assert wait_res["status"] == "completed"

    fake_job.status = "running"
    monkeypatch.setattr(jobs, "HTTP_MAX_WAIT_SECONDS", 1.0)
    monkeypatch.setattr(jobs.time, "sleep", lambda *_a: None)
    ticks = iter([0.0, 0.5, 2.0])
    monkeypatch.setattr(jobs.time, "monotonic", lambda: next(ticks, 2.0))
    http_wait_res = jobs.prepare_video(
        url="https://youtube.com/watch?v=http_wait",
        wait=True,
        timeout=1800.0,
        transport_mode="http",
    )
    assert http_wait_res["timed_out"] is True
    assert "warning" in http_wait_res

    cancel_res = jobs.cancel_job(job_id="job_001")
    assert cancel_res["cancelled"] is True


def _load_main_improved_with_stubs(monkeypatch):
    """Import main_improved with lightweight stubs and zero global state leaks."""
    import importlib

    monkeypatch.setattr(builtins, "print", builtins.print)
    monkeypatch.setattr(warnings, "filters", list(warnings.filters))
    for env_key in ("ORT_LOGGING_LEVEL", "TF_CPP_MIN_LOG_LEVEL"):
        if env_key in os.environ:
            monkeypatch.setenv(env_key, os.environ[env_key])
        else:
            monkeypatch.delenv(env_key, raising=False)

    scripts_pkg = importlib.import_module("scripts")
    script_stubs = {}
    for mod_name in (
        "scripts.download_video",
        "scripts.transcribe_video",
        "scripts.create_viral_segments",
        "scripts.cut_segments",
        "scripts.preserve_segments",
        "scripts.refine_segments",
        "scripts.transcribe_cuts",
        "scripts.adjust_subtitles",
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
    ):
        m = MagicMock()
        m.__name__ = mod_name
        script_stubs[mod_name] = m
        monkeypatch.setitem(sys.modules, mod_name, m)
        attr_name = mod_name.split(".", 1)[1]
        monkeypatch.setattr(scripts_pkg, attr_name, m, raising=False)

    script_stubs["scripts.subtitle_fonts"].DEFAULT_FONT_ID = "montserrat_extrabold"
    script_stubs["scripts.subtitle_fonts"].resolve_font.return_value = {
        "id": "montserrat_extrabold",
        "family": "Montserrat",
        "filename": "Montserrat-ExtraBold.ttf",
    }
    script_stubs["scripts.watermark"].build_config.return_value = {"mode": "disabled"}
    script_stubs["scripts.gaming_split"].is_vertical_video.return_value = False
    script_stubs["scripts.gaming_split"].get_max_render_workers.return_value = 1

    i18n_pkg = types.ModuleType("i18n")
    i18n_mod = types.ModuleType("i18n.i18n")
    i18n_mod.I18nAuto = lambda: (lambda s: s)
    monkeypatch.setitem(sys.modules, "i18n", i18n_pkg)
    monkeypatch.setitem(sys.modules, "i18n.i18n", i18n_mod)

    monkeypatch.delitem(sys.modules, "main_improved", raising=False)
    main_mod = importlib.import_module("main_improved")
    monkeypatch.setitem(sys.modules, "main_improved", main_mod)
    return main_mod, script_stubs


def test_main_improved_transcribe_only_behavior(tmp_path, monkeypatch, capsys):
    proj = _make_sample_project(tmp_path, "to_proj")
    main_mod, stubs = _load_main_improved_with_stubs(monkeypatch)
    monkeypatch.setattr(main_mod, "extract_cached_audio", lambda *_a, **_kw: None)
    stubs["scripts.transcribe_video"].transcribe.return_value = (str(proj / "input.srt"), str(proj / "input.tsv"))

    monkeypatch.setattr("builtins.input", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("input() called")))
    monkeypatch.setattr(sys, "argv", ["main_improved.py", "--project-path", str(proj), "--transcribe-only"])

    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code == 0

    stubs["scripts.transcribe_video"].transcribe.assert_called_once()
    stubs["scripts.create_viral_segments"].create.assert_not_called()
    stubs["scripts.cut_segments"].cut.assert_not_called()
    out = capsys.readouterr().out
    assert "Process completed!" in out


def test_main_improved_use_existing_segments_and_refine_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))

    # Prepare all project fixtures BEFORE stubbing scripts.* modules
    proj_pod = _make_sample_project(tmp_path, "pod_existing")
    segments.save_viral_segments("pod_existing", [{"title": "Clip", "start_time": 0, "end_time": 20}])

    proj_sc = _make_sample_project(tmp_path, "sc_existing")
    segments.save_viral_segments(
        "sc_existing",
        [
            {
                "title": "Spliced",
                "hook": {"start_time": 0, "end_time": 5, "text": "a"},
                "core": {"start_time": 12, "end_time": 17, "text": "b"},
                "payoff": {"start_time": 20, "end_time": 22, "text": "c"},
            }
        ],
    )

    proj_gm = _make_sample_project(tmp_path, "gm_existing")
    (proj_gm / "viral_segments.json").write_text(
        json.dumps({"segments": [{"title": "Clutch", "start_time": 0.0, "end_time": 20.0, "duration": 20.0, "score": 90}]}),
        encoding="utf-8",
    )

    proj_missing = _make_sample_project(tmp_path, "missing_segs")

    # 1. Podcast with pre_refined=True skips create_viral_segments AND Step 3.6 refine_segments
    main_mod, stubs = _load_main_improved_with_stubs(monkeypatch)
    monkeypatch.setattr(main_mod, "extract_cached_audio", lambda *_a, **_kw: None)
    stubs["scripts.transcribe_video"].transcribe.return_value = (str(proj_pod / "input.srt"), str(proj_pod / "input.tsv"))
    monkeypatch.setattr("builtins.input", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("input() called")))
    monkeypatch.setattr(
        sys,
        "argv",
        ["main_improved.py", "--project-path", str(proj_pod), "--use-existing-segments", "--workflow", "2", "--skip-prompts"],
    )
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code == 0
    stubs["scripts.create_viral_segments"].create.assert_not_called()
    stubs["scripts.refine_segments"].refine_to_sentence_boundaries.assert_not_called()
    stubs["scripts.cut_segments"].cut.assert_called_once()

    # 2. Smart clipping with segments_to_splice skips smart_clipping pipeline AND Step 3.6
    main_mod, stubs = _load_main_improved_with_stubs(monkeypatch)
    monkeypatch.setattr(main_mod, "extract_cached_audio", lambda *_a, **_kw: None)
    stubs["scripts.transcribe_video"].transcribe.return_value = (str(proj_sc / "input.srt"), str(proj_sc / "input.tsv"))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "main_improved.py",
            "--project-path",
            str(proj_sc),
            "--smart-clipping",
            "--use-existing-segments",
            "--workflow",
            "2",
            "--skip-prompts",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code == 0
    stubs["scripts.smart_clipping"].run_smart_clipping_pipeline.assert_not_called()
    stubs["scripts.refine_segments"].refine_to_sentence_boundaries.assert_not_called()

    # 3. Gaming mode with viral_segments.json skips gaming_scorer AND Step 3.6
    main_mod, stubs = _load_main_improved_with_stubs(monkeypatch)
    monkeypatch.setattr(main_mod, "extract_cached_audio", lambda *_a, **_kw: None)
    stubs["scripts.transcribe_video"].transcribe.return_value = (str(proj_gm / "input.srt"), str(proj_gm / "input.tsv"))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "main_improved.py",
            "--project-path",
            str(proj_gm),
            "--pipeline-mode",
            "gaming",
            "--use-existing-segments",
            "--workflow",
            "2",
            "--skip-prompts",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code == 0
    stubs["scripts.gaming_scorer"].run_gaming_clipping_pipeline.assert_not_called()
    stubs["scripts.refine_segments"].refine_to_sentence_boundaries.assert_not_called()

    # 4. Missing viral_segments with --use-existing-segments in workflow 1 exits 1
    main_mod, stubs = _load_main_improved_with_stubs(monkeypatch)
    monkeypatch.setattr(main_mod, "extract_cached_audio", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["main_improved.py", "--project-path", str(proj_missing), "--use-existing-segments", "--workflow", "1"],
    )
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code == 1

    # 5. Missing viral_segments with --use-existing-segments in workflow 3 / --burn-only does NOT exit 1
    for extra_flags in (["--workflow", "3"], ["--burn-only"]):
        main_mod, stubs = _load_main_improved_with_stubs(monkeypatch)
        monkeypatch.setattr(main_mod, "extract_cached_audio", lambda *_a, **_kw: None)
        monkeypatch.setattr(
            sys,
            "argv",
            ["main_improved.py", "--project-path", str(proj_missing), "--use-existing-segments", "--skip-prompts", *extra_flags],
        )
        main_mod.main()
        stubs["scripts.burn_subtitles"].burn.assert_called_once()


def test_job_run_request_to_cli_args_mcp_flags(monkeypatch):
    import importlib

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
        monkeypatch.setitem(sys.modules, "pydantic", pydantic_stub)

    try:
        import fastapi  # noqa: F401
    except ImportError:
        fastapi_stub = types.ModuleType("fastapi")
        fastapi_stub.HTTPException = Exception
        fastapi_stub.status = types.SimpleNamespace(HTTP_400_BAD_REQUEST=400, HTTP_403_FORBIDDEN=403, HTTP_404_NOT_FOUND=404)
        monkeypatch.setitem(sys.modules, "fastapi", fastapi_stub)

    gs_stub = types.ModuleType("scripts.gaming_split")
    gs_stub.is_vertical_video = lambda *_a, **_kw: False
    monkeypatch.setitem(sys.modules, "scripts.gaming_split", gs_stub)
    if "scripts" in sys.modules:
        monkeypatch.setattr(sys.modules["scripts"], "gaming_split", gs_stub, raising=False)

    had_jobs_mod = "webui.backend.schemas.jobs" in sys.modules
    if had_jobs_mod:
        monkeypatch.delitem(sys.modules, "webui.backend.schemas.jobs", raising=False)
    pre_keys = set(sys.modules.keys())
    try:
        jobs_schema_mod = importlib.import_module("webui.backend.schemas.jobs")
        if had_jobs_mod:
            monkeypatch.setitem(sys.modules, "webui.backend.schemas.jobs", jobs_schema_mod)

        req = jobs_schema_mod.JobRunRequest(
            input_source="existing",
            project_path="/tmp/demo",
            transcribe_only=True,
            use_existing_segments=True,
            ai_backend="manual",
        )
        cli = req.to_cli_args(python_exec="python3", script_path="main_improved.py")
        assert "--transcribe-only" in cli
        assert "--use-existing-segments" in cli
        assert "--ai-backend" in cli
        assert cli[cli.index("--ai-backend") + 1] == "manual"
    finally:
        for k in list(sys.modules.keys()):
            if k not in pre_keys and (k == "webui" or k.startswith("webui.")):
                sys.modules.pop(k, None)


def test_save_viral_segments_edge_cases_and_validation(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))
    proj = _make_sample_project(tmp_path, "edge_seg_proj")

    # Empty segments list rejected
    with pytest.raises(ValidationError):
        segments.save_viral_segments("edge_seg_proj", [])

    # Non-dict segment rejected
    with pytest.raises(ValidationError):
        segments.save_viral_segments("edge_seg_proj", ["not-a-dict"])

    # Missing start or end/duration rejected
    with pytest.raises(ValidationError):
        segments.save_viral_segments("edge_seg_proj", [{"title": "No Start", "end_time": 10}])
    with pytest.raises(ValidationError):
        segments.save_viral_segments("edge_seg_proj", [{"title": "No End", "start_time": 5}])

    # Invalid / reversed end <= start rejected
    with pytest.raises(ValidationError):
        segments.save_viral_segments("edge_seg_proj", [{"title": "Reversed", "start_time": 20, "end_time": 10}])
    with pytest.raises(ValidationError):
        segments.save_viral_segments("edge_seg_proj", [{"title": "ZeroLen", "start_time": 12, "end_time": 12}])

    # Invalid / reversed splice pair rejected
    with pytest.raises(ValidationError):
        segments.save_viral_segments(
            "edge_seg_proj",
            [{"title": "BadSplice", "segments_to_splice": [[10, 5]]}],
        )
    with pytest.raises(ValidationError):
        segments.save_viral_segments(
            "edge_seg_proj",
            [{"title": "ZeroSplice", "segments_to_splice": [[5, 5]]}],
        )

    # Smart-clipping with no valid ranges rejected
    with pytest.raises(ValidationError):
        segments.save_viral_segments(
            "edge_seg_proj",
            [{"title": "BadSmart", "hook": {"start_time": 10, "end_time": 5}}],
        )

    # Nested segments_to_splice with int and string timestamps coerces all values to float
    res = segments.save_viral_segments(
        "edge_seg_proj",
        [
            {
                "title": "Nested Splice Coercion",
                "segments_to_splice": [[0, 5], ["12s", "00:25"]],
            }
        ],
    )
    seg = res["segments"][0]
    assert seg["segments_to_splice"] == [[0.0, 5.0], [12.0, 25.0]]
    for pair in seg["segments_to_splice"]:
        assert type(pair[0]) is float
        assert type(pair[1]) is float
    assert type(seg["start_time"]) is float
    assert type(seg["end_time"]) is float
    assert type(seg["duration"]) is float

    # Dual atomic files written cleanly with zero leftover .tmp.* artifacts
    leftover_tmps = [p for p in proj.iterdir() if ".tmp." in p.name]
    assert leftover_tmps == []
    txt_data = json.loads((proj / "viral_segments.txt").read_text(encoding="utf-8"))
    json_data = json.loads((proj / "viral_segments.json").read_text(encoding="utf-8"))
    assert txt_data == json_data
    assert type(txt_data["segments"][0]["segments_to_splice"][0][0]) is float


def test_security_edge_cases_traversal_and_redaction(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))
    _make_sample_project(tmp_path, "sec_proj")

    # Project traversal, null bytes, and protected 'uploads' directory
    for bad_proj in ("../escape", "sub/dir", "sub\\dir", "bad\x00proj", ""):
        with pytest.raises(ValidationError):
            sanitize_project_name(bad_proj)

    with pytest.raises(SecurityError):
        projects.get_project("uploads")
    with pytest.raises(SecurityError):
        projects.delete_project("uploads", confirm=True)

    # Subtitle path traversal, null bytes, forbidden filenames, bad extensions
    for bad_file in ("../input.json", "nested/a.srt", "a\\b.srt", "a\x00.srt"):
        with pytest.raises(ValidationError):
            subtitles.read_clip_subtitles("sec_proj", bad_file)
    for forbidden in ("api_config.json", "credentials.json", "token_drive.json", ".env"):
        with pytest.raises(SecurityError):
            subtitles.read_clip_subtitles("sec_proj", forbidden)
    with pytest.raises(ValidationError):
        subtitles.read_clip_subtitles("sec_proj", "malware.exe")

    # Input video null bytes & forbidden filenames in both stdio and http
    with pytest.raises(ValidationError):
        resolve_input_video_path("bad\x00.mp4", transport_mode="stdio")
    with pytest.raises(SecurityError):
        resolve_input_video_path(str(REPO_ROOT / "credentials.json"), transport_mode="stdio")
    with pytest.raises(SecurityError):
        resolve_input_video_path(str(REPO_ROOT / ".env"), transport_mode="http")

    # delete_project(confirm=False) preserves project
    with pytest.raises(ValidationError):
        projects.delete_project("sec_proj", confirm=False)
    assert (tmp_path / "sec_proj").is_dir()

    # Log redaction covers --api-key=, --api-key, Bearer, AIza..., sk-..., VIRALCUTTER_MCP_TOKEN
    monkeypatch.setenv("VIRALCUTTER_MCP_TOKEN", "live-mcp-tok-42")
    raw_log = (
        "cmd --api-key=inlineSecret99 --api-key spacedSecret88 "
        "Authorization: Bearer live-mcp-tok-42 "
        "AIzaSyTestGoogleKey12345 sk-test-OpenAIKey987654"
    )
    scrubbed = redact_sensitive_text(raw_log)
    for secret in ("inlineSecret99", "spacedSecret88", "live-mcp-tok-42", "AIzaSyTestGoogleKey12345", "sk-test-OpenAIKey987654"):
        assert secret not in scrubbed


def test_resolve_project_dir_youtube_titles_and_boundaries(tmp_path, monkeypatch):
    virals_dir = tmp_path / "virals"
    virals_dir.mkdir()
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(virals_dir))

    yt_title = "KEJAR SETORAN - dr. TIRTA!!"
    yt_proj = _make_sample_project(virals_dir, yt_title)
    (virals_dir / "uploads").mkdir()

    resolved = resolve_project_dir(yt_title)
    assert resolved == yt_proj.resolve()
    assert projects.get_project(yt_title)["name"] == yt_title
    assert "Rahasia" in transcript.read_transcript(yt_title, format="tagged")["text"]

    for bad_name in ("../evil", "a/b", "a\\b", "", "   ", ".", "..", 123, "proj\x00evil"):
        with pytest.raises(ValidationError):
            resolve_project_dir(bad_name)

    for protected_name in ("uploads", "UPLOADS"):
        with pytest.raises(SecurityError):
            resolve_project_dir(protected_name)

    # must_exist=False falls back to sanitize_project_name when raw directory does not exist
    new_dir = resolve_project_dir("New YouTube Title!", must_exist=False)
    assert new_dir == (virals_dir / sanitize_project_name("New YouTube Title!")).resolve()

    # rename_project works on a YouTube-titled directory
    renamed = projects.rename_project(yt_title, "KEJAR_SETORAN_RENAMED")
    assert renamed["new_name"] == "KEJAR_SETORAN_RENAMED"
    assert (virals_dir / "KEJAR_SETORAN_RENAMED").is_dir()

    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir()
    escape_link = virals_dir / "escape_link"
    uploads_link = virals_dir / "uploads_link"
    uploads_dir = virals_dir / "uploads"
    try:
        escape_link.symlink_to(outside_dir, target_is_directory=True)
        uploads_link.symlink_to(uploads_dir, target_is_directory=True)
    except OSError:
        orig_resolve = Path.resolve

        def _mock_resolve(self, strict=False):
            if self.parent == orig_resolve(virals_dir):
                if self.name == "escape_link":
                    return orig_resolve(outside_dir)
                if self.name == "uploads_link":
                    return orig_resolve(uploads_dir)
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", _mock_resolve)

    with pytest.raises(SecurityError):
        resolve_project_dir("escape_link")
    with pytest.raises(SecurityError):
        resolve_project_dir("uploads_link")


def test_prepare_video_default_model_is_medium(tmp_path, monkeypatch):
    assert inspect.signature(jobs.prepare_video).parameters["model"].default == "medium"

    reg = build_registry()
    model_prop = reg.tools["prepare_video"].input_schema["properties"]["model"]
    assert model_prop["default"] == "medium"

    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))
    started_requests = []

    class _FakeJob:
        def to_status_response(self):
            m = MagicMock()
            m.model_dump.return_value = {"job_id": "job_med", "status": "running"}
            return m

    fake_jm = MagicMock()
    fake_jm.start_job.side_effect = lambda req: (started_requests.append(req), _FakeJob())[1]

    fake_jm_mod = types.ModuleType("webui.backend.core.job_manager")
    fake_jm_mod.job_manager = fake_jm

    monkeypatch.setitem(sys.modules, "webui.backend.core.job_manager", fake_jm_mod)

    res = jobs.prepare_video(url="https://youtube.com/watch?v=medium_check")
    assert res["job_id"] == "job_med"
    assert started_requests[-1].model == "medium"


def test_windows_installer_and_requirements_pins():
    req_text = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "setuptools<81" in req_text
    assert "ctranslate2==4.4.0" in req_text
    assert "av==11.0.0" in req_text

    for bat_name in ("install_dependencies.bat", "install_dependencies_advanced_LocalLLM.bat"):
        bat_text = (REPO_ROOT / bat_name).read_text(encoding="utf-8")
        assert "==1.20.1" not in bat_text
        assert "uv venv --python 3.11" in bat_text
        assert re.search(r'(?m)^\s*uv pip install "onnxruntime-gpu>=', bat_text)
        assert re.search(r'(?m)^\s*uv pip install "onnxruntime>=', bat_text)
        assert "--only-binary av" in bat_text
        assert "--override" in bat_text
        assert "ctranslate2==4.6.0" in bat_text
        assert "av>=11.0.0,<13" in bat_text
        assert "if errorlevel 1" in bat_text
        assert "uv pip check" in bat_text


def test_main_improved_gdrive_file_id_output_dir_and_stale_cuts(tmp_path, monkeypatch):
    out_dir = tmp_path / "custom_virals"
    out_dir.mkdir()
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(out_dir))

    # Prepare fixtures BEFORE stubbing scripts.* modules
    gdrive_proj = _make_sample_project(out_dir, "gdrive_proj")
    stale_proj = _make_sample_project(out_dir, "stale_cuts_proj")
    cuts_dir = stale_proj / "cuts"
    cuts_dir.mkdir()
    old_cut = cuts_dir / "000_old.mp4"
    old_cut.write_bytes(b"old-cut")
    old_ts = old_cut.stat().st_mtime - 60.0
    os.utime(old_cut, (old_ts, old_ts))
    segments.save_viral_segments("stale_cuts_proj", [{"title": "Updated", "start_time": 0, "end_time": 20}])

    # 1. --gdrive-file-id --transcribe-only reaches download_from_gdrive_file_id with base_root=VIRALCUTTER_OUTPUT_DIR
    main_mod, stubs = _load_main_improved_with_stubs(monkeypatch)
    monkeypatch.setattr(main_mod, "extract_cached_audio", lambda *_a, **_kw: None)
    stubs["scripts.download_video"].download_from_gdrive_file_id.return_value = (
        str(gdrive_proj / "input.mp4"),
        str(gdrive_proj),
    )
    stubs["scripts.transcribe_video"].transcribe.return_value = (
        str(gdrive_proj / "input.srt"),
        str(gdrive_proj / "input.tsv"),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["main_improved.py", "--gdrive-file-id", "file_abc123", "--gdrive-file-name", "talk.mp4", "--transcribe-only"],
    )
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code == 0
    stubs["scripts.download_video"].download_from_gdrive_file_id.assert_called_once_with(
        "file_abc123",
        file_name="talk.mp4",
        base_root=str(out_dir),
    )

    # 2. Stale cuts/ regenerated automatically when viral_segments.txt is newer than cuts/
    main_mod, stubs = _load_main_improved_with_stubs(monkeypatch)
    monkeypatch.setattr(main_mod, "extract_cached_audio", lambda *_a, **_kw: None)
    stubs["scripts.transcribe_video"].transcribe.return_value = (
        str(stale_proj / "input.srt"),
        str(stale_proj / "input.tsv"),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["main_improved.py", "--project-path", str(stale_proj), "--use-existing-segments", "--workflow", "2", "--skip-prompts"],
    )
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code == 0
    stubs["scripts.cut_segments"].cut.assert_called_once()
    assert stubs["scripts.cut_segments"].cut.call_args.kwargs["skip_video"] is False


def test_transcript_pagination_overlap_and_gaming_warnings(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))
    proj = tmp_path / "long_tr"
    proj.mkdir()
    (proj / "input.mp4").write_bytes(b"mp4")

    # >2000-char transcript for real overlap test
    segs = []
    for i in range(60):
        s_t = float(i * 5)
        e_t = s_t + 4.5
        segs.append(
            {
                "start": s_t,
                "end": e_t,
                "text": f"Segment {i:02d} discusses viral storytelling retention mechanics number {i}.",
                "words": [
                    {"word": f"w{i}_a", "start": s_t, "end": s_t + 1.0},
                    {"word": f"w{i}_b", "start": s_t + 1.5, "end": s_t + 2.5},
                ],
            }
        )
    (proj / "input.json").write_text(json.dumps({"language": "en", "segments": segs}), encoding="utf-8")

    c0 = transcript.read_transcript("long_tr", format="tagged", chunk_index=0, chunk_size=2000)
    c1 = transcript.read_transcript("long_tr", format="tagged", chunk_index=1, chunk_size=2000)
    assert c0["total_chars"] > 2000
    assert c0["has_more"] is True
    tail_tokens = c0["text"].split()[-10:]
    assert any(tok in c1["text"] for tok in tail_tokens)

    # Time window + offset/limit pagination on words, segments, srt
    w_page = transcript.read_transcript("long_tr", format="words", start_time=10.0, end_time=22.0, offset=1, limit=2)
    assert w_page["count"] == 2
    assert w_page["has_more"] is True
    assert w_page["next_offset"] == 3
    assert all(w["end"] >= 10.0 and w["start"] <= 22.0 for w in w_page["words"])

    s_page = transcript.read_transcript("long_tr", format="segments", start_time=10.0, end_time=25.0, offset=0, limit=2)
    assert s_page["count"] == 2
    assert s_page["has_more"] is True

    srt_page = transcript.read_transcript("long_tr", format="srt", start_time=10.0, end_time=25.0, offset=0, limit=2)
    assert "-->" in srt_page["text"]
    assert srt_page["has_more"] is True

    # Whitespace-only blank lines in input.srt fallback
    srt_proj = tmp_path / "srt_ws"
    srt_proj.mkdir()
    (srt_proj / "input.srt").write_bytes(
        b"1\r\n00:00:00,000 --> 00:00:02,000\r\nFirst line\r\n   \t  \r\n2\r\n00:00:03,000 --> 00:00:05,000\r\nSecond line\r\n"
    )
    srt_segs = transcript.read_transcript("srt_ws", format="segments")
    assert srt_segs["count"] == 2
    assert srt_segs["segments"][0]["text"] == "First line"
    assert srt_segs["segments"][1]["text"] == "Second line"

    # Gaming detector errors surface in warnings instead of silent swallow
    from scripts import gaming_audio_detector

    monkeypatch.setattr(
        gaming_audio_detector,
        "extract_audio_rms_curve",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("ffmpeg missing")),
    )
    gm = transcript.analyze_gaming_signals("long_tr")
    assert any("ffmpeg missing" in w for w in gm["warnings"])
    assert "facecam_box" in gm


def test_subtitles_word_rescale_segments_broll_and_registry_fixes(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))
    proj = _make_sample_project(tmp_path, "sub_adv")
    subs_dir = proj / "subs"
    subs_dir.mkdir()

    # 1. Updating .json cue timing without changing text rescales words proportionally
    json_sub = {
        "segments": [
            {
                "start": 0.0,
                "end": 10.0,
                "text": "Hello world",
                "words": [
                    {"word": "Hello", "start": 0.0, "end": 4.0},
                    {"word": "world", "start": 4.0, "end": 10.0},
                ],
            }
        ]
    }
    (subs_dir / "clip.json").write_text(json.dumps(json_sub), encoding="utf-8")
    subtitles.update_clip_subtitles(
        "sub_adv",
        "clip.json",
        cues=[{"start": 2.0, "end": 7.0, "text": "Hello world"}],
    )
    updated_json = json.loads((subs_dir / "clip.json").read_text(encoding="utf-8"))
    words_out = updated_json["segments"][0]["words"]
    assert words_out[0]["start"] == 2.0
    assert words_out[0]["end"] == 4.0
    assert words_out[1]["start"] == 4.0
    assert words_out[1]["end"] == 7.0

    # Malformed .json raises ValidationError instead of silently wiping file
    (subs_dir / "bad.json").write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValidationError):
        subtitles.update_clip_subtitles("sub_adv", "bad.json", cues=[{"start": 0, "end": 1, "text": "x"}])

    # Non-finite or end < start raises ValidationError
    with pytest.raises(ValidationError):
        subtitles.update_clip_subtitles("sub_adv", "clip.json", cues=[{"start": 5, "end": 2, "text": "x"}])
    with pytest.raises(ValidationError):
        subtitles.update_clip_subtitles("sub_adv", "clip.srt", cues=[{"start": float("nan"), "end": 2, "text": "x"}])

    # _render_ass strips \r before \N
    subtitles.update_clip_subtitles("sub_adv", "clip.ass", cues=[{"start": 0, "end": 2, "text": "Line1\r\nLine2"}])
    ass_text = (subs_dir / "clip.ass").read_text(encoding="utf-8")
    assert "\r" not in ass_text
    assert "Line1\\NLine2" in ass_text

    # 2. save_viral_segments rejects external broll video_path, min>max, NaN, and preserves score=0
    with pytest.raises(SecurityError):
        segments.save_viral_segments(
            "sub_adv",
            [
                {
                    "title": "Evil Broll",
                    "start_time": 0,
                    "end_time": 20,
                    "broll_items": [
                        {"template_id": "sleek_stat_badge", "start_offset": 1.0, "duration": 3.0, "video_path": "/etc/passwd"}
                    ],
                }
            ],
        )
    with pytest.raises(ValidationError):
        segments.save_viral_segments(
            "sub_adv",
            [{"title": "Clip", "start_time": 0, "end_time": 20}],
            min_duration=30,
            max_duration=10,
        )
    with pytest.raises(ValidationError):
        segments.save_viral_segments(
            "sub_adv",
            [{"title": "Clip", "start_time": float("inf"), "end_time": 20}],
        )
    zero_res = segments.save_viral_segments(
        "sub_adv",
        [{"title": "ZeroScore", "start_time": 0, "end_time": 20, "score": 0}],
    )
    assert zero_res["segments"][0]["score"] == 0

    # 3. Registry schema validation: explicit null allowed on optional params, non-finite rejected
    reg = build_registry()
    ok_null, err_null = validate_schema(
        reg.tools["read_transcript"].input_schema,
        {"project_name": "sub_adv", "chunk_index": None},
    )
    assert ok_null is True, err_null
    ok_nan, err_nan = validate_schema(
        reg.tools["render_clips"].input_schema,
        {"project_name": "sub_adv", "broll_sfx_volume": float("nan")},
    )
    assert ok_nan is False
    assert "finite" in err_nan

    # 4. Projects: nested process_config redaction, symlink exclusion in list_projects, '-' in list_clips, colab mount id=None
    (proj / "process_config.json").write_text(
        json.dumps({"gemini": {"api_key": "AIzaSyNested123456", "note": "Authorization: Bearer mcp-tok-nested"}, "model": "medium"}),
        encoding="utf-8",
    )
    proj_detail = projects.get_project("sub_adv")
    assert "api_key" not in proj_detail["process_config"]["gemini"]
    assert "mcp-tok-nested" not in str(proj_detail["process_config"])

    # list_clips preserves '-' in title matching
    (proj / "burned_sub").mkdir(exist_ok=True)
    (proj / "burned_sub" / "001_90_Pre-Refined_Clip.mp4").write_bytes(b"mp4")
    segments.save_viral_segments("sub_adv", [{"title": "Pre-Refined Clip", "start_time": 0, "end_time": 20, "score": 90}])
    clips_out = projects.list_clips("sub_adv")
    assert clips_out["clips"][0]["hook_title"] == "PRE-REFINED CLIP"

    # list_projects skips symlink escaping VIRALS_DIR
    outside_dir = tmp_path.parent / "outside_proj"
    outside_dir.mkdir(exist_ok=True)
    esc = tmp_path / "escape_proj"
    orig_resolve = Path.resolve

    def _mock_esc_resolve(self, strict=False):
        if self.name == "escape_proj" and self.parent == tmp_path:
            return orig_resolve(outside_dir)
        return orig_resolve(self, strict=strict)

    esc.mkdir(exist_ok=True)
    monkeypatch.setattr(Path, "resolve", _mock_esc_resolve)
    listed = projects.list_projects()
    assert all(p["name"] != "escape_proj" for p in listed["projects"])

    # list_gdrive_videos in colab_mount mode sets id=None
    fake_db = types.ModuleType("webui.drive_browser")
    fake_db.is_colab_drive_available = lambda: True
    fake_db.list_drive_videos = lambda **_kw: [("My Video", "/content/drive/MyDrive/vid.mp4")]
    monkeypatch.setitem(sys.modules, "webui.drive_browser", fake_db)
    gd_res = projects.list_gdrive_videos()
    assert gd_res["mode"] == "colab_mount"
    assert gd_res["videos"][0]["id"] is None
    assert gd_res["videos"][0]["path"] == "/content/drive/MyDrive/vid.mp4"
