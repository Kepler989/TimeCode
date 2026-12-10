"""Initial schema: extensions, media_jobs, transcript_segments, slide_keyframes, knowledge_chunks

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-10 00:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Enable required extensions
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    # 2. Job tracking table (drives SSE status updates)
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS media_jobs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            title TEXT NOT NULL,
            file_path TEXT NOT NULL,
            duration_seconds FLOAT,
            status VARCHAR(32) NOT NULL DEFAULT 'PENDING',
            progress_pct INT DEFAULT 0,
            summary_json JSONB,
            error_log TEXT,
            created_at TIMESTAMPTZ DEFAULT NOW(),
            updated_at TIMESTAMPTZ DEFAULT NOW()
        )
        """
    )

    # 3. Diarized transcript segments
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS transcript_segments (
            id BIGSERIAL PRIMARY KEY,
            job_id UUID NOT NULL REFERENCES media_jobs(id) ON DELETE CASCADE,
            speaker_label VARCHAR(64) NOT NULL,
            start_time FLOAT NOT NULL,
            end_time FLOAT NOT NULL,
            text TEXT NOT NULL
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_transcript_job_time
            ON transcript_segments(job_id, start_time)
        """
    )

    # 4. Extracted keyframes & OCR text
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS slide_keyframes (
            id BIGSERIAL PRIMARY KEY,
            job_id UUID NOT NULL REFERENCES media_jobs(id) ON DELETE CASCADE,
            timestamp FLOAT NOT NULL,
            image_path TEXT NOT NULL,
            phash VARCHAR(64),
            ocr_text TEXT,
            ocr_confidence FLOAT
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_slides_job_time
            ON slide_keyframes(job_id, timestamp)
        """
    )

    # 5. Fused multimodal chunks for Hybrid RAG Search
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_chunks (
            id BIGSERIAL PRIMARY KEY,
            job_id UUID NOT NULL REFERENCES media_jobs(id) ON DELETE CASCADE,
            start_time FLOAT NOT NULL,
            end_time FLOAT NOT NULL,
            speakers TEXT[],
            content TEXT NOT NULL,
            embedding vector(768),
            fts_vector tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED
        )
        """
    )

    # 6. HNSW Vector Index + GIN Full-Text Index
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_chunks_embedding_hnsw
            ON knowledge_chunks
            USING hnsw (embedding vector_cosine_ops)
            WITH (m = 16, ef_construction = 64)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_chunks_fts_gin
            ON knowledge_chunks
            USING gin (fts_vector)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS knowledge_chunks")
    op.execute("DROP TABLE IF EXISTS slide_keyframes")
    op.execute("DROP TABLE IF EXISTS transcript_segments")
    op.execute("DROP TABLE IF EXISTS media_jobs")
