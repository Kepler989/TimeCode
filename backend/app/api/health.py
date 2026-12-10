import logging
from typing import Annotated

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_async_session
from app.models.schemas import HealthResponse

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health_check(
    response: Response,
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> HealthResponse:
    db_status = "error"
    vector_status = "error"
    redis_status = "error"
    errors: list[str] = []

    try:
        await session.execute(text("SELECT 1"))
        db_status = "ok"
        ext = await session.execute(
            text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        )
        if ext.scalar_one_or_none() == 1:
            vector_status = "ok"
        else:
            errors.append("pgvector extension not enabled")
    except Exception as exc:
        logger.exception("Database health check failed")
        errors.append(f"db: {type(exc).__name__}")

    redis_client = aioredis.from_url(
        get_settings().redis_url,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    try:
        if await redis_client.ping():
            redis_status = "ok"
    except Exception as exc:
        logger.exception("Redis health check failed")
        errors.append(f"redis: {type(exc).__name__}")
    finally:
        await redis_client.aclose()

    healthy = db_status == "ok" and vector_status == "ok" and redis_status == "ok"
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(
        status="ok" if healthy else "degraded",
        database=db_status,
        pgvector=vector_status,
        redis=redis_status,
        detail="; ".join(errors) if errors else None,
    )
