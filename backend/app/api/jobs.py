import logging
import re
import uuid
from pathlib import Path
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.events import (
    build_event_payload,
    clear_job_stages_async,
    get_job_stages_async,
    init_job_stages_async,
    sse_job_event_stream,
)
from app.db.session import get_async_session, get_async_session_factory
from app.models.job import JobStatus, MediaJob, SlideKeyframe, TranscriptSegment
from app.models.schemas import (
    JobListResponse,
    JobResponse,
    SlideKeyframeResponse,
    TranscriptSegmentResponse,
)
from app.services.storage import (
    EmptyFileError,
    FileTooLargeError,
    StorageBackend,
    detect_media_info,
    get_storage,
    guess_mime_type,
    job_prefix,
    job_source_key,
)
from app.workers.tasks import dispatch_pipeline

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])

_UNSAFE_TITLE_CHARS = re.compile(r"[\x00-\x1f\x7f]+")


def _clean_title(raw_title: str | None, filename: str) -> str:
    candidate = (raw_title or "").strip() or Path(filename).stem
    cleaned = _UNSAFE_TITLE_CHARS.sub(" ", candidate).strip()
    return (cleaned or "Untitled Recording")[:200]


@router.post("", response_model=JobResponse, status_code=status.HTTP_201_CREATED)
async def create_job(
    session: Annotated[AsyncSession, Depends(get_async_session)],
    storage: Annotated[StorageBackend, Depends(get_storage)],
    file: Annotated[UploadFile, File(...)],
    title: Annotated[str | None, Form()] = None,
) -> MediaJob:
    filename = file.filename or ""
    try:
        ext, _, _ = detect_media_info(filename)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    job_id = uuid.uuid4()
    storage_key = job_source_key(str(job_id), ext)
    max_bytes = get_settings().max_upload_mb * 1024 * 1024

    try:
        await storage.save_upload_file(storage_key, file, max_bytes=max_bytes)
    except EmptyFileError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc
    finally:
        await file.close()

    job = MediaJob(
        id=job_id,
        title=_clean_title(title, filename),
        file_path=storage_key,
        status=JobStatus.PENDING.value,
        progress_pct=0,
    )
    session.add(job)
    try:
        await session.commit()
        await session.refresh(job)
    except Exception:
        await session.rollback()
        storage.delete_prefix(job_prefix(str(job_id)))
        raise

    await init_job_stages_async(str(job_id))
    try:
        dispatch_pipeline(str(job_id))
    except Exception as exc:
        logger.exception("Failed to dispatch Celery pipeline for job %s", job_id)
        job.status = JobStatus.FAILED.value
        job.error_log = f"[dispatch] Failed to enqueue Celery workflow: {exc}"
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Pipeline broker unavailable; job recorded as FAILED",
        ) from exc

    return job


@router.get("", response_model=JobListResponse)
async def list_jobs(
    session: Annotated[AsyncSession, Depends(get_async_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobListResponse:
    total = (await session.execute(select(func.count(MediaJob.id)))).scalar_one()
    rows = (
        await session.execute(
            select(MediaJob).order_by(MediaJob.created_at.desc()).limit(limit).offset(offset)
        )
    ).scalars().all()
    return JobListResponse(
        items=[JobResponse.model_validate(row) for row in rows],
        total=int(total),
    )


@router.get("/{job_id}", response_model=JobResponse)
async def get_job(
    job_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> MediaJob:
    job = await session.get(MediaJob, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return job


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job(
    job_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    storage: Annotated[StorageBackend, Depends(get_storage)],
) -> Response:
    job = await session.get(MediaJob, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")

    await session.delete(job)
    await session.commit()
    storage.delete_prefix(job_prefix(str(job_id)))
    await clear_job_stages_async(str(job_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{job_id}/retry", response_model=JobResponse)
async def retry_job(
    job_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> MediaJob:
    job = await session.get(MediaJob, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    if job.status not in {JobStatus.FAILED.value, JobStatus.COMPLETED.value}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job is already active ({job.status})",
        )

    job.status = JobStatus.PENDING.value
    job.progress_pct = 0
    job.error_log = None
    await session.commit()
    await session.refresh(job)

    await init_job_stages_async(str(job_id))
    try:
        dispatch_pipeline(str(job_id))
    except Exception as exc:
        logger.exception("Failed to re-dispatch pipeline for job %s", job_id)
        job.status = JobStatus.FAILED.value
        job.error_log = f"[retry] Failed to enqueue Celery workflow: {exc}"
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Pipeline broker unavailable",
        ) from exc

    return job


@router.api_route("/{job_id}/media", methods=["GET", "HEAD"])
async def stream_media(
    job_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    storage: Annotated[StorageBackend, Depends(get_storage)],
) -> Response:
    job = await session.get(MediaJob, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")

    local_path = storage.resolve_local_path(job.file_path)
    if local_path is not None:
        # Starlette FileResponse natively supports HTTP 206 Partial Content Range seeking
        return FileResponse(path=local_path, media_type=guess_mime_type(job.file_path))

    presigned = storage.presigned_get_url(job.file_path)
    if presigned is not None:
        return RedirectResponse(url=presigned, status_code=status.HTTP_307_TEMPORARY_REDIRECT)

    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media file missing")


@router.get("/{job_id}/transcript", response_model=list[TranscriptSegmentResponse])
async def list_transcript(
    job_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    speaker: Annotated[str | None, Query()] = None,
) -> list[TranscriptSegment]:
    if await session.get(MediaJob, job_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")

    stmt = select(TranscriptSegment).where(TranscriptSegment.job_id == job_id)
    if speaker:
        stmt = stmt.where(TranscriptSegment.speaker_label == speaker)
    stmt = stmt.order_by(TranscriptSegment.start_time.asc(), TranscriptSegment.id.asc())
    return list((await session.execute(stmt)).scalars().all())


@router.get("/{job_id}/slides", response_model=list[SlideKeyframeResponse])
async def list_slides(
    job_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> list[SlideKeyframeResponse]:
    if await session.get(MediaJob, job_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")

    rows = (
        await session.execute(
            select(SlideKeyframe)
            .where(SlideKeyframe.job_id == job_id)
            .order_by(SlideKeyframe.timestamp.asc(), SlideKeyframe.id.asc())
        )
    ).scalars().all()

    return [
        SlideKeyframeResponse(
            id=row.id,
            job_id=row.job_id,
            timestamp=row.timestamp,
            image_path=row.image_path,
            image_url=f"/api/v1/jobs/{job_id}/slides/{row.id}/image",
            phash=row.phash,
            ocr_text=row.ocr_text,
            ocr_confidence=row.ocr_confidence,
        )
        for row in rows
    ]


@router.get("/{job_id}/slides/{frame_id}/image")
async def get_slide_image(
    job_id: uuid.UUID,
    frame_id: int,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    storage: Annotated[StorageBackend, Depends(get_storage)],
) -> Response:
    frame = (
        await session.execute(
            select(SlideKeyframe).where(
                SlideKeyframe.id == frame_id,
                SlideKeyframe.job_id == job_id,
            )
        )
    ).scalar_one_or_none()
    if frame is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Slide frame not found")

    local_path = storage.resolve_local_path(frame.image_path)
    if local_path is not None:
        return FileResponse(path=local_path, media_type="image/jpeg")

    presigned = storage.presigned_get_url(frame.image_path)
    if presigned is not None:
        return RedirectResponse(url=presigned, status_code=status.HTTP_307_TEMPORARY_REDIRECT)

    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Slide image missing")


@router.get("/{job_id}/stream")
async def stream_job_progress(job_id: uuid.UUID) -> StreamingResponse:
    # Open short-lived DB sessions per snapshot so idle SSE connections never hold Neon pool slots
    async def fetch_snapshot() -> dict[str, Any] | None:
        async with get_async_session_factory()() as db:
            job = await db.get(MediaJob, job_id)
            if job is None:
                return None
            stages = await get_job_stages_async(str(job.id), job.status)
            return build_event_payload(
                job_id=str(job.id),
                status=job.status,
                progress_pct=int(job.progress_pct or 0),
                stages=stages,
                error_log=job.error_log,
                updated_at=job.updated_at,
            )

    initial = await fetch_snapshot()
    if initial is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")

    async def event_generator():
        first = True

        async def _snapshot_once_or_fresh() -> dict[str, Any] | None:
            nonlocal first
            if first:
                first = False
                return initial
            return await fetch_snapshot()

        async for chunk in sse_job_event_stream(str(job_id), _snapshot_once_or_fresh):
            yield chunk

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
