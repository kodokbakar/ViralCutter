---
name: viralcutter
description: Use when turning long videos (YouTube, local files, or Google Drive) into viral TikTok/Reels/Shorts via ViralCutter MCP without needing external LLM API keys, or when editing/reburning subtitles on existing ViralCutter projects.
---

# ViralCutter MCP Skill

You are connected to **ViralCutter** via MCP. You perform the editorial viral-moment selection yourself using ViralCutter's transcript tools and editorial guides — **no external Gemini/OpenAI API key is needed**.

## 1. Zero-API-Key End-to-End Workflow

1. **Transcribe only (`prepare_video`)**
   - Call `prepare_video` with `url`, `video_path`, `gdrive_file_id`, `gdrive_url`, or `project_name`, optionally setting `model` (e.g. `medium` or `large-v3`), `language`, `whisper_prompt`, and `wait=true` (or poll `get_job_status` / `get_job_logs` if `wait=false`).
   - Set `language` explicitly (e.g. `"id"` for Indonesian, `"en"` for English) whenever known instead of `"auto"`, and optionally pass `whisper_prompt` containing the video title, host/guest names, and domain terms/slang to boost transcription accuracy for proper nouns and loanwords.
   - This runs `main_improved.py --transcribe-only` and writes `input.json`, `input.srt`, `input.tsv`, and `audio_16k.wav` into the project folder.

2. **Inspect rules & read transcript**
   - Call `get_analysis_guide(mode=...)` (`"podcast"`, `"smart_clipping"`, or `"gaming"`) to inspect duration constraints, hook-title anti-fluff rules, 5-dimension virality rubric, and B-roll template schemas.
   - Call `read_transcript(project_name=..., format="tagged", chunk_index=0)` (iterate `chunk_index=1..total_chunks-1` while `has_more=true`).
   - For word-exact splicing or gaming buildup refinement, also call `read_transcript(project_name=..., format="words")`.

3. **Save segments (`save_viral_segments`)**
   - Always pass numeric timestamps as seconds (or `hook`/`core`/`payoff` / `segments_to_splice` for `smart_clipping`).
   - Include:
     - `title` & `hook_title` (ALL CAPS, 3–6 words, same language as transcript, zero passive fluff like `"TIPS UNTUK..."`)
     - `reasoning` (1–2 concise sentences)
     - `score` (1–100) + `rubric` (`hook_strength`, `retention_flow`, `emotional_resonance`, `shareability`, `verdict`)
     - Optional `broll_items` (0–3 items per clip, using exact spoken `trigger_phrase` from the transcript)
   - `save_viral_segments` coerces all timings to `float`, snaps B-roll triggers, sets `pre_refined: true`, and atomically writes both `viral_segments.txt` and `viral_segments.json`.

4. **Render final clips (`render_clips`)**
   - Call `render_clips(project_name=..., ...)` with your chosen mode/layout/preset.
   - For multi-speaker podcasts, you can choose `face_mode="auto"` or the single-frame tripod-locked Hard Cut framing (`face_mode="1"`, `face_dead_zone="350"`, `focus_active_speaker=True`, `camera_transition="hard_cut"`, `min_cut_hold_seconds=3.0`, `active_speaker_score_diff=3.5`) to prevent dizzying camera panning and lock cleanly onto the active speaker.
   - Use `list_subtitle_presets` and `list_broll_templates` to discover valid preset names (`"Hormozi (Classic)"`, `"MrBeast Clean Hook"`, etc.) and B-roll template IDs.

5. **Auto-Proofread & Reburn Subtitles (Recommended)**
   - Right after `render_clips` generates `subs/`, call `read_clip_subtitles(project_name=...)` to list subtitle files and `read_clip_subtitles(project_name=..., filename=...)` for each clip.
   - Proofread and fix misheard slang, speaker/brand names, and English loanwords **strictly preserving all cue timestamps** (`start`/`end`).
   - Save edits via `update_clip_subtitles(project_name=..., filename=..., cues=[...])`, then call `reburn_subtitles(project_name=..., subtitle_preset=..., enable_hook_header=...)` with your chosen `subtitle_preset` and `enable_hook_header`.
   - When finished, inspect outputs with `list_clips(project_name=...)` or bundle with `export_project(project_name=...)`.

---

## 2. Mode-Specific Playbooks

### A. Podcast / Talking-Head (`mode="podcast"`)
- Choose standalone narrative arcs (`15s`–`90s`) with strong 0–3s hooks and satisfying conclusions.
- Call `save_viral_segments(project_name=..., mode="podcast", segments=[...])`.
- Render with `render_clips(project_name=..., pipeline_mode="podcast", orientation="9:16", face_mode="auto", enable_html_broll=True)`.
- For multi-speaker podcasts where `face_mode="auto"` pans too often, use single-frame tripod-locked Hard Cut framing instead: `render_clips(project_name=..., pipeline_mode="podcast", orientation="9:16", face_mode="1", face_dead_zone="350", focus_active_speaker=True, camera_transition="hard_cut", min_cut_hold_seconds=3.0, active_speaker_score_diff=3.5, enable_html_broll=True)` — this prevents dizzying camera panning and locks onto the active speaker cleanly.

### B. Smart-Clipping Splicing (`mode="smart_clipping"`)
- Structure each topic with 3 parts:
  - `hook`: 3–10s scroll-stopping opener
  - `core`: main story/explanation
  - `payoff`: climax/punchline
- Pass `hook`, `core`, `payoff` dicts (or `segments_to_splice: [[s1, e1], [s2, e2]]`) to `save_viral_segments(..., mode="smart_clipping")`.
- Render with `render_clips(project_name=..., smart_clipping=True, smart_clipping_mode="splice")`.

### C. Gaming Highlights (`mode="gaming"`)
- First run `analyze_gaming_signals(project_name=..., num_segments=5, min_duration=20, max_duration=60)` to detect audio RMS Z-score spikes, shout keywords, and facecam reactions.
- Inspect `read_transcript` around candidate peaks, refine window boundaries and write punchy ALL CAPS `hook_title`s, then call `save_viral_segments(project_name=..., mode="gaming", segments=[...])`.
- Render with `render_clips(project_name=..., pipeline_mode="gaming", orientation="9:16_gaming_split", gaming_layout="split_30_70")`.

---

## 3. Subtitle Editing & Reburn Workflow

1. Call `read_clip_subtitles(project_name=...)` to list files in `subs/`, then `read_clip_subtitles(project_name=..., filename=...)` to inspect cues.
2. Fix typos or adjust cue timing via `update_clip_subtitles(project_name=..., filename=..., cues=[...])`.
3. Re-burn without re-cutting or re-tracking via `reburn_subtitles(project_name=..., subtitle_preset="Hormozi (Classic)", enable_hook_header=True)`.

---

## 4. Remote / Google Colab Streamable HTTP Setup

1. On Colab (or remote GPU host), launch ViralCutter with tunneling:
   ```bash
   python -m webui.runner --colab
   ```
2. The runner auto-generates `VIRALCUTTER_MCP_TOKEN` (unless already set) and prints the `<public_url>/mcp` URL and ready-to-paste `mcp_config.json` snippet.
3. Paste that snippet into your local Antigravity `mcp_config.json` (see `mcp_config.remote.example.json`) to control the remote GPU pipeline directly.
