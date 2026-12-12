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
| `feat-mcp` | Add ViralCutter MCP Server (Stdio + Streamable HTTP `/mcp`), zero-API-key pipeline hooks, and Antigravity plugin bundle | architect / developer / reviewer / tester / integrator | `feat/mcp-server` + `fix/mcp-py311-queue` (merged) | `DONE` | Commits `fdb5768`, `d62b2d6`, `e59a96c` (merged `c6c05ca`) + Python 3.11 `_SessionState.queue` fix `d0c325f` (merged `027220d`, local-only, no push); Reviewer APPROVE & Tester PASS; 29/29 MCP `pytest` + 17/17 hotfix `pytest` passed on `main` |
| `fix-mcp-fastapi` | Remove `from __future__ import annotations` from `http.py` so FastAPI resolves lazy `Request` param on `/mcp` | developer / reviewer / tester / integrator | `fix/mcp-fastapi-annotations` (cleaned) | `DONE` | Commit `349eb94`, merged locally into `main` (`b96c8dc`, no push); Reviewer APPROVE (verified ASGI `POST /mcp` 200 on `.venv` Python 3.11 + FastAPI 0.163.2) & Tester PASS (30/30 MCP `pytest`, 17/17 post-merge); all temporary worktrees/branches cleaned |
| `fix-edit-video-mediapipe` | Fix `dict` `detection_period` TypeError and uninitialized `coordinate_log` NameError in `edit_video.py` MediaPipe/Haar paths | developer / reviewer / tester / integrator | `fix/edit-video-mediapipe` (cleaned) | `DONE` | Commits `2b98786`, `b36d6da`, merged locally into `main` (`1cdccb6`, no push); Reviewer APPROVE & Tester PASS; 16/16 `test_edit_video_sync.py` passed post-merge on `main` (Python 3.15 `pytest` + `.venv` Python 3.11 `unittest`), worktree/branch cleaned |
| `fix-mcp-github-readiness` | Fix YouTube-title project lookup, default Whisper model (`medium`), Windows dependency pins, and MCP README docs | developer / reviewer / tester / integrator | `feat/antigravity-mcp` (cleaned) | `DONE` | Commits `10872f6`, `c4ee871` integrated on `feat/antigravity-mcp` (unpushed for user); Reviewer APPROVE & Tester PASS (33/33 MCP `pytest` on Python 3.15 + `.venv` 3.11, `uv pip install --dry-run` & `--override` + cold `uv pip compile` exit 0) |
| `hard-cut-speaker` | Add tripod-locked Active-Speaker Hard Cut (`camera_transition="hard_cut"`, MediaPipe MAR speaker focus, horizontal dead-zone lock, no pose fallback, Lanczos4 upscale) | developer / tester / reviewer | `feat/hard-cut-speaker` (`../ViralCutter-wt/hard-cut-speaker`) | `WIP` | Commits `471f816`, `00897e6`, `24a7366`, `7a3e985`; Tester PASS (`17/17` & `16/16` `.venv` unittest; `65/65` pytest) & Reviewer APPROVE; 5 clips verified rendered cleanly (`face_mode=1`, `dead_zone=350`, `min_cut_hold=3.0`, `score_diff=3.5`, `hard_cut`); awaiting human approval to merge into `feat/antigravity-mcp` via `integrator` |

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
| `DEC-016` | **Dual-Transport Zero-Dependency ViralCutter MCP Server (`feat-mcp`)**: Implemented spec-compliant MCP 2025-03-26/2024-11-05 core in `viralcutter_mcp/` using pure Python stdlib (no extra PyPI dependencies) with fd-level Stdio stdout isolation (`scripts/launch_mcp.py`) and lazy FastAPI Streamable HTTP `/mcp` mounted before SPA catch-all (Bearer `VIRALCUTTER_MCP_TOKEN`, server-enforced `transport_mode`, strict `Origin` check), paired with `--transcribe-only`/`--use-existing-segments` pipeline hooks, float timestamp coercion, and `.agents/plugins/viralcutter-mcp/` auto-discovery plugin. |
| `DEC-017` | **Safe Detection Interval Resolution & Coordinate Log Init (`fix-edit-video-mediapipe`)**: Added `_resolve_detection_interval_frames` in `scripts/edit_video.py` reusing `_parse_optional_float` to handle `dict`, scalar, `None`, and invalid/non-finite `detection_period` or `fps` inputs uniformly across `generate_short_mediapipe` and `generate_short_haar`, and initialized `coordinate_log = []` in `generate_short_mediapipe` so auto-crop 9:16 and 2-face split-screen never fall back silently to padding on `dict` intervals or no-face frames. |
| `DEC-018` | **GitHub-Readiness MCP & Windows Dependency Alignment (`fix-mcp-github-readiness`)**: Updated `resolve_project_dir` in `viralcutter_mcp/security.py` to support existing direct-child YouTube-titled directories inside `VIRALS_DIR` (preserving strict parent/symlink/traversal/protected-dir boundaries), changed `prepare_video` default Whisper model to `medium` (compatible with `faster-whisper==1.0.0`), kept `requirements.txt` solver-clean (`ctranslate2==4.4.0`, `av==11.0.0`, `setuptools<81`) while applying `--only-binary av --override` (`av>=11.0.0,<13`, `ctranslate2==4.6.0`) and unpinned `onnxruntime`/`onnxruntime-gpu` in Windows `.bat` installers, and documented Antigravity MCP in `README_en.md` / `README.md`. |

## Rules
- Read this ledger before starting or resuming work.
- Claim a unique task before work; parallel tasks use isolated branches/worktrees when editing code.
- Orchestrator is the sole writer; agents report changes and evidence via task ID in handoff reports.
- Update only on claim (`WIP`), blocker (`BLOCKED`), handoff, or completion (`DONE`). Keep entries short and factual.
- Mark `DONE` only when acceptance criteria are met and checks are verified; cite test/commit/PR evidence. Record blockers with next action.
- Keep shared decisions only. No transcripts, duplicate docs, secrets, or verbose logs.
- Archive completed rows when no longer needed; retain durable references in git history or project specs.
