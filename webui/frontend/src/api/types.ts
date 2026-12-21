/**
 * TypeScript API contracts for ViralCutter FastAPI backend.
 * Synchronized with webui/backend/schemas/.
 */

// Job schemas
export type JobInputSource = 'youtube' | 'upload' | 'gdrive' | 'existing';
export type JobStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
export type VideoOrientation = '9:16' | '16:9' | '1:1' | '9:16_gaming_split';
export type GamingLayout = 'split_30_70' | 'split_40_60' | 'floating_pip' | 'blurred_bg';

export interface JobRunRequest {
  input_source?: JobInputSource;
  url?: string;
  gdrive_url?: string;
  gdrive_file_id?: string;
  gdrive_file_name?: string;
  project_name?: string;
  project_path?: string;
  video_path?: string;
  video_quality?: string;
  skip_youtube_subs?: boolean;
  translate_target?: string;
  pipeline_mode?: 'podcast' | 'gaming';

  // Segmentation & Duration
  segments?: number;
  viral?: boolean;
  themes?: string;
  burn_only?: boolean;
  min_duration?: number;
  max_duration?: number;
  pre_roll?: number;
  post_roll?: number;
  workflow?: string;
  orientation?: VideoOrientation;
  gaming_facecam_crop?: string;
  gaming_gameplay_crop?: string;
  gaming_layout?: GamingLayout | string;
  gaming_killfeed_crop?: string;
  gaming_killfeed_ocr?: boolean;
  manual_crop?: string;

  // Whisper & Audio
  model?: string;
  language?: string;
  prompt_file?: string;
  prompt_template?: string;
  whisper_preset?: string;
  whisper_batch_size?: number;
  whisper_chunk_size?: number;

  // AI backend
  ai_backend?: 'gemini' | 'g4f' | 'local' | 'custom' | 'manual' | string;
  ai_base_url?: string;
  api_key?: string;
  chunk_size?: number;
  ai_model_name?: string;

  // Smart clipping
  smart_clipping?: boolean;
  smart_clipping_mode?: 'splice' | 'continuous';
  smart_snap_margin?: number;
  smart_remove_dead_air?: boolean;
  smart_silence_threshold?: number;

  // Face detection & framing
  face_model?: 'insightface' | 'mediapipe' | string;
  face_mode?: 'auto' | '1' | '2' | 'none' | string;
  no_face_mode?: 'padding' | 'zoom' | string;
  face_detect_interval?: string;
  face_filter_threshold?: number;
  face_two_threshold?: number;
  face_confidence_threshold?: number;
  face_dead_zone?: string;
  focus_active_speaker?: boolean;
  active_speaker_mar?: number;
  active_speaker_score_diff?: number;
  active_speaker_decay?: number;
  include_motion?: boolean;
  active_speaker_motion_threshold?: number;
  active_speaker_motion_sensitivity?: number;

  // Subtitles
  use_custom_subs?: boolean;
  subtitle_config?: Record<string, unknown>;
  enable_hook_header?: boolean;
  hook_header_style?: string;

  // Watermark
  watermark_mode?: 'disabled' | 'image' | 'text';
  watermark_image?: string;
  watermark_text?: string;
  watermark_text_color?: string;
  watermark_background_color?: string;
  watermark_background_opacity?: number;
  watermark_font_size?: number;
  watermark_position?: string;
  watermark_scale?: number;
  watermark_opacity?: number;
  watermark_h_margin?: number;
  watermark_v_margin?: number;
  watermark_custom_x?: number;
  watermark_custom_y?: number;
  watermark_start?: number;
  watermark_end?: number;
  watermark_fade_in?: number;
  watermark_fade_out?: number;


  // HTML Motion B-roll
  enable_html_broll?: boolean;
  enable_broll_sfx?: boolean;
  broll_sfx_volume?: number;
  skip_prompts?: boolean;
  custom_cmd?: string[];
}

export interface StoredWatermarkConfig {
  enabled: boolean;
  mode: 'disabled' | 'image' | 'text';
  serverImagePath?: string;
  imageFilename?: string;
  imagePreviewUrl?: string;
  watermarkText?: string;
  textColor?: string;
  fontSize?: number;
  position?: string;
  opacity?: number;
  scale?: number;
  hMargin?: number;
  vMargin?: number;
  customX?: number;
  customY?: number;
}

export interface JobResponse {
  job_id: string;
  status: string;
  message?: string | null;
}

export interface JobStatusResponse {
  job_id: string;
  status: JobStatus;
  stage?: string | null;
  percent?: number;
  elapsed?: string | null;
  output_dir?: string | null;
  error?: string | null;
  started_at?: string | number | null;
  ended_at?: string | number | null;
  return_code?: number | null;
  log_tail?: string[];
}

export interface ActiveJobResponse {
  active: boolean;
  job: JobStatusResponse | null;
}

// Upload schemas
export interface UploadResponse {
  filename: string;
  filepath: string;
  size: number;
  project_name?: string | null;
  chunk_index?: number | null;
  completed: boolean;
}

// Preview schemas
export interface VideoMetadata {
  width: number;
  height: number;
  duration: number;
  fps: number;
  bitrate?: number | null;
  codec?: string | null;
  aspect_ratio?: string | null;
}

export interface ThumbnailRequest {
  path: string;
  timestamp?: number;
  width?: number;
  height?: number;
}

export interface ThumbnailResponse {
  thumbnail_path: string;
  filename: string;
}

export interface SubtitleVideoPreviewRequest {
  video_path?: string;
  subtitle_config?: Record<string, unknown>;
  sample_text?: string;
  timestamp?: number;
  duration?: number;
}

export interface SubtitleVideoPreviewResponse {
  preview_url: string;
  file_path: string;
}

export interface SampleFrameItem {
  index: number;
  timestamp: number;
  time_label: string;
  path: string;
  filename: string;
  data_uri: string;
}

export interface SampleFramesRequest {
  path: string;
  count?: number;
  width?: number;
  height?: number;
}

export interface SampleFramesResponse {
  duration: number;
  frames: SampleFrameItem[];
}

// Library schemas
export interface ProjectSummary {
  name: string;
  path: string;
  created_at: number;
  modified_at: number;
  video_count: number;
  segment_count: number;
}

export interface ProjectDetail {
  name: string;
  path: string;
  created_at: number;
  modified_at: number;
  segments: Record<string, unknown>[];
  files: string[];
}

export interface AssetItem {
  name: string;
  path: string;
  size: number;
  modified_at: number;
  asset_type: 'video' | 'subtitle' | 'audio' | 'other' | string;
}

export interface ExportResponse {
  zip_path: string;
  filename: string;
  size_bytes: number;
}

export interface ClipRubricBreakdown {
  composite_score: number;
  hook_strength: number;
  retention_flow: number;
  emotional_resonance: number;
  shareability: number;
  audio_dynamics: number;
  verdict: string;
}

export interface GeneratedClipItem {
  name: string;
  path: string;
  size: number;
  folder_type: 'burned_sub' | 'final';
  score?: number | null;
  hook_title?: string | null;
  duration?: number | null;
  modified_at?: number | null;
  rubric?: ClipRubricBreakdown | null;
}

// Subtitle schemas
export interface SubtitleItem {
  index: number;
  start: number;
  end: number;
  text: string;
}

export interface SubtitleParseRequest {
  content?: string;
  file_path?: string;
  format?: 'srt' | 'vtt' | 'json' | string;
}

export interface SubtitleParseResponse {
  format: string;
  entries: SubtitleItem[];
  count: number;
}

export interface SubtitleConvertRequest {
  content?: string;
  file_path?: string;
  source_format?: string;
  target_format: 'srt' | 'vtt' | 'ass' | string;
}

export interface SubtitleConvertResponse {
  content: string;
  target_format: string;
  count: number;
}

export interface SubtitleSaveRequest {
  project_name?: string;
  file_path?: string;
  entries: SubtitleItem[];
  format?: 'srt' | 'vtt' | 'ass' | string;
  filename?: string;
}

export interface SubtitleSaveResponse {
  status: string;
  file_path: string;
  count: number;
}

export interface SubtitleStylePreviewRequest {
  font?: string;
  size?: number;
  color?: string;
  highlight_color?: string;
  outline_color?: string;
  outline_thickness?: number;
  shadow_color?: string;
  shadow_size?: number;
  bold?: boolean;
  italic?: boolean;
  uppercase?: boolean;
  highlight_size?: number;
  words_per_block?: number;
  gap_limit?: number;
  mode?: 'highlight' | 'word_by_word' | 'no_highlight' | string;
  underline?: boolean;
  strikeout?: boolean;
  border_style?: number;
  vertical_position?: number;
  alignment?: number;
  remove_punctuation?: boolean;
}

export interface SubtitleStylePreviewResponse {
  html: string;
}

export interface SubtitlePresetsResponse {
  presets: Record<string, Record<string, unknown>>;
}

// Google Drive schemas
export type GDriveTransferMode = 'symlink' | 'rclone' | 'oauth';

export interface GDriveStatusResponse {
  available: boolean;
  mode: 'colab_mount' | 'oauth' | 'rclone' | 'unconfigured' | string;
  message: string;
  rclone_available?: boolean;
  rclone_remotes?: string[];
  available_modes?: string[];
  disk_free_bytes?: number | null;
  disk_free_formatted?: string | null;
  disk_total_bytes?: number | null;
}

export interface GDriveVideoItem {
  id: string;
  name: string;
  size?: number | null;
  size_formatted: string;
  modified_time?: string | null;
  path?: string | null;
  remote?: string | null;
  source_mode?: 'colab_mount' | 'oauth' | 'rclone' | string | null;
}

export interface GDriveImportRequest {
  file_id?: string;
  file_path?: string;
  project_name?: string;
  transfer_mode?: GDriveTransferMode;
  remote?: string;
  remote_path?: string;
  expected_size?: number | null;
}

export interface GDriveImportResponse {
  status: string;
  video_path: string;
  project_folder: string;
  transfer_id?: string | null;
  mode?: string | null;
  bytes_total?: number | null;
  disk_free_bytes?: number | null;
  disk_warning?: string | null;
}

export interface GDriveTransferStatusResponse {
  transfer_id: string;
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled' | string;
  mode: string;
  remote: string;
  remote_path: string;
  filename: string;
  bytes_transferred: number;
  total_bytes?: number | null;
  percent: number;
  speed?: string | null;
  eta?: string | null;
  video_path?: string | null;
  project_folder?: string | null;
  error?: string | null;
  started_at: string;
  ended_at?: string | null;
  disk_warning?: string | null;
}

export interface GDriveTransferCancelResponse {
  transfer_id: string;
  status: string;
  message: string;
}

export interface GDriveExportRequest {
  project_name: string;
  destination_folder?: string;
}

export interface GDriveExportResponse {
  status: string;
  destination: string;
}

// System schemas
export interface SystemStatusResponse {
  status: string;
  gpu: {
    available?: boolean;
    name?: string;
    device_count?: number;
    cuda_version?: string;
    vram_total_mb?: number;
    vram_free_mb?: number;
    [key: string]: unknown;
  };
  disk: {
    total_gb?: number;
    used_gb?: number;
    free_gb?: number;
    percent_used?: number;
    [key: string]: unknown;
  };
  ffmpeg: {
    ffmpeg_available?: boolean;
    ffprobe_available?: boolean;
    version?: string;
    [key: string]: unknown;
  };
  python: {
    version?: string;
    executable?: string;
    [key: string]: unknown;
  };
  tools: Record<string, boolean>;
}

export interface SystemHealthResponse {
  status: string;
  timestamp: number;
}

export interface TestAiRequest {
  backend: string;
  base_url?: string;
  api_key?: string;
  model_name?: string;
}

export interface TestAiResponse {
  success: boolean;
  message: string;
  latency_ms?: number;
}

export interface PromptTemplateResponse {
  template: string;
}

// B-Roll schemas
export interface BrollTemplate {
  id: string;
  name: string;
  description?: string;
  default_duration?: number;
  sample_data?: Record<string, unknown>;
}

export interface BrollPreviewRequest {
  template_id: string;
  duration?: number;
  data?: Record<string, unknown>;
}

export interface BrollPreviewResponse {
  preview_url: string;
  file_path?: string;
}
