"""Tests for MCP pipeline tools, float coercion, security boundaries, and CLI hooks."""

import ast
import json
import sys
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from viralcutter_mcp.security import (
    SecurityError,
    ValidationError,
    redact_sensitive_text,
    resolve_input_video_path,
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
    cfg = jobs.build_subtitle_config(subtitle_preset="Hormozi (Classic)")
    assert cfg["highlight_color"] == "&H0000FF00&"
    assert cfg["base_color"] == "&H00FFFFFF&"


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
                {"id": 0, "event": "log", "data": {"message": "Started --api-key SECRET123"}}
            ]

        def to_status_response(self):
            m = MagicMock()
            m.model_dump.return_value = {
                "job_id": self.job_id,
                "status": self.status,
                "stage": "Starting",
                "percent": 0,
                "output_dir": self.output_dir,
                "error": None,
            }
            return m

    class _FakeRequest:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            started_requests.append(kwargs)

    fake_jm = MagicMock()
    fake_job = _FakeJob("job_001", None)
    fake_jm.start_job.return_value = fake_job
    fake_jm.get_job.return_value = fake_job
    fake_jm.get_active_job.return_value = fake_job
    fake_jm.is_running.return_value = True
    fake_jm.cancel_job_sync.return_value = True

    fake_jm_mod = types.ModuleType("webui.backend.core.job_manager")
    fake_jm_mod.job_manager = fake_jm
    fake_req_mod = types.ModuleType("webui.backend.schemas.jobs")
    fake_req_mod.JobRunRequest = _FakeRequest

    monkeypatch.setitem(sys.modules, "webui.backend.core.job_manager", fake_jm_mod)
    monkeypatch.setitem(sys.modules, "webui.backend.schemas.jobs", fake_req_mod)

    p_res = jobs.prepare_video(url="https://youtube.com/watch?v=abc")
    assert p_res["job_id"] == "job_001"
    assert started_requests[-1]["transcribe_only"] is True
    assert started_requests[-1]["ai_backend"] == "manual"

    with pytest.raises(FileNotFoundError):
        jobs.render_clips(project_name="job_proj")

    segments.save_viral_segments("job_proj", [{"title": "Clip 1", "start_time": 0, "end_time": 20}])
    r_res = jobs.render_clips(project_name="job_proj", subtitle_preset="Hormozi (Classic)")
    assert r_res["segment_count"] == 1
    assert started_requests[-1]["use_existing_segments"] is True
    assert started_requests[-1]["subtitle_config"]["highlight_color"] == "&H0000FF00&"

    jobs.reburn_subtitles(project_name="job_proj")
    assert started_requests[-1]["workflow"] == "3"
    assert started_requests[-1]["burn_only"] is True
    assert started_requests[-1]["use_existing_segments"] is True

    logs = jobs.get_job_logs(job_id="job_001")
    assert "SECRET123" not in logs["events"][0]["data"]["message"]
    assert "[REDACTED]" in logs["events"][0]["data"]["message"]

    cancel_res = jobs.cancel_job(job_id="job_001")
    assert cancel_res["cancelled"] is True


def test_main_improved_and_jobs_schema_hooks():
    main_src = (REPO_ROOT / "main_improved.py").read_text(encoding="utf-8")
    ast.parse(main_src)
    assert "--transcribe-only" in main_src
    assert "--use-existing-segments" in main_src
    assert "def _load_existing_viral_segments" in main_src
    assert "pre_refined" in main_src
    assert "segments_to_splice" in main_src

    jobs_src = (REPO_ROOT / "webui" / "backend" / "schemas" / "jobs.py").read_text(encoding="utf-8")
    ast.parse(jobs_src)
    assert "transcribe_only: bool" in jobs_src
    assert "use_existing_segments: bool" in jobs_src
    assert "--transcribe-only" in jobs_src
    assert "--use-existing-segments" in jobs_src
