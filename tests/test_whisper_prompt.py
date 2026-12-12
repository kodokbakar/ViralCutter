"""Unit tests for whisper_prompt (initial_prompt) support and MCP Skill workflow updates."""

import importlib
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _install_pydantic_and_fastapi_stubs(stack):
    """Stub pydantic/fastapi/scripts.gaming_split only when missing (e.g. bare Python 3.14)."""
    try:
        import pydantic  # noqa: F401
    except ImportError:
        pydantic_stub = types.ModuleType("pydantic")

        class _FieldDefault:
            def __init__(self, default=None, default_factory=None):
                self.default = default
                self.default_factory = default_factory

            def make(self):
                return self.default_factory() if self.default_factory else self.default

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

        pydantic_stub.BaseModel = _BaseModel
        pydantic_stub.Field = lambda default=None, **kw: _FieldDefault(default=default)
        pydantic_stub.PrivateAttr = lambda default_factory=list, **kw: _FieldDefault(default_factory=default_factory)
        stack.append(patch.dict(sys.modules, {"pydantic": pydantic_stub}))

    try:
        import fastapi  # noqa: F401
    except ImportError:
        fastapi_stub = types.ModuleType("fastapi")
        fastapi_stub.HTTPException = Exception
        fastapi_stub.status = types.SimpleNamespace(
            HTTP_400_BAD_REQUEST=400,
            HTTP_403_FORBIDDEN=403,
            HTTP_404_NOT_FOUND=404,
        )
        stack.append(patch.dict(sys.modules, {"fastapi": fastapi_stub}))

    gs_stub = types.ModuleType("scripts.gaming_split")
    gs_stub.is_vertical_video = lambda *_a, **_kw: False
    stack.append(patch.dict(sys.modules, {"scripts.gaming_split": gs_stub}))


class TestTranscribeVideoInitialPrompt(unittest.TestCase):
    def _run_transcribe(self, initial_prompt):
        from scripts import transcribe_video

        with tempfile.TemporaryDirectory() as tmpdir:
            proj_dir = Path(tmpdir) / "proj"
            proj_dir.mkdir(parents=True, exist_ok=True)
            video_file = proj_dir / "input.mp4"
            video_file.write_bytes(b"dummy-mp4-data")

            fake_model = MagicMock()
            fake_model.transcribe.return_value = {
                "segments": [{"start": 0.0, "end": 1.0, "text": "Halo dr. Tirta"}],
                "language": "id",
            }
            fake_whisperx = MagicMock()
            fake_whisperx.load_audio.return_value = [0.0] * 1600
            fake_whisperx.load_model.return_value = fake_model
            fake_whisperx.load_align_model.return_value = (MagicMock(), {})
            fake_whisperx.align.return_value = {
                "segments": [
                    {
                        "start": 0.0,
                        "end": 1.0,
                        "text": "Halo dr. Tirta",
                        "words": [{"word": "Halo", "start": 0.0, "end": 0.5}],
                    }
                ],
                "word_segments": [],
            }

            fake_utils = MagicMock()

            def _fake_writer(fmt):
                def _write(_result, _input_file, _opts):
                    (proj_dir / f"input.{fmt}").write_text(f"dummy {fmt}", encoding="utf-8")

                return _write

            fake_utils.get_writer.side_effect = lambda fmt, _out_dir: _fake_writer(fmt)
            fake_whisperx.utils = fake_utils

            with patch.dict(
                sys.modules,
                {"whisperx": fake_whisperx, "whisperx.utils": fake_utils},
            ), patch.object(transcribe_video, "get_audio_duration", return_value=1.0), patch.object(
                transcribe_video, "apply_safe_globals_hack"
            ):
                srt_path, tsv_path = transcribe_video.transcribe(
                    str(video_file),
                    model_name="medium",
                    project_folder=str(proj_dir),
                    language="id",
                    initial_prompt=initial_prompt,
                )
                self.assertTrue(Path(srt_path).exists())
                self.assertTrue(Path(tsv_path).exists())

            return fake_whisperx.load_model.call_args

    def test_transcribe_passes_stripped_initial_prompt(self):
        call_args = self._run_transcribe("  dr. Tirta, Fartlek, TDEE  ")
        self.assertIsNotNone(call_args)
        self.assertEqual(
            call_args.kwargs.get("asr_options"),
            {"initial_prompt": "dr. Tirta, Fartlek, TDEE"},
        )

    def test_transcribe_omits_asr_options_when_none_or_whitespace(self):
        for empty_prompt in (None, "   ", ""):
            with self.subTest(initial_prompt=empty_prompt):
                call_args = self._run_transcribe(empty_prompt)
                self.assertIsNotNone(call_args)
                self.assertNotIn("asr_options", call_args.kwargs)


class TestJobRunRequestWhisperPrompt(unittest.TestCase):
    def test_to_cli_args_with_and_without_whisper_prompt(self):
        from contextlib import ExitStack

        with ExitStack() as stack:
            patchers = []
            _install_pydantic_and_fastapi_stubs(patchers)
            for p in patchers:
                stack.enter_context(p)

            had_jobs_mod = "webui.backend.schemas.jobs" in sys.modules
            pre_keys = set(sys.modules.keys())
            try:
                if had_jobs_mod:
                    sys.modules.pop("webui.backend.schemas.jobs", None)
                jobs_schema_mod = importlib.import_module("webui.backend.schemas.jobs")
                JobRunRequest = jobs_schema_mod.JobRunRequest

                req_with = JobRunRequest(
                    input_source="existing",
                    project_path="/tmp/demo",
                    whisper_prompt="  dr. Tirta, Fartlek  ",
                )
                cli_with = req_with.to_cli_args(python_exec="python3", script_path="main_improved.py")
                self.assertIn("--whisper-prompt", cli_with)
                idx = cli_with.index("--whisper-prompt")
                self.assertEqual(cli_with[idx + 1], "dr. Tirta, Fartlek")

                for blank in (None, "   ", ""):
                    req_blank = JobRunRequest(
                        input_source="existing",
                        project_path="/tmp/demo",
                        whisper_prompt=blank,
                    )
                    cli_blank = req_blank.to_cli_args(python_exec="python3", script_path="main_improved.py")
                    self.assertNotIn("--whisper-prompt", cli_blank)
            finally:
                for k in list(sys.modules.keys()):
                    if k not in pre_keys and (k == "webui" or k.startswith("webui.")):
                        sys.modules.pop(k, None)


class TestMainImprovedWhisperPromptCLI(unittest.TestCase):
    def _load_main_improved_stubbed(self):
        script_stubs = {}
        patch_dict = {}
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
            patch_dict[mod_name] = m

        i18n_pkg = types.ModuleType("i18n")
        i18n_mod = types.ModuleType("i18n.i18n")
        i18n_mod.I18nAuto = lambda: (lambda s: s)
        patch_dict["i18n"] = i18n_pkg
        patch_dict["i18n.i18n"] = i18n_mod

        return patch_dict, script_stubs

    def test_cli_parser_accepts_whisper_prompt(self):
        patch_dict, _ = self._load_main_improved_stubbed()
        with patch.dict(sys.modules, patch_dict):
            sys.modules.pop("main_improved", None)
            main_mod = importlib.import_module("main_improved")
            args = main_mod.parse_arguments(["--whisper-prompt", "dr. Tirta, Fartlek, TDEE"])
            self.assertEqual(args.whisper_prompt, "dr. Tirta, Fartlek, TDEE")

            args_default = main_mod.parse_arguments([])
            self.assertIsNone(args_default.whisper_prompt)

    def test_main_forwards_whisper_prompt_to_transcribe(self):
        from contextlib import ExitStack

        patch_dict, script_stubs = self._load_main_improved_stubbed()
        with tempfile.TemporaryDirectory() as tmpdir:
            proj = Path(tmpdir) / "proj"
            proj.mkdir(parents=True, exist_ok=True)
            (proj / "input.mp4").write_bytes(b"fake")
            script_stubs["scripts.transcribe_video"].transcribe.return_value = (
                str(proj / "input.srt"),
                str(proj / "input.tsv"),
            )

            with ExitStack() as stack:
                stack.enter_context(patch.dict(sys.modules, patch_dict))
                scripts_pkg = sys.modules.get("scripts")
                if scripts_pkg is not None:
                    for mod_name, stub in script_stubs.items():
                        attr_name = mod_name.split(".", 1)[1]
                        had_attr = hasattr(scripts_pkg, attr_name)
                        prev_val = getattr(scripts_pkg, attr_name, None)
                        setattr(scripts_pkg, attr_name, stub)
                        if had_attr:
                            stack.callback(setattr, scripts_pkg, attr_name, prev_val)
                        else:
                            stack.callback(lambda pkg=scripts_pkg, a=attr_name: delattr(pkg, a) if hasattr(pkg, a) else None)

                sys.modules.pop("main_improved", None)
                main_mod = importlib.import_module("main_improved")
                with patch.object(main_mod, "extract_cached_audio", return_value=None), patch.object(
                    sys,
                    "argv",
                    [
                        "main_improved.py",
                        "--project-path",
                        str(proj),
                        "--transcribe-only",
                        "--language",
                        "id",
                        "--whisper-prompt",
                        "dr. Tirta, Fartlek",
                    ],
                ):
                    with self.assertRaises(SystemExit) as exc:
                        main_mod.main()
                    self.assertEqual(exc.exception.code, 0)

                call_kwargs = script_stubs["scripts.transcribe_video"].transcribe.call_args.kwargs
                self.assertEqual(call_kwargs.get("initial_prompt"), "dr. Tirta, Fartlek")


class TestMCPPrepareVideoWhisperPrompt(unittest.TestCase):
    def test_catalog_schema_and_service_forwarding(self):
        from viralcutter_mcp.catalog import build_registry
        from viralcutter_mcp.services import jobs

        reg = build_registry()
        props = reg.tools["prepare_video"].input_schema["properties"]
        self.assertIn("whisper_prompt", props)
        self.assertEqual(props["whisper_prompt"]["type"], "string")

        started_requests = []

        class _FakeJob:
            def to_status_response(self):
                m = MagicMock()
                m.model_dump.return_value = {"job_id": "job_wp", "status": "running"}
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

        with patch.dict(
            sys.modules,
            {
                "webui.backend.core.job_manager": fake_jm_mod,
                "webui.backend.schemas.jobs": fake_req_mod,
            },
        ):
            res = jobs.prepare_video(
                url="https://youtube.com/watch?v=prompt_test",
                language="id",
                whisper_prompt="dr. Tirta, Marapthon",
            )
        self.assertEqual(res["job_id"], "job_wp")
        self.assertEqual(started_requests[-1]["whisper_prompt"], "dr. Tirta, Marapthon")
        self.assertEqual(started_requests[-1]["language"], "id")


class TestSkillMdWorkflowDocumentation(unittest.TestCase):
    def test_skill_md_documents_prompt_hard_cut_and_proofread_workflow(self):
        skill_path = REPO_ROOT / ".agents" / "plugins" / "viralcutter-mcp" / "skills" / "viralcutter" / "SKILL.md"
        text = skill_path.read_text(encoding="utf-8")
        for token in (
            "whisper_prompt",
            "camera_transition",
            "read_clip_subtitles",
            "update_clip_subtitles",
            "reburn_subtitles",
        ):
            with self.subTest(token=token):
                self.assertIn(token, text)


if __name__ == "__main__":
    unittest.main()
