# Technical Specification: Multimodal Meeting & Lecture Intelligence Pipeline

## 1. Overview & Goals
A decoupled, asynchronous media-intelligence platform that ingests raw video and audio recordings (`MP4`, `MKV`, `MP3`, `WAV`) and produces a searchable, timestamp-synced knowledge base combining:
- Word-level speaker-diarized transcripts (`faster-whisper` + `pyannote.audio`)
- Deduplicated keyframe slides with confidence-filtered OCR (`FFmpeg` + `imagehash` + `PaddleOCR` / `Tesseract`)
- Time-aligned multimodal fusion windows indexed for hybrid semantic + lexical search (`pgvector` HNSW + PostgreSQL `tsvector` RRF)
- Structured executive summaries, timestamped chapters, and speaker-attributed action items (configurable `Gemini` / `OpenAI` / `Ollama`)
- A synchronized Next.js 15 screening workspace with real-time SSE pipeline telemetry.

### Non-Goals (Intentional Scope Boundaries)
- No user authentication / multi-tenant RBAC in v1 (`shortcut: single-workspace mode, add auth middleware + owner_id FK before multi-user deployment`).
- No live RTMP/WebRTC streaming ingestion — batch file ingestion only.
- No custom ML model fine-tuning or training pipelines.

---

## 2. System Architecture

```mermaid
flowchart LR
    UI["Next.js 15 Frontend"] -->|"Multipart Upload / Range Media / Search"| API["FastAPI (asyncpg)"]
    API -->|"SSE /api/v1/jobs/:id/stream"| UI
    API -->|"Write job + Read results"| DB[("Neon PostgreSQL + pgvector")]
    API -->|"Store raw media"| Store[("Local Volume / S3")]
    API -->|"Dispatch chain+chord"| Redis[("Redis Broker + Pub/Sub")]

    Redis --> S1["Stage 1: FFmpeg Extract + pHash"]
    S1 --> S2A["Stage 2A: faster-whisper + pyannote"]
    S1 --> S2B["Stage 2B: PaddleOCR / Tesseract"]
    S2A --> S3["Stage 3: Temporal Fusion"]
    S2B --> S3
    S3 --> S4["Stage 4: Embeddings + LLM Synthesis"]

    S1 & S2A & S2B & S3 & S4 -->|"Atomic state + artifacts"| DB
    S1 & S2A & S2B & S3 & S4 -->|"Progress events"| Redis
    S1 & S2A & S2B -->|"Read/Write WAV & slides"| Store
```

### Celery DAG Topology
Dispatched atomically after upload commits `media_jobs` (`status = PENDING`):

```python
chain(
    extract_media.si(job_id),
    chord(
        header=[
            transcribe_and_diarize.si(job_id),
            ocr_slides.si(job_id),
        ],
        body=fuse_chunks.si(job_id),
    ),
    synthesize_and_index.si(job_id),
).on_error(handle_pipeline_error.s(job_id=job_id))
```

- **Immutable signatures (`.si(job_id)`):** Tasks read inputs from Neon Postgres and shared storage by `job_id`, avoiding large Redis payloads and keeping every stage independently replayable.
- **Audio-only recordings (`MP3`, `WAV`):** Stage 1 detects no video stream via `ffprobe`, extracts 16kHz mono WAV, records 0 slide frames, and Stage 2B marks `ocr: "skipped"` immediately so the chord completes without error.
- **Reliability settings:** `task_acks_late=True`, `task_reject_on_worker_lost=True`, `worker_prefetch_multiplier=1`, `result_expires=86400`, explicit retry policies on transient external calls (LLM/embeddings/S3) with exponential backoff.

---

## 3. Memory & Worker Safety (No-OOM Design)
- **Fork-safe lazy model registry:** ML models (`faster-whisper`, `pyannote.audio`, `PaddleOCR`) are **never** instantiated at module import time (unsafe across `fork()`) and **never** loaded per task.
- A Celery `worker_process_init` signal initializes a per-process `ModelRegistry` singleton inside each worker child process (and optionally preloads models matching `WORKER_PRELOAD_MODELS`, e.g., `whisper,pyannote,ocr`, or loads each model once on first task execution in that child process when `WORKER_PRELOAD_MODELS` is empty). `worker_process_shutdown` releases handles cleanly.
- **Concurrency & limits:** Default Docker worker runs `--concurrency=1 --max-tasks-per-child=50` (configurable via `CELERY_CONCURRENCY`) with Docker memory reservations/limits so Whisper + Pyannote never double-allocate RAM across processes. Scaling horizontally later requires only starting role-specific workers (`-Q media,asr`, `-Q ocr`, `-Q synthesis`) using existing task routes.

---

## 4. Database Schema (Neon PostgreSQL + `pgvector`)

### Connection Strategy
- **FastAPI (async):** `DATABASE_URL` (Neon `-pooler` endpoint) via `sqlalchemy.ext.asyncio` + `asyncpg`, `pool_pre_ping=True`, `connect_args={"statement_cache_size": 0, "ssl": "require"}` (prevents PgBouncer transaction-pooling prepared-statement collisions).
- **Celery Workers (sync):** `DATABASE_URL` (Neon `-pooler` endpoint) via `sqlalchemy` sync + `psycopg` (v3) with `pool_pre_ping=True`, `prepare_threshold=None`.
- **Alembic Migrations:** `DATABASE_URL_DIRECT` (Neon direct non-pooled endpoint) so `CREATE EXTENSION vector` and HNSW index creation bypass PgBouncer limits.

### Tables (Canonical Schema)

All tables match the exact SQL DDL in `backend/alembic/versions/0001_initial_schema.py` (enabling `vector` and `pgcrypto` extensions).

#### 1. `media_jobs`
| Column | Type | Notes |
|---|---|---|
| `id` | `UUID` PK | `DEFAULT gen_random_uuid()` |
| `title` | `TEXT` NOT NULL | Sanitized recording title / filename |
| `file_path` | `TEXT` NOT NULL | Storage key (local volume or S3); derived artifacts live under `jobs/{id}/audio.wav` & `jobs/{id}/slides/` |
| `duration_seconds` | `DOUBLE PRECISION` NULL | Populated in Stage 1 via `ffprobe` |
| `status` | `VARCHAR(32)` NOT NULL | `PENDING`, `EXTRACTING`, `TRANSCRIBING`, `OCR`, `FUSING`, `COMPLETED`, `FAILED` |
| `progress_pct` | `INTEGER` DEFAULT `0` | Monotonic `0..100` (`GREATEST` update) |
| `summary_json` | `JSONB` NULL | Validated `{executive_summary, chapters: [], action_items: []}` |
| `error_log` | `TEXT` NULL | Exact stage + full traceback on failure |
| `created_at` | `TIMESTAMPTZ` DEFAULT `NOW()` | |
| `updated_at` | `TIMESTAMPTZ` DEFAULT `NOW()` | Auto-updated on writes |

#### 2. `transcript_segments`
| Column | Type | Notes |
|---|---|---|
| `id` | `BIGSERIAL` PK | |
| `job_id` | `UUID` FK -> `media_jobs(id)` ON DELETE CASCADE | Indexed with `start_time` (`idx_transcript_job_time`) |
| `speaker_label` | `VARCHAR(64)` NOT NULL | e.g., `SPEAKER_00`, `UNKNOWN` |
| `start_time` | `DOUBLE PRECISION` NOT NULL | Seconds |
| `end_time` | `DOUBLE PRECISION` NOT NULL | Seconds |
| `text` | `TEXT` NOT NULL | Cleaned utterance text |

#### 3. `slide_keyframes`
| Column | Type | Notes |
|---|---|---|
| `id` | `BIGSERIAL` PK | |
| `job_id` | `UUID` FK -> `media_jobs(id)` ON DELETE CASCADE | Indexed with `timestamp` (`idx_slides_job_time`) |
| `timestamp` | `DOUBLE PRECISION` NOT NULL | Exact frame timestamp (seconds) |
| `image_path` | `TEXT` NOT NULL | Storage key to extracted JPEG keyframe |
| `phash` | `VARCHAR(64)` NULL | 64-bit perceptual hash hex string |
| `ocr_text` | `TEXT` NULL | Cleaned text (blocks with conf `>= 0.65`) |
| `ocr_confidence` | `DOUBLE PRECISION` NULL | Mean confidence of kept blocks (`0.0..1.0`) |

#### 4. `knowledge_chunks`
| Column | Type | Notes |
|---|---|---|
| `id` | `BIGSERIAL` PK | |
| `job_id` | `UUID` FK -> `media_jobs(id)` ON DELETE CASCADE | |
| `start_time` | `DOUBLE PRECISION` NOT NULL | Window start (seconds) |
| `end_time` | `DOUBLE PRECISION` NOT NULL | Window end (seconds) |
| `speakers` | `TEXT[]` NULL | Distinct speakers active in window |
| `content` | `TEXT` NOT NULL | Combined transcript + slide OCR context |
| `embedding` | `VECTOR(768)` NULL | Standardized 768-dim embedding (Gemini `text-embedding-004` / OpenAI `dimensions=768` / Ollama `nomic-embed-text`) |
| `fts_vector` | `TSVECTOR` | `GENERATED ALWAYS AS (to_tsvector('english', content)) STORED` |

**Indexes:**
- `idx_transcript_job_time` on `transcript_segments(job_id, start_time)`
- `idx_slides_job_time` on `slide_keyframes(job_id, timestamp)`
- `idx_chunks_embedding_hnsw` on `knowledge_chunks USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)`
- `idx_chunks_fts_gin` on `knowledge_chunks USING gin (fts_vector)`

### Idempotency & Concurrency Contract
- Postgres `media_jobs.progress_pct` updates monotonically via `GREATEST(progress_pct, :pct)` so parallel Stage 2A & 2B never regress progress; granular per-stage status (`extract`, `asr`, `ocr`, `fuse`, `index`) is tracked atomically in a Redis hash (`job_stages:{job_id}`) and streamed over SSE.
- Stage writers (`transcript_segments`, `slide_keyframes`, `knowledge_chunks`) replace rows for `job_id` inside a single DB transaction (`DELETE WHERE job_id = :id` + bulk insert) so retries never produce duplicate rows.

---

## 5. Processing Pipeline Details

### Stage 1: Media Normalization & Keyframe Extraction
1. Probe input with `ffprobe` -> validate duration and stream presence (`video` / `audio`).
2. Extract 16kHz mono 16-bit PCM WAV (`-vn -ac 1 -ar 16000 -c:a pcm_s16le`).
3. If video stream exists:
   - Run FFmpeg scene detection capturing the opening frame + scene cuts (`select='eq(n,0)+gt(scene,0.3)'`, `vsync=vfr`, `showinfo`).
   - Parse exact `pts_time` from `showinfo` stderr lines paired 1:1 with extracted JPEG frames.
   - Compute 64-bit `imagehash.phash` per frame; drop any frame whose Hamming distance to any previously accepted frame is `<= PHASH_THRESHOLD` (default `6`).
   - Persist surviving keyframes to storage and insert `slide_keyframes`.

### Stage 2A: Speech-to-Text + Speaker Diarization (Parallel)
1. Transcribe 16kHz WAV using `faster-whisper` (`word_timestamps=True`, `vad_filter=True`, configurable `WHISPER_MODEL`, `WHISPER_DEVICE`, `WHISPER_COMPUTE_TYPE`).
2. Run `pyannote/speaker-diarization-3.1` using `HF_TOKEN` to get speaker intervals `(start, end, speaker)`.
   - Dev escape hatch: only if `ALLOW_NO_DIARIZATION=true` and `HF_TOKEN` is blank, emit a single `SPEAKER_00` span and log a warning. Default `false` (fails loudly with actionable message).
3. **Word-to-Speaker Alignment (`O(W + T)` two-pointer scan):**
   - For each word `[w_start, w_end]`, assign the speaker with maximum positive temporal overlap `max(0, min(w_end, t_end) - max(w_start, t_start))`.
   - If overlap is `0`, assign nearest turn within `0.5s` tolerance; otherwise `UNKNOWN`.
   - Group consecutive same-speaker words into segments (splitting on speaker change, silence gap `> 1.5s`, or segment length `> 30s`).

### Stage 2B: Slide OCR (Parallel)
1. Load all `slide_keyframes` for `job_id`. If empty (audio-only), mark `ocr = "skipped"` and return.
2. Run `PaddleOCR(use_angle_cls=True, lang='en', show_log=False)`. On unavailable/runtime error, fall back to `pytesseract.image_to_data(..., output_type=Output.DICT)`.
3. Normalize confidence to `[0.0, 1.0]`, discard blocks with `conf < 0.65` and empty/single-punctuation noise.
4. Persist cleaned `ocr_text` and mean `ocr_confidence` back to `slide_keyframes`.

### Stage 3: Temporal Fusion & Chunking (Celery Callback)
1. Build time-aligned sliding windows targeting `CHUNK_WINDOW_SECONDS=75` (within 60–90s) with `CHUNK_OVERLAP_SECONDS=15`, snapping start/end to transcript segment boundaries so sentences aren't cut mid-thought.
2. For each window `[start, end]`, attach:
   - All `transcript_segments` overlapping the window (preserving `speaker_label`).
   - All `slide_keyframes` with timestamp in `[start, end]` **plus** the latest keyframe at or before `start` (represents the slide currently displayed on screen while speaking).
3. Format canonical `content` combining timecode header, active slide OCR text, and speaker-prefixed utterances. Store rows in `knowledge_chunks`.

### Stage 4: Synthesis & Vector Indexing
1. **Embeddings:** Batch-embed `content` across all chunks using `LLM_PROVIDER` (`gemini` | `openai` | `ollama`) into 768-dim vectors; persist into `knowledge_chunks.embedding`.
2. **Structured Synthesis:** Prompt the configured LLM with strict JSON schema output validated by Pydantic v2 (`JobSummaryOutput`):
   ```json
   {
     "executive_summary": "Concise 2-4 sentence overview...",
     "chapters": [
       {"title": "...", "start_time": 0.0, "end_time": 185.4, "summary": "..."}
     ],
     "action_items": [
       {"task": "...", "assignee": "SPEAKER_01", "timestamp": 412.5}
     ]
   }
   ```
   - For recordings whose fused transcript exceeds the single-pass budget (~12k tokens), automatically perform a two-step map-reduce summarization before generating the final structured JSON.
3. Mark job `status = COMPLETED`, `progress_pct = 100`, publish final SSE event.

---

## 6. REST & SSE API Contract (`/api/v1`)

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | App + Neon DB + Redis connectivity check (`200` / `503`) |
| `POST` | `/api/v1/jobs` | Streamed multipart file upload (`MP4`, `MKV`, `MP3`, `WAV`; validated extension, MIME, max size `MAX_UPLOAD_MB`). Creates `media_jobs` (`PENDING`), dispatches Celery workflow, returns `201` with `JobResponse`. |
| `GET` | `/api/v1/jobs` | List jobs ordered by `created_at DESC` (pagination `limit`, `offset`). |
| `GET` | `/api/v1/jobs/{job_id}` | Full job details: metadata, status, `progress_pct`, `summary_json`, `error_log`. |
| `GET` | `/api/v1/jobs/{job_id}/stream` | `text/event-stream` SSE. Sends immediate DB snapshot + Redis stage map, then streams Redis pub/sub updates (`job_events:{job_id}`) with 15s keepalive comments until `COMPLETED` or `FAILED`. |
| `GET` | `/api/v1/jobs/{job_id}/transcript` | Ordered `transcript_segments` (optional `?speaker=SPEAKER_00`). |
| `GET` | `/api/v1/jobs/{job_id}/slides` | Ordered `slide_keyframes` with image URLs, timestamps, `ocr_text`, `ocr_confidence`. |
| `GET` | `/api/v1/jobs/{job_id}/media` | Serves original video/audio with HTTP `206 Partial Content` Range support (or 307 redirect to S3 presigned URL). |
| `GET` | `/api/v1/jobs/{job_id}/slides/{frame_id}/image` | Serves extracted slide JPEG (or 307 redirect to S3 presigned URL). |
| `POST` | `/api/v1/search` | Hybrid search (`query`, optional `job_id`, `limit=10`, optional `include_answer=false`). Runs `pgvector` cosine top-K + `fts_vector` `ts_rank_cd` top-K merged via Reciprocal Rank Fusion (`k=60`, `0.6*vec + 0.4*fts`). Optionally synthesizes a grounded RAG answer with `[MM:SS]` timestamp citations. |
| `DELETE` | `/api/v1/jobs/{job_id}` | Deletes DB records (cascades) and removes stored media + slide artifacts. |

---

## 7. Frontend Design Specification (Next.js 15 + Tailwind CSS)

### 7.1 Framing
- **Subject:** Multimodal Meeting & Lecture Intelligence Workbench — a precision editorial screening desk & timecode archive.
- **Audience:** Engineers, researchers, and students reviewing long technical meetings and lectures who need instant timecode jumps to spoken concepts and slide content.
- **Single Job:** Ingest a recording with live pipeline observability, then navigate its synchronized media, speakers, slides, summary, and semantic search results by timecode.
- **Constraints:** Supports both 16:9 video and audio-only recordings cleanly; responsive desktop and mobile layouts; keyboard-navigable with visible focus states and `prefers-reduced-motion` support.

### 7.2 Design Thesis
- **Direction:** **Archival Broadcast & Editorial Screening Room** — inspired by Steenbeck editing desks, broadcast timecode logs, and studio instruments. Warm archival paper surfaces carry dense transcripts and summaries cleanly, paired with a deep obsidian screening monitor and tabular SMPTE timecodes (`00:14:32`) that treat recorded media as citable primary source material.
- **Palette (CSS custom properties):**
  - `--surface-paper: #F6F4EE` (primary workspace canvas)
  - `--surface-card: #FDFCF9` (elevated transcript & dossier cards)
  - `--surface-monitor: #111315` (obsidian screening frame for video/audio deck & slide lightbox)
  - `--ink-primary: #17191C` (carbon body text, >14:1 contrast on paper)
  - `--ink-muted: #5E646C` (graphite metadata & timestamps)
  - `--accent-cue: #D94E28` (broadcast tally vermilion — active playhead, live SSE stage indicator, search heat pins)
  - `--border-hairline: #DEDAD0` (drafting dividers)
  - Speaker ink scale: `#1D5B79` (Prussian), `#A44A3F` (Terracotta), `#2E6F40` (Pine), `#7B4B94` (Plum), `#9A6B1F` (Ochre).
- **Typography:**
  - Display: `Newsreader` (500–600, `-0.02em` tracking) — recording titles, executive summary lead, chapter titles.
  - Body: `Plus Jakarta Sans` (400–600) — transcript prose, action items, UI controls.
  - Timecode / Telemetry: `JetBrains Mono` (`tabular-nums`) — SMPTE timestamps, speaker badges, OCR confidence badges, pipeline telemetry.
- **Selected Layout (Asymmetric Split Screening Desk):**
  Chosen over a stacked tab-only layout so the user can watch/listen and read the synced transcript simultaneously without tab-switching.
  ```text
  +------------------------------------------------------------------------+
  | ARCHIVE  |  Recording Title & Status      | [ Semantic Search / Q&A ]  |
  +-----------------------------------------+------------------------------+
  |  OBSIDIAN MEDIA MONITOR                 |  SYNCED TRANSCRIPT STREAM    |
  |  16:9 Video Player (or Audio Deck)      |  [All] [SPK_00] [SPK_01]     |
  |  [▶ 00:14:32 / 00:52:10]                |                              |
  |  [=== MULTIMODAL TIMECODE STRIP ===]    |  00:14:21  SPK_00  ...       |
  |  (Speaker lane + Slide ticks + Search)  |  00:14:32▶ SPK_01  Active... |
  +-----------------------------------------+  00:14:49  SPK_00  ...       |
  |  SLIDE FILMSTRIP (Horizontal rail)      |                              |
  |  [00:00] [02:14*] [06:40]  [OCR Toggle] |  (Or Search Results / Q&A    |
  +-----------------------------------------+   panel when query active)   |
  |  [Summary & Chapters] [Action Items]    |                              |
  |  Executive summary, clickable chapters, |                              |
  |  owner-attributed action items          |                              |
  +-----------------------------------------+------------------------------+
  ```
  Mobile (`<1024px`) collapses to a sticky compact player + segmented tabs (`Transcript`, `Slides`, `Summary`, `Search`).
- **Signature (Fails the Swap Test):**
  **The Multimodal Timecode Strip** docked directly beneath the player — a 3-lane interactive timeline plotting:
  1. Speaker turn segments (color-coded proportional bands)
  2. FFmpeg slide-change notches (hover previews slide thumbnail + OCR snippet)
  3. Vermilion search heat pins dropped at every hybrid-search hit timestamp so users can scan concept density across a recording and click any pin to seek immediately.
- **Motion:**
  Mechanical `150ms cubic-bezier(0.2, 0, 0, 1)` transitions, vermilion live-tally pulse on the active SSE pipeline stage, and smooth transcript auto-centering (disabled when user scrolls manually or `prefers-reduced-motion: reduce` is active).

---

## 8. Repository Structure

```text
speech_recog/
├── SPEC.md
├── implementation_plan.md
├── .env.example
├── docker-compose.yml
├── backend/
│   ├── Dockerfile
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── alembic/
│   │   ├── env.py
│   │   └── versions/
│   ├── app/
│   │   ├── main.py
│   │   ├── api/
│   │   │   ├── router.py
│   │   │   ├── health.py
│   │   │   ├── jobs.py
│   │   │   └── search.py
│   │   ├── core/
│   │   │   ├── config.py
│   │   │   ├── events.py          # Redis pub/sub SSE bridge
│   │   │   └── logging.py
│   │   ├── db/
│   │   │   ├── base.py
│   │   │   └── session.py         # Async (FastAPI) + Sync (Celery) Neon sessions
│   │   ├── models/
│   │   │   ├── job.py             # SQLAlchemy models (media_jobs, segments, slides, chunks)
│   │   │   └── schemas.py         # Pydantic v2 API & LLM structured output schemas
│   │   ├── services/
│   │   │   ├── storage.py         # Local volume + S3 StorageBackend protocol
│   │   │   ├── media.py           # FFmpeg audio + scene-change + pHash dedup
│   │   │   ├── asr.py             # faster-whisper + pyannote + overlap alignment
│   │   │   ├── ocr.py             # PaddleOCR + Tesseract fallback
│   │   │   ├── fusion.py          # Temporal windowing & multimodal text fusion
│   │   │   ├── llm.py             # Gemini / OpenAI / Ollama embeddings & synthesis
│   │   │   └── search.py          # Hybrid pgvector + tsvector RRF search + RAG Q&A
│   │   └── workers/
│   │       ├── celery_app.py      # Celery config + worker_process_init lazy registry
│   │       └── tasks.py           # Idempotent DAG tasks + error callback
│   └── tests/
└── frontend/
    ├── Dockerfile
    ├── package.json
    ├── next.config.ts
    ├── tailwind.config.ts
    └── src/
        ├── app/
        │   ├── layout.tsx
        │   ├── globals.css
        │   ├── page.tsx           # Upload deck + recent recordings archive
        │   └── jobs/[id]/page.tsx # Synchronized screening workspace
        ├── components/
        │   ├── UploadDropzone.tsx
        │   ├── PipelineTracker.tsx
        │   ├── MediaMonitor.tsx
        │   ├── TimecodeStrip.tsx  # Signature 3-lane multimodal scrubber
        │   ├── SlideFilmstrip.tsx
        │   ├── TranscriptPanel.tsx
        │   ├── SummaryDossier.tsx
        │   └── SearchBar.tsx
        └── lib/
            ├── api.ts
            ├── sse.ts
            └── timecode.ts
```

---

## 9. Configuration (`.env.example`)
All runtime secrets and tuning knobs are documented in `.env.example`:
- **Database:** `DATABASE_URL` (Neon `-pooler`), `DATABASE_URL_DIRECT` (Neon direct for Alembic)
- **Redis / Celery:** `REDIS_URL`, `CELERY_CONCURRENCY=1`, `WORKER_PRELOAD_MODELS=`
- **Storage:** `STORAGE_BACKEND=local|s3`, `LOCAL_STORAGE_DIR=/data/media`, `S3_BUCKET`, `S3_REGION`, `S3_ENDPOINT_URL`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `MAX_UPLOAD_MB=2048`
- **ML Models:** `WHISPER_MODEL=small`, `WHISPER_DEVICE=cpu`, `WHISPER_COMPUTE_TYPE=int8`, `HF_TOKEN`, `ALLOW_NO_DIARIZATION=false`, `SCENE_THRESHOLD=0.3`, `PHASH_THRESHOLD=6`, `OCR_MIN_CONFIDENCE=0.65`
- **LLM & Embeddings:** `LLM_PROVIDER=gemini|openai|ollama`, `LLM_API_KEY`, `LLM_MODEL`, `EMBEDDING_MODEL`, `OLLAMA_BASE_URL=http://host.docker.internal:11434`, `EMBEDDING_DIM=768`
- **Frontend / CORS:** `CORS_ORIGINS=http://localhost:3000`, `NEXT_PUBLIC_API_URL=http://localhost:8000`
