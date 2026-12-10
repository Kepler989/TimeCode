import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app.db.session import get_async_session
from app.main import create_app
from app.services.search import format_pgvector_literal


def test_format_pgvector_literal() -> None:
    assert format_pgvector_literal([0.5, -1.25, 0.0]) == "[0.500000,-1.250000,0.000000]"


def test_hybrid_search_endpoint_and_rag_answer() -> None:
    app = create_app()
    job_id = uuid.uuid4()

    row = {
        "chunk_id": 42,
        "job_id": job_id,
        "job_title": "Database Architecture Review",
        "start_time": 124.5,
        "end_time": 199.5,
        "speakers": ["SPEAKER_00", "SPEAKER_01"],
        "content": "[02:04 - 03:19]\nSPEAKER_00: HNSW index beats IVFFlat on recall.",
        "snippet": "SPEAKER_00: <mark>HNSW</mark> index beats IVFFlat on recall.",
        "score": 0.016393,
        "match_type": "hybrid",
        "slide_id": 9,
    }

    fake_result = MagicMock()
    fake_result.mappings.return_value.all.return_value = [row]

    fake_session = AsyncMock()
    fake_session.execute.return_value = fake_result

    async def override_session():
        yield fake_session

    app.dependency_overrides[get_async_session] = override_session

    with (
        patch("app.services.search.embed_texts", return_value=[[0.1] * 768]),
        patch(
            "app.services.search.answer_question",
            return_value="SPEAKER_00 explained HNSW beats IVFFlat on recall [02:04].",
        ),
    ):
        client = TestClient(app)
        resp = client.post(
            "/api/v1/search",
            json={
                "query": "HNSW recall vs IVFFlat",
                "job_id": str(job_id),
                "limit": 5,
                "include_answer": True,
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "hybrid"
    assert "[02:04]" in body["answer"]
    assert len(body["hits"]) == 1
    assert body["hits"][0]["match_type"] == "hybrid"
    assert body["hits"][0]["slide_image_url"] == f"/api/v1/jobs/{job_id}/slides/9/image"
    # Verify parameterized SQL used CAST(... AS vector) and job_id binding
    sql_arg, params_arg = fake_session.execute.call_args.args
    assert "embedding <=> CAST(:q_vec AS vector)" in str(sql_arg)
    assert "websearch_to_tsquery('english', :q)" in str(sql_arg)
    assert params_arg["job_id"] == str(job_id)


def test_search_falls_back_to_fts_when_embeddings_unconfigured() -> None:
    app = create_app()
    job_id = uuid.uuid4()
    row = {
        "chunk_id": 11,
        "job_id": job_id,
        "job_title": "Lecture 2",
        "start_time": 10.0,
        "end_time": 85.0,
        "speakers": ["SPEAKER_00"],
        "content": "SPEAKER_00: PostgreSQL tsvector full text search.",
        "snippet": "PostgreSQL <mark>tsvector</mark> full text search.",
        "score": 0.42,
        "match_type": "keyword",
        "slide_id": None,
    }

    fake_result = MagicMock()
    fake_result.mappings.return_value.all.return_value = [row]
    fake_session = AsyncMock()
    fake_session.execute.return_value = fake_result

    async def override_session() -> Any:
        yield fake_session

    app.dependency_overrides[get_async_session] = override_session

    with patch("app.services.search.embed_texts", side_effect=RuntimeError("no key")):
        client = TestClient(app)
        resp = client.post("/api/v1/search", json={"query": "tsvector"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "keyword_only"
    assert body["hits"][0]["match_type"] == "keyword"
    assert body["hits"][0]["slide_image_url"] is None
