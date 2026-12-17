import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, PrivateAttr, field_validator

from webui.backend.config import VIRALS_DIR
from webui.backend.core.security import is_drive_path


def is_custom_cmd_allowed() -> bool:
    return os.environ.get("VIRALCUTTER_ALLOW_CUSTOM_CMD", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _guard_project_folder_name(name: str) -> str:
    if not name or "\0" in name or ".." in name or "/" in name or "\\" in name:
        raise ValueError("Invalid project_name: path traversal or separators are not allowed")
    cleaned = name.strip()
    if not cleaned or cleaned.lower() in {"uploads", ".", ".."}:
        raise ValueError(f"Access denied: '{name}' is a protected project directory name")
    return cleaned


class JobRunRequest(BaseModel):
    # Input source options
    input_source: str = Field(default="youtube", description="Input type: youtube, upload, gdrive, existing")
    url: Optional[str] = Field(default=None, description="YouTube URL")
    gdrive_url: Optional[str] = Field(default=None, description="Google Drive URL")
    gdrive_file_id: Optional[str] = Field(default=None, description="Google Drive file ID")
    gdrive_file_name: Optional[str] = Field(default=None, description="Google Drive file name")
    project_name: Optional[str] = Field(default=None, description="Project name for existing project")
    project_path: Optional[str] = Field(default=None, description="Direct project directory path")
    video_path: Optional[str] = Field(default=None, description="Local or uploaded video path")
    video_quality: str = Field(default="best", description="Download video quality")
    skip_youtube_subs: bool = Field(default=False, description="Skip fetching YouTube subtitles")
    translate_target: Optional[str] = Field(default=None, description="Target subtitle translation language")

    # Segmentation & Duration
    segments: int = Field(default=3, description="Number of viral segments")
    viral: bool = Field(default=True, description="Enable viral scoring mode")
    themes: Optional[str] = Field(default=None, description="Comma-separated themes if not viral")
    burn_only: bool = Field(default=False, description="Skip processing and burn subtitles only")
    min_duration: int = Field(default=15, description="Min duration in seconds")
    max_duration: int = Field(default=90, description="Max duration in seconds")
    pre_roll: float = Field(default=1.25, description="Pre-roll seconds")
    post_roll: float = Field(default=0.75, description="Post-roll seconds")
    workflow: str = Field(default="1", description="1=Full, 2=Cut Only, 3=Subtitles Only")
    orientation: str = Field(default="9:16", description="Video orientation: 9:16, 16:9, 1:1, 9:16_gaming_split")
    pipeline_mode: str = Field(default="podcast", description="Pipeline mode: podcast or gaming")
    gaming_facecam_crop: Optional[str] = Field(default=None, description="Normalized crop x,y,w,h for facecam")
    gaming_gameplay_crop: Optional[str] = Field(default=None, description="Normalized crop x,y,w,h for gameplay")
    gaming_layout: Optional[str] = Field(default=None, description="Gaming layout preset: split_30_70, split_40_60, floating_pip, blurred_bg")
    gaming_killfeed_crop: Optional[str] = Field(default=None, description="Normalized crop x,y,w,h for killfeed overlay")
    manual_crop: Optional[str] = Field(default=None, description="Normalized crop x,y,w,h for manual 9:16 vertical crop")


    # Whisper & Audio
    model: str = Field(default="large-v3-turbo", description="Whisper model")
    language: str = Field(default="auto", description="Whisper language code")
    prompt_file: Optional[str] = Field(default=None, description="Path to AI prompt file")
    prompt_template: Optional[str] = Field(default=None, description="Raw text of prompt template override")
    whisper_preset: str = Field(default="custom", description="Preset: fast, balanced, accurate, custom")
    whisper_batch_size: Optional[int] = Field(default=None, ge=1, le=64, description="Whisper batch size override")
    whisper_chunk_size: Optional[int] = Field(default=None, ge=5, le=60, description="Whisper chunk size override")
    whisper_prompt: Optional[str] = Field(default=None, description="Optional Whisper initial_prompt vocabulary hint")

    # AI backend
    ai_backend: str = Field(default="gemini", description="AI backend: gemini, g4f, local, custom, manual")
    ai_base_url: Optional[str] = Field(default=None, description="Custom AI base URL")
    api_key: Optional[str] = Field(default=None, description="AI API key")
    chunk_size: Optional[int] = Field(default=None, ge=1000, le=200000, description="Chunk size for LLM input")
    ai_model_name: Optional[str] = Field(default=None, description="Model name override")

    # Smart clipping
    smart_clipping: bool = Field(default=False, description="Enable smart clipping")
    smart_clipping_mode: str = Field(default="splice", description="splice or continuous")
    smart_snap_margin: float = Field(default=0.05, description="Snap margin in seconds")
    smart_remove_dead_air: bool = Field(default=False, description="Jump-cut silence")
    smart_silence_threshold: float = Field(default=0.6, description="Silence threshold in seconds")

    # Face detection & framing
    face_model: str = Field(default="insightface", description="insightface or mediapipe")
    face_mode: str = Field(default="auto", description="auto, 1, 2, none")
    no_face_mode: str = Field(default="padding", description="padding or zoom")
    face_detect_interval: str = Field(default="0.17,1.0", description="Detection interval")
    face_filter_threshold: float = Field(default=0.35, description="Filter threshold")
    face_two_threshold: float = Field(default=0.60, description="Two face threshold")
    face_confidence_threshold: float = Field(default=0.30, description="Confidence threshold")
    face_dead_zone: str = Field(default="40", description="Camera dead zone")
    camera_transition: str = Field(default="smooth", description="Camera transition mode: smooth or hard_cut")
    min_cut_hold_seconds: float = Field(default=3.0, ge=0.0, description="Minimum hold seconds between speaker cuts in hard_cut mode")
    focus_active_speaker: bool = Field(default=False, description="Focus active speaker")
    active_speaker_mar: float = Field(default=0.03, description="Mouth aspect ratio threshold")
    active_speaker_score_diff: float = Field(default=1.5, description="Score difference")
    include_motion: bool = Field(default=False, description="Include body motion")
    active_speaker_motion_threshold: float = Field(default=3.0, description="Motion threshold")
    active_speaker_motion_sensitivity: float = Field(default=0.05, description="Motion sensitivity")
    active_speaker_decay: float = Field(default=2.0, description="Activity decay rate")

    # Subtitles
    use_custom_subs: bool = Field(default=False, description="Use custom subtitle styling")
    subtitle_config: Optional[Dict[str, Any]] = Field(default=None, description="Subtitle config dictionary")
    enable_hook_header: bool = Field(default=True, description="Enable AI hook title overlay banner")
    hook_header_style: str = Field(default="yellow_box", description="Style preset for hook header: yellow_box, white_box, neon")

    # Watermark
    watermark_mode: str = Field(default="disabled", description="disabled, image, text")
    watermark_image: Optional[str] = Field(default=None, description="Watermark image path")
    watermark_text: Optional[str] = Field(default="", description="Watermark text")
    watermark_text_color: Optional[str] = Field(default="#FFFFFF", description="Text color")
    watermark_background_color: Optional[str] = Field(default="#000000", description="Background color")
    watermark_background_opacity: Optional[float] = Field(default=0.35, description="Background opacity")
    watermark_font_size: Optional[int] = Field(default=48, description="Font size")
    watermark_position: Optional[str] = Field(default="top_right", description="Position")
    watermark_scale: Optional[float] = Field(default=12.0, description="Scale percentage")
    watermark_opacity: Optional[float] = Field(default=0.85, description="Opacity 0.0 to 1.0")
    watermark_h_margin: Optional[int] = Field(default=40, description="H margin")
    watermark_v_margin: Optional[int] = Field(default=40, description="V margin")
    watermark_custom_x: Optional[int] = Field(default=40, description="Custom X")
    watermark_custom_y: Optional[int] = Field(default=40, description="Custom Y")
    watermark_start: Optional[float] = Field(default=0.0, description="Start time")
    watermark_end: Optional[float] = Field(default=0.0, description="End time")
    watermark_fade_in: Optional[float] = Field(default=0.5, description="Fade in duration")
    watermark_fade_out: Optional[float] = Field(default=0.5, description="Fade out duration")

    # HTML Motion B-roll options
    enable_html_broll: bool = Field(default=False, description="Enable contextual HTML motion graphic B-roll overlays")
    enable_broll_sfx: bool = Field(default=True, description="Enable tactile paper and marker sound effects for HTML B-roll")
    broll_sfx_volume: float = Field(default=0.35, description="Volume multiplier for B-roll sound effects (0.0 to 1.0)")

    # General / test overrides
    transcribe_only: bool = Field(default=False, description="Stop cleanly after WhisperX transcription")
    use_existing_segments: bool = Field(default=False, description="Reuse existing viral_segments.txt/json in all pipeline modes")
    skip_prompts: bool = Field(default=True, description="Always run non-interactively")
    custom_cmd: Optional[List[str]] = Field(default=None, description="Custom command override for testing")
    _temp_files: List[str] = PrivateAttr(default_factory=list)

    @field_validator("custom_cmd")
    @classmethod
    def _reject_custom_cmd_unless_enabled(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is not None and not is_custom_cmd_allowed():
            raise ValueError(
                "custom_cmd is disabled unless VIRALCUTTER_ALLOW_CUSTOM_CMD=1 is explicitly set"
            )
        return v

    def _ensure_input_video(self, project_dir: Path, source_path: str) -> None:
        src = Path(source_path)
        if not src.is_file():
            return
        target = project_dir / "input.mp4"
        try:
            if target.resolve() == src.resolve():
                return
        except OSError:
            pass
        project_dir.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            if is_drive_path(src):
                try:
                    os.symlink(str(src), str(target))
                except OSError:
                    shutil.copy2(str(src), str(target))
            else:
                try:
                    os.link(str(src), str(target))
                except OSError:
                    try:
                        os.symlink(str(src), str(target))
                    except OSError:
                        shutil.copy2(str(src), str(target))

    def cleanup_temp_files(self) -> None:
        """Remove any temporary files created for CLI args."""
        for path in self._temp_files:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass
        self._temp_files.clear()

    def to_cli_args(self, python_exec: str, script_path: str) -> List[str]:
        """Convert request to command-line argument list."""
        if self.custom_cmd:
            if not is_custom_cmd_allowed():
                raise PermissionError(
                    "custom_cmd is disabled unless VIRALCUTTER_ALLOW_CUSTOM_CMD=1 is explicitly set"
                )
            return self.custom_cmd

        self.cleanup_temp_files()

        cmd = [python_exec, "-u", script_path]

        # Input source
        if self.project_path:
            raw_proj = Path(self.project_path)
            if is_drive_path(raw_proj):
                proj_name = _guard_project_folder_name(self.project_name or raw_proj.name)
                proj_dir = VIRALS_DIR / proj_name
                proj_dir.mkdir(parents=True, exist_ok=True)
                if self.video_path:
                    self._ensure_input_video(proj_dir, self.video_path)
                elif (raw_proj / "input.mp4").is_file():
                    self._ensure_input_video(proj_dir, str(raw_proj / "input.mp4"))
            else:
                proj_dir = raw_proj
                if self.video_path:
                    self._ensure_input_video(proj_dir, self.video_path)
            cmd.extend(["--project-path", str(proj_dir)])
            cmd.append("--skip-youtube-subs")
        elif self.project_name:
            safe_proj_name = _guard_project_folder_name(self.project_name)
            proj_dir = VIRALS_DIR / safe_proj_name
            if self.video_path:
                self._ensure_input_video(proj_dir, self.video_path)
            cmd.extend(["--project-path", str(proj_dir)])
            cmd.append("--skip-youtube-subs")
        elif self.video_path:
            vid_path = Path(self.video_path)
            if is_drive_path(vid_path):
                if vid_path.is_dir():
                    proj_name = _guard_project_folder_name(self.project_name or vid_path.name)
                    proj_dir = VIRALS_DIR / proj_name
                    if (vid_path / "input.mp4").is_file():
                        self._ensure_input_video(proj_dir, str(vid_path / "input.mp4"))
                elif vid_path.name == "input.mp4":
                    proj_name = _guard_project_folder_name(self.project_name or vid_path.parent.name)
                    proj_dir = VIRALS_DIR / proj_name
                    self._ensure_input_video(proj_dir, str(vid_path))
                else:
                    proj_name = _guard_project_folder_name(self.project_name or vid_path.stem)
                    proj_dir = VIRALS_DIR / proj_name
                    self._ensure_input_video(proj_dir, str(vid_path))
            elif vid_path.is_dir():
                proj_dir = vid_path
            elif vid_path.name == "input.mp4":
                proj_dir = vid_path.parent
            else:
                proj_name = _guard_project_folder_name(vid_path.stem)
                proj_dir = VIRALS_DIR / proj_name
                self._ensure_input_video(proj_dir, str(vid_path))
            cmd.extend(["--project-path", str(proj_dir)])
            cmd.append("--skip-youtube-subs")
        elif self.gdrive_file_id:
            cmd.extend(["--gdrive-file-id", str(self.gdrive_file_id)])
            if self.gdrive_file_name:
                cmd.extend(["--gdrive-file-name", str(self.gdrive_file_name)])
            cmd.append("--skip-youtube-subs")
        elif self.gdrive_url:
            cmd.extend(["--gdrive-url", str(self.gdrive_url)])
            cmd.append("--skip-youtube-subs")
        elif self.url:
            cmd.extend(["--url", str(self.url)])
            if self.video_quality:
                cmd.extend(["--video-quality", str(self.video_quality)])
            if self.skip_youtube_subs:
                cmd.append("--skip-youtube-subs")

        if self.translate_target and self.translate_target != "None":
            cmd.extend(["--translate-target", str(self.translate_target)])

        # Segments & Duration
        cmd.extend(["--segments", str(int(self.segments))])
        if self.viral:
            cmd.append("--viral")
        if self.themes:
            cmd.extend(["--themes", str(self.themes)])
        if self.burn_only:
            cmd.append("--burn-only")
        cmd.extend(["--min-duration", str(int(self.min_duration))])
        cmd.extend(["--max-duration", str(int(self.max_duration))])
        cmd.extend(["--pre-roll", str(float(self.pre_roll))])
        cmd.extend(["--post-roll", str(float(self.post_roll))])

        # Workflow
        cmd.extend(["--workflow", str(self.workflow)])
        if self.pipeline_mode:
            cmd.extend(["--pipeline-mode", str(self.pipeline_mode)])
        # Auto-route orientation and face mode for gaming mode:
        # If source video is already vertical (W < H), preserve framing with face_mode none.
        # Otherwise for horizontal video, route default 9:16 to 9:16_gaming_split.
        from scripts.gaming_split import is_vertical_video
        source_is_vertical = bool(self.video_path and is_vertical_video(self.video_path))

        orient = self.orientation
        face_mode = self.face_mode
        if self.pipeline_mode == "gaming":
            if source_is_vertical:
                orient = "16:9"  # preserve original framing
                face_mode = "none"
            elif orient == "9:16":
                orient = "9:16_gaming_split"
        if orient:
            cmd.extend(["--orientation", str(orient)])
        if self.gaming_facecam_crop:
            cmd.extend(["--gaming-facecam", str(self.gaming_facecam_crop)])
        if self.gaming_gameplay_crop:
            cmd.extend(["--gaming-gameplay", str(self.gaming_gameplay_crop)])
        if self.gaming_layout:
            cmd.extend(["--gaming-layout", str(self.gaming_layout)])
        if self.gaming_killfeed_crop:
            cmd.extend(["--gaming-killfeed", str(self.gaming_killfeed_crop)])
        if self.manual_crop:
            cmd.extend(["--manual-crop", str(self.manual_crop)])

        # Whisper
        cmd.extend(["--model", str(self.model)])
        cmd.extend(["--language", str(self.language)])
        cmd.extend(["--whisper-preset", str(self.whisper_preset)])
        if self.whisper_batch_size is not None:
            cmd.extend(["--whisper-batch-size", str(int(self.whisper_batch_size))])
        if self.whisper_chunk_size is not None:
            cmd.extend(["--whisper-chunk-size", str(int(self.whisper_chunk_size))])
        if self.whisper_prompt and str(self.whisper_prompt).strip():
            cmd.extend(["--whisper-prompt", str(self.whisper_prompt).strip()])

        # AI
        if self.prompt_file:
            cmd.extend(["--prompt-file", str(self.prompt_file)])
        elif self.prompt_template:
            tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False, encoding="utf-8")
            tmp.write(self.prompt_template)
            tmp.close()
            self._temp_files.append(tmp.name)
            cmd.extend(["--prompt-file", tmp.name])

        cmd.extend(["--ai-backend", str(self.ai_backend)])
        if self.api_key:
            cmd.extend(["--api-key", str(self.api_key)])
        if self.ai_base_url and str(self.ai_base_url).strip():
            cmd.extend(["--ai-base-url", str(self.ai_base_url).strip()])
        if self.ai_model_name:
            cmd.extend(["--ai-model-name", str(self.ai_model_name)])
        if self.chunk_size is not None:
            cmd.extend(["--chunk-size", str(int(self.chunk_size))])

        # Smart clipping
        if self.smart_clipping:
            cmd.append("--smart-clipping")
            cmd.extend(["--smart-clipping-mode", str(self.smart_clipping_mode)])
            cmd.extend(["--smart-snap-margin", str(float(self.smart_snap_margin))])
            if self.smart_remove_dead_air:
                cmd.append("--smart-remove-dead-air")
                cmd.extend(["--smart-silence-threshold", str(float(self.smart_silence_threshold))])

        # Face tracking
        cmd.extend(["--face-model", str(self.face_model)])
        cmd.extend(["--face-mode", str(face_mode)])
        cmd.extend(["--no-face-mode", str(self.no_face_mode)])
        if self.face_detect_interval:
            cmd.extend(["--face-detect-interval", str(self.face_detect_interval)])
        if self.face_filter_threshold is not None:
            cmd.extend(["--face-filter-threshold", str(float(self.face_filter_threshold))])
        if self.face_two_threshold is not None:
            cmd.extend(["--face-two-threshold", str(float(self.face_two_threshold))])
        if self.face_confidence_threshold is not None:
            cmd.extend(["--face-confidence-threshold", str(float(self.face_confidence_threshold))])
        if self.face_dead_zone is not None:
            cmd.extend(["--face-dead-zone", str(self.face_dead_zone)])
        if self.camera_transition:
            cmd.extend(["--camera-transition", str(self.camera_transition)])
        if self.min_cut_hold_seconds is not None:
            cmd.extend(["--min-cut-hold", str(float(self.min_cut_hold_seconds))])

        if self.focus_active_speaker:
            cmd.append("--focus-active-speaker")
            cmd.extend(["--active-speaker-mar", str(float(self.active_speaker_mar))])
            cmd.extend(["--active-speaker-score-diff", str(float(self.active_speaker_score_diff))])
            if self.include_motion:
                cmd.append("--include-motion")
            cmd.extend(["--active-speaker-motion-threshold", str(float(self.active_speaker_motion_threshold))])
            cmd.extend(["--active-speaker-motion-sensitivity", str(float(self.active_speaker_motion_sensitivity))])
            cmd.extend(["--active-speaker-decay", str(float(self.active_speaker_decay))])

        # Subtitle config
        if self.subtitle_config:
            tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8")
            json.dump(self.subtitle_config, tmp)
            tmp.close()
            self._temp_files.append(tmp.name)
            cmd.extend(["--subtitle-config", tmp.name])

        # Hook Header
        if self.enable_hook_header:
            cmd.append("--enable-hook-header")
            if self.hook_header_style:
                cmd.extend(["--hook-header-style", str(self.hook_header_style)])
        else:
            cmd.append("--no-enable-hook-header")

        # Watermark
        cmd.extend(["--watermark-mode", str(self.watermark_mode)])
        if self.watermark_mode == "image" and self.watermark_image:
            cmd.extend(["--watermark-image", str(self.watermark_image)])
        elif self.watermark_mode == "text" and self.watermark_text:
            cmd.extend([
                "--watermark-text", str(self.watermark_text),
                "--watermark-text-color", str(self.watermark_text_color or "#FFFFFF"),
                "--watermark-background-color", str(self.watermark_background_color or "#000000"),
                "--watermark-background-opacity", str(float(self.watermark_background_opacity or 0.35)),
                "--watermark-font-size", str(int(self.watermark_font_size or 48)),
            ])

        if self.watermark_mode != "disabled":
            cmd.extend([
                "--watermark-position", str(self.watermark_position or "top_right"),
                "--watermark-scale", str(float(self.watermark_scale or 12.0)),
                "--watermark-opacity", str(float(self.watermark_opacity or 0.85)),
                "--watermark-h-margin", str(int(self.watermark_h_margin or 40)),
                "--watermark-v-margin", str(int(self.watermark_v_margin or 40)),
                "--watermark-custom-x", str(int(self.watermark_custom_x or 40)),
                "--watermark-custom-y", str(int(self.watermark_custom_y or 40)),
                "--watermark-start", str(float(self.watermark_start or 0.0)),
                "--watermark-end", str(float(self.watermark_end or 0.0)),
                "--watermark-fade-in", str(float(self.watermark_fade_in or 0.5)),
                "--watermark-fade-out", str(float(self.watermark_fade_out or 0.5)),
            ])

        if self.enable_html_broll:
            cmd.append("--enable-html-broll")
            if self.enable_broll_sfx:
                cmd.append("--enable-broll-sfx")
            else:
                cmd.append("--no-broll-sfx")
            cmd.extend(["--broll-sfx-volume", str(float(self.broll_sfx_volume or 0.35))])

        if self.transcribe_only:
            cmd.append("--transcribe-only")

        if self.use_existing_segments:
            cmd.append("--use-existing-segments")

        if self.skip_prompts:
            cmd.append("--skip-prompts")

        return cmd


class JobResponse(BaseModel):
    status: str
    job_id: str
    message: Optional[str] = None


class JobStatusResponse(BaseModel):
    job_id: str
    status: str
    stage: Optional[str] = None
    percent: int = 0
    elapsed: Optional[str] = None
    output_dir: Optional[str] = None
    error: Optional[str] = None
    started_at: Optional[str] = None


class ActiveJobResponse(BaseModel):
    active: bool
    job: Optional[JobStatusResponse] = None
