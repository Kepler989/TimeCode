from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import app.models.job  # noqa: F401
from app.db.base import Base
from app.db.session import get_async_session, normalize_db_url
from app.main import create_app
from app.workers.celery_app import ModelRegistry, celery_app


def test_normalize_neon_pooler_url_for_asyncpg() -> None:
    raw = (
        "postgresql://user:pass@ep-demo-pooler.us-east-2.aws.neon.tech/neondb"
        "?sslmode=require&channel_binding=require"
    )
    url, connect_args = normalize_db_url(raw, "asyncpg", pooled=True)
    assert url == "postgresql+asyncpg://user:pass@ep-demo-pooler.us-east-2.aws.neon.tech/neondb"
    assert connect_args == {"ssl": "require", "statement_cache_size": 0}


def test_normalize_postgres_scheme_for_alembic_direct() -> None:
    raw = "postgres://user:pass@ep-demo.us-east-2.aws.neon.tech/neondb?sslmode=require"
    url, connect_args = normalize_db_url(raw, "psycopg", pooled=False)
    assert url == "postgresql+psycopg://user:pass@ep-demo.us-east-2.aws.neon.tech/neondb?sslmode=require"
    assert connect_args == {}


def test_normalize_local_url_for_sync_worker() -> None:
    raw = "postgresql://postgres:postgres@localhost:5432/speech_recog"
    url, connect_args = normalize_db_url(raw, "psycopg", pooled=True)
    assert url == "postgresql+psycopg://postgres:postgres@localhost:5432/speech_recog"
    assert connect_args == {"prepare_threshold": None}


def test_normalize_rejects_invalid_scheme() -> None:
    with pytest.raises(ValueError, match="Unsupported database URL scheme"):
        normalize_db_url("sqlite:///test.db", "asyncpg")


def test_orm_schema_matches_canonical_sql() -> None:
    tables = Base.metadata.tables
    assert set(tables.keys()) == {
        "media_jobs",
        "transcript_segments",
        "slide_keyframes",
        "knowledge_chunks",
    }

    assert set(tables["media_jobs"].columns.keys()) == {
        "id",
        "title",
        "file_path",
        "duration_seconds",
        "status",
        "progress_pct",
        "summary_json",
        "error_log",
        "created_at",
        "updated_at",
    }
    assert set(tables["transcript_segments"].columns.keys()) == {
        "id",
        "job_id",
        "speaker_label",
        "start_time",
        "end_time",
        "text",
    }
    assert set(tables["slide_keyframes"].columns.keys()) == {
        "id",
        "job_id",
        "timestamp",
        "image_path",
        "phash",
        "ocr_text",
        "ocr_confidence",
    }
    assert set(tables["knowledge_chunks"].columns.keys()) == {
        "id",
        "job_id",
        "start_time",
        "end_time",
        "speakers",
        "content",
        "embedding",
        "fts_vector",
    }

    index_names = {idx.name for t in tables.values() for idx in t.indexes}
    assert {
        "idx_transcript_job_time",
        "idx_slides_job_time",
        "idx_chunks_embedding_hnsw",
        "idx_chunks_fts_gin",
    }.issubset(index_names)


def test_celery_reliability_and_lazy_registry() -> None:
    assert celery_app.conf.worker_prefetch_multiplier == 1
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.task_reject_on_worker_lost is True

    calls = 0

    def fake_loader() -> object:
        nonlocal calls
        calls += 1
        return {"loaded": calls}

    registry = ModelRegistry()
    first = registry.get_or_load("whisper", fake_loader)
    second = registry.get_or_load("whisper", fake_loader)
    assert first is second
    assert calls == 1


def test_health_ok_and_degraded() -> None:
    app = create_app()

    fake_session = AsyncMock()
    ext_result = MagicMock()
    ext_result.scalar_one_or_none.return_value = 1
    fake_session.execute.side_effect = [MagicMock(), ext_result]

    async def override_session():
        yield fake_session

    app.dependency_overrides[get_async_session] = override_session

    fake_redis = AsyncMock()
    fake_redis.ping.return_value = True

    with patch("app.api.health.aioredis.from_url", return_value=fake_redis):
        client = TestClient(app)
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {
            "status": "ok",
            "database": "ok",
            "pgvector": "ok",
            "redis": "ok",
            "detail": None,
        }

    # Degraded when Redis fails
    fake_session.execute.side_effect = [MagicMock(), ext_result]
    failing_redis = AsyncMock()
    failing_redis.ping.side_effect = ConnectionError("refused")

    with patch("app.api.health.aioredis.from_url", return_value=failing_redis):
        client = TestClient(app)
        resp = client.get("/health")
        assert resp.status_code == 503
        body = resp.json()
        assert body["status"] == "degraded"
        assert body["database"] == "ok"
        assert body["pgvector"] == "ok"
        assert body["redis"] == "error"
