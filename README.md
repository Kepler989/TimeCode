# Timecode Archive — Multimodal Meeting & Lecture Intelligence Pipeline

Ingests raw video/audio (`MP4`, `MKV`, `MP3`, `WAV`) and transforms recordings into a searchable, timestamp-synced knowledge base with speaker diarization (`faster-whisper` + `pyannote.audio`), deduplicated slide OCR (`FFmpeg` + `pHash` + `PaddleOCR` / `Tesseract`), structured summaries & action items, and hybrid semantic + full-text RAG search (`pgvector` HNSW + PostgreSQL `tsvector`).

## $0 / Month Free-Tier Stack
- **Database:** [Neon](https://neon.tech) Serverless PostgreSQL Free Tier (`pgvector` + `pgcrypto` included) — or local Docker `pgvector/pgvector:pg16`.
- **Queue & SSE Broker:** Local Docker Redis (`redis:7-alpine`).
- **Storage:** Local Docker volume (`STORAGE_BACKEND=local`, default). Optional Cloudflare R2 Free Tier (`STORAGE_BACKEND=s3`).
- **ASR, Diarization & OCR:** Runs locally on CPU (`faster-whisper` `int8`, `pyannote/speaker-diarization-3.1` with a free Hugging Face token, `PaddleOCR` + `Tesseract`).
- **Embeddings & LLM Synthesis:**
  - **Option A (Free Cloud API):** Google AI Studio **Gemini Free Tier** (`LLM_PROVIDER=gemini`, `LLM_MODEL=gemini-2.0-flash`, `EMBEDDING_MODEL=gemini-embedding-001` at 768 dims).
  - **Option B (100% Local Offline):** **Ollama** (`LLM_PROVIDER=ollama`, `LLM_MODEL=llama3.2:3b`, `EMBEDDING_MODEL=nomic-embed-text` at 768 dims).

## Quickstart

1. **Configure environment:**
   ```bash
   cp .env.example .env
   ```
   Fill in:
   - `DATABASE_URL` (Neon `-pooler` URL) and `DATABASE_URL_DIRECT` (Neon direct URL) — or omit and run with `--profile local-db`.
   - `HF_TOKEN` (free Hugging Face token after accepting `pyannote/speaker-diarization-3.1` terms — or set `ALLOW_NO_DIARIZATION=true` for single-speaker local testing).
   - `LLM_API_KEY` (free Google AI Studio key) — or set `LLM_PROVIDER=ollama`.

2. **Run database migrations (against Neon direct URL or local DB):**
   ```bash
   cd backend
   alembic upgrade head
   ```

3. **Start the full stack:**
   ```bash
   # With Neon PostgreSQL (set INSTALL_ML=true in .env for full Whisper/Pyannote/PaddleOCR worker):
   docker compose up --build

   # Or 100% local including pgvector Postgres:
   docker compose --profile local-db up --build
   ```

   - Frontend Screening Workspace: `http://localhost:3000`
   - FastAPI & OpenAPI Docs: `http://localhost:8000/docs`
   - Health Check: `http://localhost:8000/health`
   - Celery Flower Monitor: `http://localhost:5555`

## Running Verification Suites
```bash
# Backend (ruff + pytest across Slices 1-6)
backend/.venv/bin/ruff check backend/app backend/alembic backend/tests
backend/.venv/bin/pytest backend/tests -v

# Frontend (TypeScript + Next.js production build)
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

See [SPEC.md](SPEC.md) for architecture, API contract, and frontend design specification, and [implementation_plan.md](implementation_plan.md) for the vertical-slice breakdown.
