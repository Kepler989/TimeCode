# Implementation Plan: Vertical-Slice Execution

Each slice delivers a runnable, verified end-to-end capability before moving to the next. Wait for user confirmation after completing and verifying each slice.

---

## Slice 1: Repo Scaffold, Docker Infrastructure, Neon DB + Alembic, Health Check
**Goal:** Bootable FastAPI + Redis + Neon PostgreSQL skeleton with schema migrations applied and health check verified.

### Deliverables
- Repository layout (`backend/app/{api,core,db,models,services,workers}`, `backend/alembic`, `backend/tests`).
- `backend/pyproject.toml` (Python 3.11+, FastAPI, Uvicorn, SQLAlchemy 2.0, `asyncpg`, `psycopg[binary]`, `pgvector`, Alembic, Pydantic v2, `pydantic-settings`, Celery, Redis, `pytest`).
- `backend/Dockerfile` (Python 3.11-slim with `ffmpeg`, `tesseract-ocr`, system libs for OpenCV/Pillow).
- `.env.example` documenting all required and optional keys.
- `docker-compose.yml` defining `api`, `worker`, `redis`, `flower`, and `frontend` (placeholder/wired as frontend arrives in Slice 6), shared `media_data` volume, healthchecks, and worker concurrency/memory guardrails.
- `backend/app/core/config.py`: typed `Settings` with safe Neon URL normalization (`asyncpg` SSL/statement cache handling + direct URL fallback for Alembic).
- `backend/app/db/session.py`: async engine/session (`asyncpg`, `pool_pre_ping=True`, `statement_cache_size=0`) and sync engine/session (`psycopg`, `pool_pre_ping=True`, `prepare_threshold=None`).
- `backend/app/models/job.py`: SQLAlchemy 2.0 models matching the canonical schema (`media_jobs`, `transcript_segments`, `slide_keyframes`, `knowledge_chunks` with `VECTOR(768)` and generated `fts_vector`).
- Alembic initial migration: enables `vector` + `pgcrypto`, creates all 4 tables, `idx_transcript_job_time`, `idx_slides_job_time`, HNSW index (`idx_chunks_embedding_hnsw`), and GIN index (`idx_chunks_fts_gin`).
- `backend/app/main.py` & `backend/app/api/health.py`: `GET /health` verifying Neon DB (`SELECT 1` + `vector` extension) and Redis (`PING`).

### Verification Gate
1. `alembic upgrade head` succeeds cleanly against Neon (`DATABASE_URL_DIRECT`) or local Postgres fallback if Neon creds aren't provided yet.
2. `GET /health` returns `200 OK` with `{"status": "ok", "database": "ok", "redis": "ok"}`.
3. `pytest backend/tests/test_health.py` passes (unit + config URL normalization tests).

---

## Slice 2: File Upload, Storage Abstraction, Celery + Redis DAG Wiring, SSE Streaming
**Goal:** Upload an MP4/MKV/MP3/WAV file, store it via the storage abstraction, dispatch the full Celery chain+chord DAG (using stub stages until Slices 3–5), and observe live SSE progress updates and error recording.

### Deliverables
- `backend/app/services/storage.py`: minimal `StorageBackend` protocol with `LocalStorageBackend` (streamed chunked writes, sanitized keys, path traversal protection) and `S3StorageBackend` (`boto3` multipart/stream + presigned GET URLs).
- `backend/app/api/jobs.py`:
  - `POST /api/v1/jobs`: streamed upload (1MB chunks, avoids buffering gigabyte videos in RAM), extension + MIME + size validation, creates `media_jobs` (`PENDING`), dispatches Celery workflow.
  - `GET /api/v1/jobs`, `GET /api/v1/jobs/{job_id}`, `DELETE /api/v1/jobs/{job_id}`.
  - `GET /api/v1/jobs/{job_id}/media`: HTTP `206 Partial Content` Range streaming via `FileResponse` (or S3 307 presigned redirect).
  - `GET /api/v1/jobs/{job_id}/stream`: SSE endpoint emitting initial DB snapshot followed by Redis pub/sub events (`job_events:{job_id}`) with 15s keepalive heartbeats and terminal auto-close.
- `backend/app/core/events.py`: sync publisher (used by Celery workers) + async subscriber (used by FastAPI SSE).
- `backend/app/workers/celery_app.py`: Celery 5 config (`worker_prefetch_multiplier=1`, `task_acks_late=True`, `task_reject_on_worker_lost=True`, `worker_process_init` hook for fork-safe per-process `ModelRegistry`).
- `backend/app/workers/tasks.py`: atomic Postgres state updater (`stage_progress` JSONB merge + SSE publish), failure handler (`error_stage` + full traceback into `media_jobs.error_log`), and wired chain+chord DAG stubs.

### Verification Gate
1. Upload a sample media file via `POST /api/v1/jobs` -> receives `201` with `job_id`.
2. Connect to `GET /api/v1/jobs/{job_id}/stream` -> receives ordered SSE events through every stub stage to `COMPLETED`.
3. Simulated task failure test verifies `media_jobs.status == 'FAILED'`, `error_stage` populated, `error_log` contains traceback, and terminal SSE failure event fires.
4. Range request (`Range: bytes=0-1023`) to `/api/v1/jobs/{job_id}/media` returns `206 Partial Content`.
5. `pytest backend/tests/test_jobs_and_dag.py` passes.

---

## Slice 3: FFmpeg Worker (Audio Normalization + Scene-Change Keyframes + pHash Deduplication)
**Goal:** Replace the Stage 1 stub with real FFmpeg audio extraction, scene-change keyframe extraction with exact timestamps, and perceptual hash deduplication.

### Deliverables
- `backend/app/services/media.py`:
  - `probe_media(path)`: `ffprobe` duration, video/audio stream detection.
  - `extract_audio_wav(src, dst)`: 16kHz mono 16-bit PCM WAV via `ffmpeg-python`.
  - `extract_deduped_keyframes(src, out_dir, scene_threshold, phash_threshold)`: FFmpeg `select='eq(n,0)+gt(scene,0.3)'` + `showinfo` timestamp parsing + `imagehash.phash` deduplication across seen slides.
- Wire `extract_media` task in `backend/app/workers/tasks.py`:
  - Downloads/opens raw file via `StorageBackend`, runs normalization & keyframe extraction in a temp workspace (`tempfile.TemporaryDirectory`), uploads WAV + surviving slide JPEGs to storage, atomically replaces `slide_frames` rows for `job_id` (idempotent), updates `duration_seconds` and `audio_storage_key`.
- Add `GET /api/v1/jobs/{job_id}/slides` and `GET /api/v1/jobs/{job_id}/slides/{frame_id}/image`.

### Verification Gate
1. Unit tests generate synthetic test clips with `ffmpeg` (a 3-slide video with an intentional duplicate slide + an audio-only WAV file) and verify:
   - Extracted audio is exactly 16000Hz, 1 channel, PCM s16le.
   - Duplicate slide is deduplicated by pHash; distinct slides are saved with accurate timestamps (`±0.2s`).
   - Audio-only input extracts WAV and cleanly records 0 slides.
   - Re-running `extract_media` on the same `job_id` produces the exact same row count (idempotency check).

---

## Slice 4: ASR + Speaker Diarization Worker (`faster-whisper` + `pyannote.audio`)
**Goal:** Replace Stage 2A stub with real word-level transcription, speaker diarization, and maximum-overlap word-to-speaker alignment.

### Deliverables
- Update `ModelRegistry` in `backend/app/workers/celery_app.py` to lazily load and hold `WhisperModel` (`WHISPER_MODEL`, `WHISPER_DEVICE`, `WHISPER_COMPUTE_TYPE`) and `pyannote.audio.Pipeline` (`pyannote/speaker-diarization-3.1`) once per worker child process via `worker_process_init`.
- `backend/app/services/asr.py`:
  - `transcribe_audio(wav_path, model)` -> word-level tokens with start/end/probability (`vad_filter=True`).
  - `diarize_audio(wav_path, pipeline)` -> speaker turn intervals `(start, end, speaker)`.
  - `align_words_to_speakers(words, turns)` -> `O(W + T)` max temporal overlap assignment, `0.5s` gap fallback, segment grouping (speaker change / `>1.5s` pause / `>30s` cap).
- Wire `transcribe_and_diarize` task in `backend/app/workers/tasks.py` to persist `transcript_segments` atomically and idempotently.
- Add `GET /api/v1/jobs/{job_id}/transcript`.

### Verification Gate
1. Pure unit tests on `align_words_to_speakers` covering: overlapping speakers, mid-word turn boundary, brief silence gaps (`<0.5s` vs `>0.5s`), empty turns, and segment splitting boundaries.
2. End-to-end worker test on a real/synthetic speech WAV verifying `transcript_segments` rows, monotonic timestamps, `words_json` populated, and idempotent re-run behavior.

---

## Slice 5: Slide OCR, Temporal Fusion, `pgvector` Indexing & LLM Structured Synthesis
**Goal:** Complete Stages 2B, 3, and 4 so uploaded recordings produce OCR-annotated slides, fused vector-indexed chunks, and structured summaries/chapters/action items.

### Deliverables
- `backend/app/services/ocr.py`:
  - `PaddleOCR` loaded once per worker process via `ModelRegistry`; automatic fallback to `pytesseract` when PaddleOCR is unavailable or errors.
  - Confidence normalization to `[0.0, 1.0]`, filtering `< 0.65`, text cleanup, bounding box serialization.
- `backend/app/services/fusion.py`:
  - `build_fused_chunks(segments, slides, window_sec=75, overlap_sec=15)`: boundary-aligned sliding windows carrying forward the active slide displayed prior to `window_start`, outputting speaker metadata, `slide_frame_ids`, and canonical `fused_text`.
- `backend/app/services/llm.py`:
  - Provider-agnostic client supporting `LLM_PROVIDER=gemini|openai|ollama` for:
    1. Batched 768-dim dense embeddings (`output_dimensionality=768` / `dimensions=768` / `nomic-embed-text`).
    2. Structured JSON synthesis validated against Pydantic v2 `JobSummaryOutput` (`executive_summary`, `chapters`, `action_items`), with map-reduce chunking when total text exceeds context budget.
- Wire `ocr_slides`, `fuse_chunks`, and `synthesize_and_index` tasks in `backend/app/workers/tasks.py`.

### Verification Gate
1. Unit tests for OCR confidence filtering (`<0.65` dropped, `>=0.65` kept) + Tesseract fallback on synthetic slide image with rendered text.
2. Unit tests for temporal fusion verifying sliding window overlap, speaker metadata aggregation, and active-slide carry-forward across windows.
3. Unit tests for Pydantic `JobSummaryOutput` validation + map-reduce fallback + mocked/live embedding persistence into `knowledge_chunks.embedding` (`VECTOR(768)`).
4. Full end-to-end pipeline run on a sample video (MP4 with speech + slides) reaching `status = COMPLETED` with populated `transcript_segments`, `slide_frames.ocr_text`, `knowledge_chunks.embedding`, and `media_jobs.summary_json`.

---

## Slice 6: Hybrid Search API + Next.js 15 Interactive Screening Workspace
**Goal:** Deliver hybrid `pgvector` + `tsvector` search (with optional RAG Q&A) and the complete Archival Broadcast Next.js frontend synchronized to the backend.

### Deliverables
- `backend/app/services/search.py` & `backend/app/api/search.py`:
  - `POST /api/v1/search`: hybrid cosine (`<=>`) + PostgreSQL `ts_rank_cd(search_tsv, websearch_to_tsquery(...))` merged with Reciprocal Rank Fusion (`k=60`, `0.6*vec + 0.4*fts`), returning timestamped snippets, active slide frame URL, speakers, match type, and optional grounded RAG Q&A answer with `[MM:SS]` citations.
- `frontend/` (Next.js 15 App Router, TypeScript, Tailwind CSS) strictly following the Section 7 Design Thesis in `SPEC.md`:
  - Warm archival paper (`#F6F4EE`) + obsidian screening monitor (`#111315`) + broadcast vermilion cue (`#D94E28`) + `Newsreader` / `Plus Jakarta Sans` / `JetBrains Mono`.
  - **Home / Archive (`/`):** Drag-and-drop `UploadDropzone`, live SSE `PipelineTracker` (`Extracting Audio` -> `Diarizing` -> `Slide OCR` -> `Indexing`), and indexed recordings archive with cross-recording search.
  - **Screening Workspace (`/jobs/[id]`):**
    - `MediaMonitor`: HTML5 `<video>` (16:9) or audio deck for audio-only files, Range-seeking enabled.
    - `TimecodeStrip` (Signature): 3-lane interactive scrubber displaying speaker turn bands, slide-change notches with thumbnail/OCR hover, and vermilion search heat pins.
    - `SlideFilmstrip`: horizontal keyframe rail synced to playhead, click-to-seek, toggleable OCR text + confidence overlay.
    - `TranscriptPanel`: clickable, speaker-color-coded transcript with live active-line highlight, auto-scroll toggle, and speaker filter pills.
    - `SummaryDossier`: executive summary, clickable timestamped chapter breakdown, and owner-attributed action items.
    - `SearchBar`: semantic Q&A & hybrid search jumping directly to the exact spoken/slide timestamp and lighting up pins on the `TimecodeStrip`.
- Wire `frontend` into `docker-compose.yml`.

### Verification Gate
1. `pytest backend/tests/test_search.py` verifies hybrid RRF ranking (semantic-only match, exact keyword match, combined match, `job_id` filter).
2. `npm run build` and TypeScript type-check (`tsc --noEmit`) pass with zero errors.
3. End-to-end verification in browser (desktop & mobile viewports): upload recording -> watch live SSE progress -> open workspace -> click transcript line, slide thumbnail, chapter cue, action item, and search result -> verify player seeks accurately; run frontend visual critique against `SPEC.md` Section 7 thesis and fix any spacing/contrast/overflow defects.
