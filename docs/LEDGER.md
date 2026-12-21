# PROJECT LEDGER — ViralCutter

## Context
- **Goal**: Open-source AI tool to turn long videos into viral shorts (TikTok/Reels/Shorts) with dynamic captions, face tracking, and smart clipping.
- **Current Objective**: Resolve execution log streaming & process concurrency bugs (`AUDIT-LOGSTREAM-BACKEND`), maintain robust Google Drive & Colab integration, and optimize end-to-end rendering pipelines.
- **Constraints**:
  - Strict worktree isolation (max 3 concurrent pipelines; single writer per worktree).
  - Forbidden git commands: `stash`, `reset`, force-push, history rewrite.
  - Protected paths: `models/`, `credentials.json`, `token_drive.json`, `webui/PREVIEW/`, `VIRALS/`, `.worktrees/`, `webui/frontend/dist/`.
  - Cross-platform support (Linux, Windows, macOS).

## Tasks

| ID / Ref | Task | Owner | Branch / Worktree | Status | Evidence / Next |
| --- | --- | --- | --- | --- | --- |
| `issue-8` | Unify 16kHz audio extraction cache for Whisper & detector | developer | `feat/issue-8` | `DONE` | Commits `a622305`, `54ed543`, merged `6cd5ae6` |
| `issue-9` | Merge gaming split & subtitles into single-pass filtergraph | developer | `feat/issue-9` | `DONE` | Commits `0779f61`, `bb75b30`, merged `3f1096b` |
| `issue-6` | Parallelize clip layout rendering and subtitle burning | developer | `feat/issue-6` | `DONE` | Commits `b533c6a`, `7e20aab`, merged `373b4d9` |
| `issue-10` | Zero-copy symbolic link import to eliminate Cloudflare 524 timeouts | developer | `feat/issue-10` | `DONE` | Commits `a47ebc6`, `ca8ad49`, `90d4116`; Tester PASS & Reviewer APPROVE; PR #14 merged |
| `issue-11` | Missing auto-scroll, SSE reconnection, and DOM thrashing in GeneratorTab | developer | `fix/issue-11` | `DONE` | Commits `c915d9a`, `d6e7e62`, `889aa7f`; Tester PASS & Reviewer APPROVE; PR #15 merged |
| `issue-12` | Pipe reader UnicodeDecodeError, cancellation race, orphaned GPU processes | developer | `fix/issue-12` | `DONE` | Commits `409e8d8`, `b4a8c2b`, `4341d37`; Tester PASS & Reviewer APPROVE; PR #16 merged |
| `issue-13` | Readline blocks on \r progress bars, stdout flush, SSE cursor resume | developer | `fix/issue-13` | `DONE` | Commits `fb2e3b7`, `a19ebba`; Tester PASS & Reviewer APPROVE; PR #17 merged |
| `issue-18` | Parallel chunking, token compaction, low-latency API call optimizations | developer | `feat/issue-18` | `DONE` | Commits `4536414`, `a678bff`; Tester PASS & Reviewer APPROVE; PR #25 merged (`9e3fc6d`) |
| `issue-19` | Local scratch extraction for facecam reaction frame seeking on Drive FUSE | developer | `perf/issue-19` | `DONE` | Commits `19d4318`, `ca0ac77`; Tester PASS & Reviewer APPROVE; PR #24 merged (`be13507`) |
| `issue-20` | Bypass redundant FFmpeg audio demuxing using cached 16kHz PCM audio | developer | `perf/issue-20` | `DONE` | Commits `68c7066`, `7bc1d9f`; Tester PASS & Reviewer APPROVE; Merged into main (`1268916`) |
| `issue-21` | Early-exit facecam reaction detection for gameplay-only streams | developer | `perf/issue-21` | `DONE` | Commits `3cee0e2`, `fc68528`; Tester PASS & Reviewer APPROVE; Merged into main (`f4482c2`) |
| `issue-22` | Prioritize lightweight face detector for facecam reaction scoring | developer | `perf/issue-22` | `DONE` | Commits `c210aa2`, `afb97ca`; Tester PASS & Reviewer APPROVE; PR #26 merged (`6348ade`) |
| `issue-23` | Fast-fail timeout guard and low token budget for LLM candidate refinement | developer | `perf/issue-23` | `DONE` | Commits `986e305`, `6fc5ebb`; Tester PASS & Reviewer APPROVE; Merged into main (`fd7ff06`) |
| `issue-27` | Fix subtitle early desync in podcast mode (`smart_clipping=false`) due to keyframe snapping | developer / tester / reviewer / integrator | `fix/issue-27` (cleaned) | `DONE` | Commits `d269ff8`, `45cadaf`, merged into `main` (`a222ac8`); Tester PASS (14 mocked `unittest` + `py_compile`), Reviewer APPROVE; Colab E2E/full `pytest` deferred |
| `issue-28` | Fix raw `.aac` extraction and forced `-r fps` A/V drift in `edit_video.py` | developer / tester / reviewer / integrator | `fix/issue-28` (cleaned) | `DONE` | Commits `d27acd1`, `f11cf6f`, `53af060`, merged into `main` (`e9bcf64`); Tester PASS & Reviewer APPROVE; 59 targeted `pytest` + synthetic `ffmpeg` A/V & VFR checks passed; Colab full E2E deferred |
| `issue-29` | Fix `gap_limit` clamping pulling word `start_sec` backwards in `adjust_subtitles.py` | developer / tester / reviewer / integrator | `fix/issue-29` (cleaned) | `DONE` | Commits `7a6395f`, `2ad8ea1`, merged into `main` (`a234f7c`); Tester PASS & Reviewer APPROVE; 56 subtitle + 33 sync `pytest` passed on `main` (20 hook header passed pre-merge); Colab E2E deferred |
| `issue-31` | Harden splice narrative validation, `refine_segments` compatibility, and clause-aware snapping | developer / tester / reviewer / integrator (Swarm) | `feat/issue-31` (cleaned) | `DONE` | Commits `1171011`, `a357a24`, `d73078a`, merged into `main` (`a90f848`); Tester PASS & Reviewer APPROVE; 122 targeted `pytest` + 2 subtests passed on `main` (`py_compile` exit 0); Colab E2E & `yt_dlp`/frontend suites deferred |
| `issue-32` | Smooth splice A/V transitions via `filter_complex` crossfade, pause compression, and jump-cut polish | developer-2 / tester-2 / reviewer-2 / integrator-2 (Swarm) | `feat/issue-32` (cleaned) | `DONE` | Commits `f62d657`, `ddf7385`, merged into `main` (`d38abd8`); Tester PASS & Reviewer APPROVE; 147 targeted `pytest` + 2 subtests passed on `main` (`py_compile` exit 0); Colab E2E & `yt_dlp`/`fastapi`/frontend suites deferred |
| `max-tokens-128k` | Expand cloud/custom AI `max_tokens` default from `16384` to `131072` (128K) with safe HTTP 400 fallback | developer-3 / tester-3 / reviewer-3 / integrator-3 (Swarm) | `feat/max-tokens-128k` (cleaned) | `DONE` | Commits `5ab45c8`, `68d089a`, merged into `main` (`97d11bf`); Tester PASS & Reviewer APPROVE; 139 targeted `pytest` passed on `main` (`py_compile` exit 0); live 128K provider check deferred |
| `issue-33` | Async `rclone` import mode for large (8GB+) videos and GDrive WebUI tab | dev-33 / tester-33 / reviewer-33 (Swarm) | `feat/issue-33` / `.worktrees/issue-33` | `WIP` | Commits `06ae710`, `da55653`, `3d54c78`; Tester PASS (`107 passed`) & Reviewer APPROVE; awaiting human merge approval (`tsc`/`vitest` & live `rclone` deferred) |
| `issue-34` | Enable NVDEC hardware decoding (`-hwaccel cuda`) in `gaming_split.py` | dev-34 / tester-34 / reviewer-34 (Swarm) | `feat/issue-34` / `.worktrees/issue-34` | `WIP` | Commit `b5fde14`; Tester PASS (`33 passed`) & Reviewer APPROVE; awaiting human merge approval |
| `issue-35` | Use NVDEC/NVENC instead of hardcoded `libx264` in `extract_facecam_scratch_video` | dev-35 / tester-35 / reviewer-35 (Swarm, stacked on `feat/issue-34`) | `feat/issue-35` / `.worktrees/issue-35` | `WIP` | Commits `9855fe2`, `83cd064`; Tester PASS (`96 passed`) & Reviewer APPROVE; awaiting human merge approval |

Status: `TODO` · `WIP` · `BLOCKED` · `DONE`

## Decisions

| Ref | Decision / Reason |
| --- | --- |
| `DEC-001` | **FastAPI SSE Log Streaming**: Transitioned from Gradio WebSockets to FastAPI SSE (`/api/v1/jobs/{id}/logs/stream`) for modularity and decoupled UI. |
| `DEC-002` | **Single-Pass Filtergraph (`issue-9`)**: Merged gaming split framing and subtitle burning into a single FFmpeg command to eliminate intermediate disk I/O and re-encoding latency. |
| `DEC-003` | **Unified Audio Extraction (`issue-8`)**: Shared a single 16kHz mono WAV extraction between Whisper transcription and moment detection. |
| `DEC-004` | **Parallel Clip Layout Rendering (`issue-6`)**: Parallelized independent clip exports across multiprocessing workers. |
| `DEC-005` | **Symlink-First Video Import**: Prefer `os.symlink` over `shutil.copy2` for Google Drive and local source files to prevent duplicate disk storage and reduce setup latency. |
| `DEC-006` | **Worktree Isolation & Antigravity V2**: Enforce strict isolated worktrees per feature/fix, with move-only task verification before dispatching agent writes. |
| `DEC-007` | **In-Memory FIR Audio Bandpass & RMS Cache (`issue-20`)**: Bypassed redundant FFmpeg audio demuxing using cached 16kHz WAV PCM with NumPy FIR bandpass and persistent atomic `rms_cache.json`. |
| `DEC-008` | **Facecam Early-Exit & Weight Redistribution (`issue-21`)**: Short-circuited 75 frame seeks when facecam is disabled or undetected (`(None, None)`), redistributing fusion weights to `w_audio=0.70`, `w_kw=0.30`. |
| `DEC-009` | **Fast-Fail LLM Refinement Guard (`issue-23`)**: Guarded gaming LLM refinement with `timeout=8.0s`, `max_tokens=1024`, `max_retries=1`, structured JSON mode, and instant fallback to local heuristic titles. |
| `DEC-010` | **Parallel Cloud AI Segmentation & Pooled Clients (`issue-18`)**: Parallelized cloud LLM chunks via `ThreadPoolExecutor(max_workers=min(4, N))` (keeping `local`/`manual` sequential), pruned prompt rubrics with local `normalize_rubric_dict` hydration, thinned tags to 12s, enabled native JSON mode with 400 fallback, and pooled `requests.Session`/`genai.Client`. |
| `DEC-011` | **Drive FUSE Facecam Scratch Pre-Extraction (`issue-19`)**: Pre-extracted only the cropped facecam quadrant via single-pass FFmpeg into local scratch storage on `/content/drive` & `/mnt/` mounts with 50MB disk guard and `already_cropped=True` coordinate mapping. |
| `DEC-012` | **Lightweight Detector Cascade & Temporal ROI Caching (`issue-22`)**: Prioritized MediaPipe Face Mesh -> OpenCV Haar Cascade -> lazy InsightFace fallback with 30%-padded temporal ROI caching across sample offsets and guaranteed `face_mesh.close()` cleanup. |
| `DEC-013` | **Keyframe-Aligned Transcript Window on Stream-Copied Cuts (`issue-27`)**: Preserved `#5` stream-copy cutting in `scripts/cut_segments.py` and probed `ffprobe` preceding keyframe/stream start & duration on non-empty stream-copied outputs to align `cut_json_transcript` (and 1-slice `segments_to_splice`) without breaking re-encode fallbacks or mocked tests. |
| `DEC-014` | **Direct Container Audio Muxing & Lazy VFR Normalization (`issue-28`)**: Removed raw ADTS `.aac` extraction and forced `-r` muxing in `scripts/edit_video.py`, muxing audio directly from `input_file` with `-itsoffset` / `asetpts`+`aresample=async=1:min_hard_comp=0.001:first_pts=0` PTS alignment, `-an` silent video support, and single-pass lazy VFR-to-CFR normalization across `edit()` and `generate_short_*`. |
| `DEC-015` | **Forward Gap Bridging & Overlap-Only Start Clamping (`issue-29`)**: Refactored `generate_ass_from_file` in `scripts/adjust_subtitles.py` to buffer spoken `Default` dialogue events, close gaps `< gap_limit` by extending `prev["end"] = start_sec` forward without shifting incoming `start_sec` backwards (keeping Layer 1 `HookHeader` separate), clamp `start_sec` only on true overlaps, and compute `timeline_data` `mid_time` post-bridging. |
| `DEC-016` | **Splice Narrative Sanitization, Clause Snapping & Refine Coexistence (`issue-31`)**: Added `normalize_splice_intervals()` in `scripts/smart_clipping.py` (malformed/non-finite guard, cold-open overlap subtraction, min/max total spliced duration enforcement), sentence/clause-tiered boundary snapping, flexible list/dict `core` beats (`MAX_CORE_SLICES=5`), structured `"rubric"` JSON schema & `verdict` precedence, standalone coherence rules/`check_splice_coherence()`, safe `prompt_file` & `--themes`/`--viral` wiring, and made `scripts/refine_segments.py` + `main_improved.py` splice-aware with `save_viral_segments` JSON sync. |
| `DEC-017` | **Single-Pass `filter_complex` Splicer, Pause Compression & Jump-Cut Polish (`issue-32`)**: Replaced intermediate `subseg_*.mp4` concat with single-pass `-filter_complex` splicing (`build_ffmpeg_splice_command`, `probe_media_stream_info`) using non-overlapping micro `afade` (`audio_fade_ms=20.0`, preserving zero `cut_json.py` subtitle drift), silent `-an` handling, chunked/`-filter_complex_script` fallbacks, alternating `punch_in_zoom` with `setsar`, clamped J/L-cut (`adelay`+`amix`+`atrim`), natural `target_pause=0.18` compression with cached-WAV RMS non-lexical burst protection in `remove_dead_air_from_segment()`, and `--smart-*` CLI forwarding via `main_improved.py` & `cut_segments.py`. |
| `DEC-018` | **128K Custom API `max_tokens` with Bounded HTTP 400 Step-Down (`max-tokens-128k`)**: Defined `DEFAULT_CUSTOM_API_MAX_TOKENS = 131072` and `_CUSTOM_API_MAX_TOKENS_FALLBACKS = (65536, 16384)` in `scripts/create_viral_segments.py` (reused in `scripts/smart_clipping.py`), added `_extract_max_tokens_limit()` and bounded HTTP 400 fallback in `call_custom_api` (preserving `response_format` fallback, generic `"context length"` non-retry, and accepted downgrade across `429/5xx` retries without omitting `max_tokens`), while keeping `gaming_scorer.py` (`1024`), local LLM (`4096`), ping (`5`), and `call_gemini` (`None`) unchanged. |

## Rules
- Read this ledger before starting or resuming work.
- Claim a unique task before work; parallel tasks use isolated branches/worktrees when editing code.
- Orchestrator is the sole writer; agents report changes and evidence via task ID in handoff reports.
- Update only on claim (`WIP`), blocker (`BLOCKED`), handoff, or completion (`DONE`). Keep entries short and factual.
- Mark `DONE` only when acceptance criteria are met and checks are verified; cite test/commit/PR evidence. Record blockers with next action.
- Keep shared decisions only. No transcripts, duplicate docs, secrets, or verbose logs.
- Archive completed rows when no longer needed; retain durable references in git history or project specs.
