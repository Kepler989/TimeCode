import asyncio
import logging
import uuid
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.schemas import SearchHit, SearchResponse
from app.services.llm import answer_question, embed_texts

logger = logging.getLogger(__name__)

_RRF_K = 60.0
_VECTOR_WEIGHT = 0.6
_FTS_WEIGHT = 0.4

_HYBRID_SQL = text(
    """
    WITH vec_ranked AS (
        SELECT
            id,
            ROW_NUMBER() OVER (ORDER BY embedding <=> CAST(:q_vec AS vector)) AS vec_rank
        FROM knowledge_chunks
        WHERE embedding IS NOT NULL
          AND (CAST(:job_id AS uuid) IS NULL OR job_id = CAST(:job_id AS uuid))
        ORDER BY embedding <=> CAST(:q_vec AS vector)
        LIMIT :pool_limit
    ),
    fts_ranked AS (
        SELECT
            id,
            ROW_NUMBER() OVER (
                ORDER BY ts_rank_cd(fts_vector, websearch_to_tsquery('english', :q)) DESC
            ) AS fts_rank
        FROM knowledge_chunks
        WHERE fts_vector @@ websearch_to_tsquery('english', :q)
          AND (CAST(:job_id AS uuid) IS NULL OR job_id = CAST(:job_id AS uuid))
        ORDER BY ts_rank_cd(fts_vector, websearch_to_tsquery('english', :q)) DESC
        LIMIT :pool_limit
    ),
    combined AS (
        SELECT
            COALESCE(v.id, f.id) AS chunk_id,
            (
                COALESCE(:w_vec / (:rrf_k + v.vec_rank), 0.0)
                + COALESCE(:w_fts / (:rrf_k + f.fts_rank), 0.0)
            ) AS rrf_score,
            CASE
                WHEN v.id IS NOT NULL AND f.id IS NOT NULL THEN 'hybrid'
                WHEN v.id IS NOT NULL THEN 'semantic'
                ELSE 'keyword'
            END AS match_type
        FROM vec_ranked v
        FULL OUTER JOIN fts_ranked f ON v.id = f.id
    )
    SELECT
        kc.id AS chunk_id,
        kc.job_id AS job_id,
        mj.title AS job_title,
        kc.start_time AS start_time,
        kc.end_time AS end_time,
        COALESCE(kc.speakers, ARRAY[]::text[]) AS speakers,
        kc.content AS content,
        ts_headline(
            'english',
            kc.content,
            websearch_to_tsquery('english', :q),
            'MaxFragments=2, MaxWords=28, MinWords=8, StartSel=<mark>, StopSel=</mark>'
        ) AS snippet,
        c.rrf_score AS score,
        c.match_type AS match_type,
        sk.id AS slide_id
    FROM combined c
    JOIN knowledge_chunks kc ON kc.id = c.chunk_id
    JOIN media_jobs mj ON mj.id = kc.job_id
    LEFT JOIN LATERAL (
        SELECT id
        FROM slide_keyframes
        WHERE job_id = kc.job_id AND timestamp <= kc.end_time
        ORDER BY timestamp DESC
        LIMIT 1
    ) sk ON TRUE
    ORDER BY c.rrf_score DESC
    LIMIT :limit
    """
)

_FTS_ONLY_SQL = text(
    """
    SELECT
        kc.id AS chunk_id,
        kc.job_id AS job_id,
        mj.title AS job_title,
        kc.start_time AS start_time,
        kc.end_time AS end_time,
        COALESCE(kc.speakers, ARRAY[]::text[]) AS speakers,
        kc.content AS content,
        ts_headline(
            'english',
            kc.content,
            websearch_to_tsquery('english', :q),
            'MaxFragments=2, MaxWords=28, MinWords=8, StartSel=<mark>, StopSel=</mark>'
        ) AS snippet,
        ts_rank_cd(kc.fts_vector, websearch_to_tsquery('english', :q)) AS score,
        'keyword' AS match_type,
        sk.id AS slide_id
    FROM knowledge_chunks kc
    JOIN media_jobs mj ON mj.id = kc.job_id
    LEFT JOIN LATERAL (
        SELECT id
        FROM slide_keyframes
        WHERE job_id = kc.job_id AND timestamp <= kc.end_time
        ORDER BY timestamp DESC
        LIMIT 1
    ) sk ON TRUE
    WHERE kc.fts_vector @@ websearch_to_tsquery('english', :q)
      AND (CAST(:job_id AS uuid) IS NULL OR kc.job_id = CAST(:job_id AS uuid))
    ORDER BY score DESC
    LIMIT :limit
    """
)


def format_pgvector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{float(v):.6f}" for v in vec) + "]"


async def hybrid_search(
    session: AsyncSession,
    *,
    query: str,
    job_id: uuid.UUID | None = None,
    limit: int = 10,
    include_answer: bool = False,
) -> SearchResponse:
    """Execute pgvector cosine + PostgreSQL tsvector RRF hybrid search (with FTS fallback)."""
    clean_query = query.strip()
    settings = get_settings()

    query_vector: list[float] | None = None
    try:
        vectors = await asyncio.to_thread(embed_texts, [clean_query], settings=settings)
        query_vector = vectors[0] if vectors else None
    except Exception:
        logger.warning(
            "Embedding generation unavailable for search; falling back to PostgreSQL FTS",
            exc_info=True,
        )

    mode: Literal["hybrid", "keyword_only"]
    if query_vector is not None:
        mode = "hybrid"
        result = await session.execute(
            _HYBRID_SQL,
            {
                "q": clean_query,
                "q_vec": format_pgvector_literal(query_vector),
                "job_id": str(job_id) if job_id else None,
                "pool_limit": max(30, limit * 3),
                "w_vec": _VECTOR_WEIGHT,
                "w_fts": _FTS_WEIGHT,
                "rrf_k": _RRF_K,
                "limit": limit,
            },
        )
    else:
        mode = "keyword_only"
        result = await session.execute(
            _FTS_ONLY_SQL,
            {
                "q": clean_query,
                "job_id": str(job_id) if job_id else None,
                "limit": limit,
            },
        )

    hits: list[SearchHit] = []
    for row in result.mappings().all():
        slide_id = row.get("slide_id")
        row_job_id = row["job_id"]
        slide_url = (
            f"/api/v1/jobs/{row_job_id}/slides/{slide_id}/image"
            if slide_id is not None
            else None
        )
        hits.append(
            SearchHit(
                chunk_id=int(row["chunk_id"]),
                job_id=row_job_id,
                job_title=str(row["job_title"]),
                start_time=float(row["start_time"]),
                end_time=float(row["end_time"]),
                speakers=list(row["speakers"] or []),
                content=str(row["content"]),
                snippet=str(row["snippet"] or row["content"][:220]),
                score=round(float(row["score"] or 0.0), 6),
                match_type=row["match_type"],
                slide_image_url=slide_url,
            )
        )

    rag_answer: str | None = None
    if include_answer and hits:
        snippets = [(h.start_time, h.end_time, h.content) for h in hits[:5]]
        try:
            rag_answer = await asyncio.to_thread(
                answer_question, clean_query, snippets, settings=settings
            )
        except Exception:
            logger.warning("RAG Q&A synthesis failed; returning search hits only", exc_info=True)

    return SearchResponse(
        query=clean_query,
        mode=mode,
        answer=rag_answer,
        hits=hits,
    )
