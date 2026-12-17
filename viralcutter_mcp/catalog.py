"""Tool, Resource, ResourceTemplate, and Prompt catalog for ViralCutter MCP Server."""

import json
from typing import Any, Dict

from viralcutter_mcp.registry import (
    PromptDef,
    Registry,
    ResourceDef,
    ResourceTemplateDef,
    ToolDef,
)
from viralcutter_mcp.security import BASE_DIR, resolve_project_dir
from viralcutter_mcp.server import MCPServer
from viralcutter_mcp.services import jobs, projects, segments, subtitles, transcript


def _read_prompt_resource() -> str:
    p = BASE_DIR / "prompt.txt"
    if p.is_file():
        return p.read_text(encoding="utf-8")
    guide = transcript.get_analysis_guide(mode="podcast")
    return json.dumps(guide, ensure_ascii=False, indent=2)


def _read_project_segments_resource(project_name: str) -> str:
    proj_dir = resolve_project_dir(project_name, must_exist=True)
    for fname in ("viral_segments.json", "viral_segments.txt"):
        cand = proj_dir / fname
        if cand.is_file():
            return cand.read_text(encoding="utf-8")
    raise FileNotFoundError(f"No viral_segments.json or viral_segments.txt found in '{proj_dir.name}'")


def _read_project_transcript_resource(project_name: str) -> str:
    res = transcript.read_transcript(project_name=project_name, format="tagged")
    text = res.get("text", "")
    if res.get("has_more"):
        total_chunks = res.get("total_chunks", 1)
        total_chars = res.get("total_chars", len(text))
        text += (
            f"\n\n[TRUNCATED: showing chunk 0 of {total_chunks} ({total_chars} total chars). "
            f"Call read_transcript(project_name={project_name!r}, format='tagged', "
            f"chunk_index=1..{total_chunks - 1}) to read remaining chunks.]"
        )
    return text


def _prompt_podcast(
    project_name: str,
    num_segments: str = "3",
    min_duration: str = "15",
    max_duration: str = "90",
    themes: str = "",
) -> Dict[str, Any]:
    theme_line = f"Focus themes: {themes}." if themes else "Focus on maximum standalone viral potential."
    text = (
        f"Analyze ViralCutter project '{project_name}' using ZERO external LLM API keys.\n"
        f"Steps:\n"
        f"1. Call get_analysis_guide(mode='podcast', num_segments={num_segments}, min_duration={min_duration}, max_duration={max_duration}).\n"
        f"2. Call read_transcript(project_name='{project_name}', format='tagged', chunk_index=0) (and any subsequent chunks if has_more=True).\n"
        f"3. {theme_line} Select the top {num_segments} standalone narrative segments ({min_duration}s-{max_duration}s), with ALL CAPS 3-6 word hook_title, 5-dimension rubric, and optional trigger_phrase broll_items.\n"
        f"4. Call save_viral_segments(project_name='{project_name}', mode='podcast', segments=...).\n"
        f"5. Call render_clips(project_name='{project_name}', pipeline_mode='podcast')."
    )
    return {
        "description": "Zero-API-key podcast viral segment analysis workflow",
        "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
    }


def _prompt_smart_clipping(
    project_name: str,
    num_segments: str = "3",
    min_duration: str = "20",
    max_duration: str = "90",
) -> Dict[str, Any]:
    text = (
        f"Analyze ViralCutter project '{project_name}' for Smart-Clipping (Hook + Core + Payoff splicing).\n"
        f"Steps:\n"
        f"1. Call get_analysis_guide(mode='smart_clipping', num_segments={num_segments}, min_duration={min_duration}, max_duration={max_duration}).\n"
        f"2. Call read_transcript(project_name='{project_name}', format='tagged') and/or format='words' for exact boundaries.\n"
        f"3. Extract {num_segments} high-retention topics, each structured with hook (3-10s), core, and payoff (or segments_to_splice) totaling {min_duration}s-{max_duration}s.\n"
        f"4. Call save_viral_segments(project_name='{project_name}', mode='smart_clipping', segments=...).\n"
        f"5. Call render_clips(project_name='{project_name}', smart_clipping=True, smart_clipping_mode='splice')."
    )
    return {
        "description": "Smart-Clipping 3-part narrative (Hook + Core + Payoff) workflow",
        "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
    }


def _prompt_gaming(
    project_name: str,
    num_segments: str = "5",
    min_duration: str = "20",
    max_duration: str = "60",
) -> Dict[str, Any]:
    text = (
        f"Analyze gaming stream project '{project_name}' using offline multimodal signals + transcript context.\n"
        f"Steps:\n"
        f"1. Call analyze_gaming_signals(project_name='{project_name}', num_segments={num_segments}, min_duration={min_duration}, max_duration={max_duration}).\n"
        f"2. Optionally call read_transcript(project_name='{project_name}', format='tagged') to refine buildup/reaction boundaries and write high-CTR 3-6 word ALL CAPS hook_title headlines.\n"
        f"3. Call save_viral_segments(project_name='{project_name}', mode='gaming', segments=...).\n"
        f"4. Call render_clips(project_name='{project_name}', pipeline_mode='gaming', orientation='9:16_gaming_split', gaming_layout='split_30_70')."
    )
    return {
        "description": "Gaming highlight multimodal detection & split-screen rendering workflow",
        "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
    }


def build_registry() -> Registry:
    """Register all 22 tools, 4 static resources, 3 templates, and 3 prompts."""
    reg = Registry()

    # 1. get_system_info
    reg.register_tool(
        ToolDef(
            name="get_system_info",
            description="Get ViralCutter runtime diagnostics: paths, ffmpeg/GPU/CUDA/package availability, and active job.",
            input_schema={"type": "object", "additionalProperties": False, "properties": {}},
            handler=projects.get_system_info,
        )
    )

    # 2. list_projects
    reg.register_tool(
        ToolDef(
            name="list_projects",
            description="List all ViralCutter projects under VIRALS_DIR (newest first) with transcript/segment/clip counts.",
            input_schema={"type": "object", "additionalProperties": False, "properties": {}},
            handler=projects.list_projects,
        )
    )

    # 3. get_project
    reg.register_tool(
        ToolDef(
            name="get_project",
            description="Get detailed metadata, transcript files, viral segments, subtitle files, and burned clips for a project.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["project_name"],
                "properties": {
                    "project_name": {"type": "string", "minLength": 1},
                },
            },
            handler=projects.get_project,
        )
    )

    # 4. rename_project
    reg.register_tool(
        ToolDef(
            name="rename_project",
            description="Safely rename an existing project folder inside VIRALS_DIR.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["project_name", "new_name"],
                "properties": {
                    "project_name": {"type": "string", "minLength": 1},
                    "new_name": {"type": "string", "minLength": 1},
                },
            },
            handler=projects.rename_project,
        )
    )

    # 5. delete_project
    reg.register_tool(
        ToolDef(
            name="delete_project",
            description="Permanently delete a project folder (requires confirm=true).",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["project_name", "confirm"],
                "properties": {
                    "project_name": {"type": "string", "minLength": 1},
                    "confirm": {"type": "boolean"},
                },
            },
            handler=projects.delete_project,
        )
    )

    # 6. export_project
    reg.register_tool(
        ToolDef(
            name="export_project",
            description="Build a downloadable ZIP archive containing cuts, final clips, burned_sub, and configs.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["project_name"],
                "properties": {
                    "project_name": {"type": "string", "minLength": 1},
                },
            },
            handler=projects.export_project,
        )
    )

    # 7. list_clips
    reg.register_tool(
        ToolDef(
            name="list_clips",
            description="List finalized burned clips for a project with scores, hook titles, durations, and rubric breakdowns.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["project_name"],
                "properties": {
                    "project_name": {"type": "string", "minLength": 1},
                },
            },
            handler=projects.list_clips,
        )
    )

    # 8. list_gdrive_videos
    reg.register_tool(
        ToolDef(
            name="list_gdrive_videos",
            description="List video files available on Google Drive (Colab mount or configured OAuth).",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                    "force_refresh": {"type": "boolean"},
                },
            },
            handler=projects.list_gdrive_videos,
        )
    )

    # 9. prepare_video
    reg.register_tool(
        ToolDef(
            name="prepare_video",
            description="Step 1 of zero-API-key pipeline: download/import video and run WhisperX transcription only (--transcribe-only).",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "url": {"type": "string"},
                    "video_path": {"type": "string"},
                    "gdrive_url": {"type": "string"},
                    "gdrive_file_id": {"type": "string"},
                    "gdrive_file_name": {"type": "string"},
                    "project_name": {"type": "string"},
                    "model": {
                        "type": "string",
                        "default": "medium",
                        "description": "Whisper model (default: 'medium'; supported: tiny, base, small, medium, large-v1, large-v2, large-v3)",
                    },
                    "language": {"type": "string"},
                    "whisper_preset": {"type": "string", "enum": ["fast", "balanced", "accurate", "custom"]},
                    "whisper_prompt": {
                        "type": "string",
                        "description": "Optional vocabulary hint (speaker names, slang, domain terms) passed to Whisper initial_prompt.",
                    },
                    "video_quality": {"type": "string", "enum": ["best", "1080p", "720p", "480p"]},
                    "skip_youtube_subs": {"type": "boolean"},
                    "wait": {"type": "boolean"},
                    "timeout": {"type": "number", "minimum": 1},
                },
            },
            handler=jobs.prepare_video,
        )
    )

    # 10. read_transcript
    reg.register_tool(
        ToolDef(
            name="read_transcript",
            description=(
                "Read project transcript in tagged (XXs) chunks with 10% overlap, or bounded/filtered "
                "word-level JSON, segments, or SRT (supports start_time/end_time and offset/limit pagination)."
            ),
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["project_name"],
                "properties": {
                    "project_name": {"type": "string", "minLength": 1},
                    "format": {"type": "string", "enum": ["tagged", "words", "segments", "srt"]},
                    "chunk_index": {"type": "integer", "minimum": 0},
                    "chunk_size": {"type": "integer", "minimum": 50},
                    "tag_interval": {"type": "number", "minimum": 1},
                    "start_time": {"type": "number", "minimum": 0},
                    "end_time": {"type": "number", "minimum": 0},
                    "offset": {"type": "integer", "minimum": 0},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 2000},
                },
            },
            handler=transcript.read_transcript,
        )
    )

    # 11. get_analysis_guide
    reg.register_tool(
        ToolDef(
            name="get_analysis_guide",
            description="Get ViralCutter editorial rules, JSON schema, 5-dimension virality rubric, and B-roll template catalog for podcast, smart_clipping, or gaming.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "mode": {"type": "string", "enum": ["podcast", "smart_clipping", "gaming"]},
                    "min_duration": {"type": "integer", "minimum": 5},
                    "max_duration": {"type": "integer", "minimum": 10},
                    "num_segments": {"type": "integer", "minimum": 1},
                },
            },
            handler=transcript.get_analysis_guide,
        )
    )

    # 12. analyze_gaming_signals
    reg.register_tool(
        ToolDef(
            name="analyze_gaming_signals",
            description="Run offline multimodal gaming detectors (audio RMS spikes, shout keywords, facecam reactions) and generate candidate windows.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["project_name"],
                "properties": {
                    "project_name": {"type": "string", "minLength": 1},
                    "num_segments": {"type": "integer", "minimum": 1},
                    "min_duration": {"type": "number", "minimum": 5},
                    "max_duration": {"type": "number", "minimum": 10},
                    "facecam_crop": {"type": "string"},
                    "language": {"type": "string"},
                },
            },
            handler=transcript.analyze_gaming_signals,
        )
    )

    # 13. list_broll_templates
    reg.register_tool(
        ToolDef(
            name="list_broll_templates",
            description="List all HTML motion B-roll overlay templates and their sample data schemas.",
            input_schema={"type": "object", "additionalProperties": False, "properties": {}},
            handler=transcript.list_broll_templates,
        )
    )

    # 14. list_subtitle_presets
    reg.register_tool(
        ToolDef(
            name="list_subtitle_presets",
            description="List all built-in subtitle styling presets and bundled font IDs.",
            input_schema={"type": "object", "additionalProperties": False, "properties": {}},
            handler=transcript.list_subtitle_presets,
        )
    )

    # 15. save_viral_segments
    reg.register_tool(
        ToolDef(
            name="save_viral_segments",
            description="Validate, float-coerce, normalize rubric/hook/B-roll, and atomically write viral_segments.txt & viral_segments.json.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["project_name", "segments"],
                "properties": {
                    "project_name": {"type": "string", "minLength": 1},
                    "mode": {"type": "string", "enum": ["podcast", "smart_clipping", "gaming"]},
                    "min_duration": {"type": "number", "minimum": 1},
                    "max_duration": {"type": "number", "minimum": 5},
                    "segments": {
                        "type": "array",
                        "minItems": 1,
                        "items": {"type": "object"},
                    },
                },
            },
            handler=segments.save_viral_segments,
        )
    )

    # 16. render_clips
    reg.register_tool(
        ToolDef(
            name="render_clips",
            description="Cut, face-track/split-screen frame, apply watermark/B-roll, and burn subtitles using pre-saved viral_segments.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["project_name"],
                "properties": {
                    "project_name": {"type": "string", "minLength": 1},
                    "pipeline_mode": {"type": "string", "enum": ["podcast", "gaming"]},
                    "workflow": {"type": "string", "enum": ["1", "2", "3"]},
                    "orientation": {"type": "string", "enum": ["9:16", "16:9", "1:1", "9:16_gaming_split"]},
                    "smart_clipping": {"type": "boolean"},
                    "smart_clipping_mode": {"type": "string", "enum": ["splice", "continuous"]},
                    "smart_remove_dead_air": {"type": "boolean"},
                    "smart_silence_threshold": {"type": "number"},
                    "face_model": {"type": "string", "enum": ["insightface", "mediapipe"]},
                    "face_mode": {"type": "string", "enum": ["auto", "1", "2", "none"]},
                    "no_face_mode": {"type": "string", "enum": ["padding", "zoom"]},
                    "face_dead_zone": {"type": ["string", "number"]},
                    "focus_active_speaker": {"type": "boolean"},
                    "camera_transition": {"type": "string", "enum": ["smooth", "hard_cut"]},
                    "min_cut_hold_seconds": {"type": "number", "minimum": 0},
                    "active_speaker_mar": {"type": "number", "minimum": 0, "maximum": 1},
                    "active_speaker_score_diff": {"type": "number", "minimum": 0},
                    "gaming_layout": {"type": "string", "enum": ["split_30_70", "split_40_60", "floating_pip", "blurred_bg"]},
                    "gaming_facecam_crop": {"type": "string"},
                    "gaming_gameplay_crop": {"type": "string"},
                    "gaming_killfeed_crop": {"type": "string"},
                    "manual_crop": {"type": "string"},
                    "subtitle_preset": {"type": "string"},
                    "subtitle_config": {"type": "object"},
                    "enable_hook_header": {"type": "boolean"},
                    "hook_header_style": {"type": "string", "enum": ["yellow_box", "white_box", "neon"]},
                    "watermark_mode": {"type": "string", "enum": ["disabled", "image", "text"]},
                    "watermark_image": {"type": "string"},
                    "watermark_text": {"type": "string"},
                    "enable_html_broll": {"type": "boolean"},
                    "enable_broll_sfx": {"type": "boolean"},
                    "broll_sfx_volume": {"type": "number", "minimum": 0, "maximum": 1},
                    "translate_target": {"type": "string"},
                    "wait": {"type": "boolean"},
                    "timeout": {"type": "number", "minimum": 1},
                },
            },
            handler=jobs.render_clips,
        )
    )

    # 17. reburn_subtitles
    reg.register_tool(
        ToolDef(
            name="reburn_subtitles",
            description="Re-burn edited subtitles, preset styles, hook headers, or watermarks on an existing rendered project (Workflow 3).",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["project_name"],
                "properties": {
                    "project_name": {"type": "string", "minLength": 1},
                    "subtitle_preset": {"type": "string"},
                    "subtitle_config": {"type": "object"},
                    "enable_hook_header": {"type": "boolean"},
                    "hook_header_style": {"type": "string", "enum": ["yellow_box", "white_box", "neon"]},
                    "watermark_mode": {"type": "string", "enum": ["disabled", "image", "text"]},
                    "watermark_image": {"type": "string"},
                    "watermark_text": {"type": "string"},
                    "enable_html_broll": {"type": "boolean"},
                    "enable_broll_sfx": {"type": "boolean"},
                    "broll_sfx_volume": {"type": "number", "minimum": 0, "maximum": 1},
                    "translate_target": {"type": "string"},
                    "wait": {"type": "boolean"},
                    "timeout": {"type": "number", "minimum": 1},
                },
            },
            handler=jobs.reburn_subtitles,
        )
    )

    # 18. read_clip_subtitles
    reg.register_tool(
        ToolDef(
            name="read_clip_subtitles",
            description="List subtitle files in project subs/ or parse cues from a specific .json/.srt/.vtt/.ass file.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["project_name"],
                "properties": {
                    "project_name": {"type": "string", "minLength": 1},
                    "filename": {"type": "string"},
                },
            },
            handler=subtitles.read_clip_subtitles,
        )
    )

    # 19. update_clip_subtitles
    reg.register_tool(
        ToolDef(
            name="update_clip_subtitles",
            description="Safely update subtitle cues or segments in a clip subtitle file under proj_dir/subs/.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["project_name", "filename"],
                "properties": {
                    "project_name": {"type": "string", "minLength": 1},
                    "filename": {"type": "string", "minLength": 1},
                    "cues": {"type": "array", "items": {"type": "object"}},
                    "segments": {"type": "array", "items": {"type": "object"}},
                },
            },
            handler=subtitles.update_clip_subtitles,
        )
    )

    # 20. get_job_status
    reg.register_tool(
        ToolDef(
            name="get_job_status",
            description="Check status, stage, percent, elapsed time, and output_dir for a background pipeline job.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "job_id": {"type": "string"},
                },
            },
            handler=jobs.get_job_status,
        )
    )

    # 21. get_job_logs
    reg.register_tool(
        ToolDef(
            name="get_job_logs",
            description="Read cursor-paginated, secret-redacted job log events.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "job_id": {"type": "string"},
                    "cursor": {"type": "integer", "minimum": 0},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
                },
            },
            handler=jobs.get_job_logs,
        )
    )

    # 22. cancel_job
    reg.register_tool(
        ToolDef(
            name="cancel_job",
            description="Cancel an active background ViralCutter pipeline job.",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "job_id": {"type": "string"},
                },
            },
            handler=jobs.cancel_job,
        )
    )

    # 4 Static Resources
    reg.register_resource(
        ResourceDef(
            uri="viralcutter://prompt-template",
            name="ViralCutter Prompt Template",
            description="Default prompt.txt editorial rules and output format.",
            mime_type="text/plain",
            handler=_read_prompt_resource,
        )
    )
    reg.register_resource(
        ResourceDef(
            uri="viralcutter://broll-templates",
            name="B-Roll Templates Catalog",
            description="HTML motion B-roll overlay templates and sample data.",
            mime_type="application/json",
            handler=transcript.list_broll_templates,
        )
    )
    reg.register_resource(
        ResourceDef(
            uri="viralcutter://subtitle-presets",
            name="Subtitle Presets",
            description="Built-in subtitle style presets and font catalog.",
            mime_type="application/json",
            handler=transcript.list_subtitle_presets,
        )
    )
    reg.register_resource(
        ResourceDef(
            uri="viralcutter://system/status",
            name="System Status",
            description="ViralCutter system diagnostics and active job status.",
            mime_type="application/json",
            handler=projects.get_system_info,
        )
    )

    # 3 Resource Templates
    reg.register_resource_template(
        ResourceTemplateDef(
            uri_template="viralcutter://projects/{project_name}/transcript",
            name="Project Transcript",
            description=(
                "Tagged (XXs) transcript for a ViralCutter project "
                "(returns chunk 0 with a truncation notice if total length exceeds 20,000 chars; "
                "use read_transcript with chunk_index for remaining chunks)."
            ),
            mime_type="text/plain",
            handler=_read_project_transcript_resource,
        )
    )
    reg.register_resource_template(
        ResourceTemplateDef(
            uri_template="viralcutter://projects/{project_name}/segments",
            name="Project Viral Segments",
            description="Saved viral_segments JSON for a project.",
            mime_type="application/json",
            handler=_read_project_segments_resource,
        )
    )
    reg.register_resource_template(
        ResourceTemplateDef(
            uri_template="viralcutter://projects/{project_name}/clips",
            name="Project Clips",
            description="Rendered viral clips metadata for a project.",
            mime_type="application/json",
            handler=projects.list_clips,
        )
    )

    # 3 Prompts
    reg.register_prompt(
        PromptDef(
            name="analyze_podcast_viral_segments",
            description="Analyze a podcast/talk transcript to extract standalone viral shorts without external API keys.",
            arguments=[
                {"name": "project_name", "description": "Target project name", "required": True},
                {"name": "num_segments", "description": "Number of segments", "required": False},
                {"name": "min_duration", "description": "Min seconds", "required": False},
                {"name": "max_duration", "description": "Max seconds", "required": False},
                {"name": "themes", "description": "Optional comma-separated themes", "required": False},
            ],
            handler=_prompt_podcast,
        )
    )
    reg.register_prompt(
        PromptDef(
            name="analyze_smart_clipping_narrative",
            description="Extract Hook + Core + Payoff spliced narrative topics without external API keys.",
            arguments=[
                {"name": "project_name", "description": "Target project name", "required": True},
                {"name": "num_segments", "description": "Number of topics", "required": False},
                {"name": "min_duration", "description": "Min seconds", "required": False},
                {"name": "max_duration", "description": "Max seconds", "required": False},
            ],
            handler=_prompt_smart_clipping,
        )
    )
    reg.register_prompt(
        PromptDef(
            name="analyze_gaming_highlights",
            description="Combine offline multimodal gaming signals with transcript context for viral gaming clips.",
            arguments=[
                {"name": "project_name", "description": "Target project name", "required": True},
                {"name": "num_segments", "description": "Number of highlights", "required": False},
                {"name": "min_duration", "description": "Min seconds", "required": False},
                {"name": "max_duration", "description": "Max seconds", "required": False},
            ],
            handler=_prompt_gaming,
        )
    )

    return reg


def create_default_server() -> MCPServer:
    """Create the default ViralCutter MCPServer populated with the full catalog."""
    return MCPServer(registry=build_registry())
