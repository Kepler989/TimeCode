from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_async_session
from app.models.schemas import SearchRequest, SearchResponse
from app.services.search import hybrid_search

router = APIRouter(prefix="/api/v1/search", tags=["search"])


@router.post("", response_model=SearchResponse)
async def search_knowledge_base(
    payload: SearchRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> SearchResponse:
    return await hybrid_search(
        session,
        query=payload.query,
        job_id=payload.job_id,
        limit=payload.limit,
        include_answer=payload.include_answer,
    )
