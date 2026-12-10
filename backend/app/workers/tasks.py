import logging
import tempfile
import traceback
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from celery import chain, chord
from sqlalchemy import delete, func, select, update

from app.core.config import get_settings
from app.core.events import publish_stage_update_sync
from app.db.session import sync_session_scope
from app.models.job import (
    JobStatus,
    KnowledgeChunk,
    MediaJob,
    SlideKeyframe,
    TranscriptSegment,
)
from app.services.asr import align_words_to_speakers, diarize_audio, transcribe_audio
from app.services.fusion import FusedChunkData, build_fused_chunks
from app.services.llm import embed_texts, synthesize_summary
from app.services.media import extract_audio_wav, extract_deduped_keyframes, probe_media
from app.services.ocr import extract_text_from_slide
from app.services.storage import get_storage, job_audio_key, job_slide_key
from app.workers.celery_app import (
    celery_app,
    get_diarization_pipeline,
    get_ocr_engine,
    get_whisper_model,
)

logger = logging.getLogger(__name__)


def update_job_state(
    job_id: str,
    *,
    status: JobStatus,
    progress_pct: int,
    stage_key: str,
    stage_state: str,
    duration_seconds: float | None = None,
    summary_json: dict[str, Any] | None = None,
) -> None:
    """Atomically advance media_jobs state without regressing progress or overwriting FAILED."""
    job_uuid = uuid.UUID(job_id)
    now = datetime.now(UTC)

    values: dict[str, Any] = {
        "status": status.value,
        "progress_pct": func.greatest(func.coalesce(MediaJob.progress_pct, 0), progress_pct),
        "updated_at": now,
    }
    if duration_seconds is not None:
        values["duration_seconds"] = duration_seconds
    if summary_json is not None:
        values["summary_json"] = summary_json

    with sync_session_scope() as session:
        stmt = (
            update(MediaJob)
            .where(MediaJob.id == job_uuid, MediaJob.status != JobStatus.FAILED.value)
            .values(**values)
            .returning(MediaJob.status, MediaJob.progress_pct)
        )
        row = session.execute(stmt).first()

    if row is None:
        logger.warning("Skipped state update for missing or already-FAILED job %s", job_id)
        return

    actual_status, actual_pct = row
    publish_stage_update_sync(
        job_id=job_id,
        status=actual_status,
        progress_pct=int(actual_pct or progress_pct),
        stage_key=stage_key,
        stage_state=stage_state,
        updated_at=now,
    )


def mark_job_failed(job_id: str, stage_key: str, error_log: str) -> None:
    """Atomically record failure stage + traceback in Postgres and broadcast terminal SSE event."""
    job_uuid = uuid.UUID(job_id)
    now = datetime.now(UTC)

    with sync_session_scope() as session:
        stmt = (
            update(MediaJob)
            .where(MediaJob.id == job_uuid)
            .values(
                status=JobStatus.FAILED.value,
                error_log=error_log,
                updated_at=now,
            )
            .returning(MediaJob.progress_pct)
        )
        row = session.execute(stmt).first()

    pct = int(row[0]) if row and row[0] is not None else 0
    publish_stage_update_sync(
        job_id=job_id,
        status=JobStatus.FAILED.value,
        progress_pct=pct,
        stage_key=stage_key,
        stage_state="failed",
        error_log=error_log,
        updated_at=now,
    )


def _run_stage(
    job_id: str,
    *,
    stage_key: str,
    start_status: JobStatus,
    start_pct: int,
    done_status: JobStatus,
    done_pct: int,
    work: Callable[[str], dict[str, Any]],
) -> dict[str, Any]:
    update_job_state(
        job_id,
        status=start_status,
        progress_pct=start_pct,
        stage_key=stage_key,
        stage_state="running",
    )
    try:
        result = work(job_id)
    except Exception:
        tb = traceback.format_exc()
        error_log = f"[{stage_key}] {tb}"
        logger.exception("Pipeline stage %s failed for job %s", stage_key, job_id)
        mark_job_failed(job_id, stage_key, error_log)
        raise

    done_state = str(result.get("stage_state", "done"))
    update_job_state(
        job_id,
        status=done_status,
        progress_pct=done_pct,
        stage_key=stage_key,
        stage_state=done_state,
        duration_seconds=result.get("duration_seconds"),
        summary_json=result.get("summary_json"),
    )
    return result


# --- Stage implementations (replaced with real ML/FFmpeg logic in Slices 3-5) ---


def _extract_media_work(job_id: str) -> dict[str, Any]:
    settings = get_settings()
    storage = get_storage()
    job_uuid = uuid.UUID(job_id)

    with sync_session_scope() as session:
        job = session.get(MediaJob, job_uuid)
        if job is None:
            raise ValueError(f"Job {job_id} not found")
        source_key = job.file_path

    with tempfile.TemporaryDirectory(prefix=f"extract_{job_id}_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        src_ext = Path(source_key).suffix or ".mp4"
        local_src = storage.materialize_to_path(source_key, tmp_dir / f"source{src_ext}")

        probe = probe_media(local_src)
        if not probe.has_audio:
            raise ValueError("Uploaded media contains no audio stream")

        wav_path = extract_audio_wav(local_src, tmp_dir / "audio.wav")
        storage.put_file(job_audio_key(job_id), wav_path)

        slide_records: list[SlideKeyframe] = []
        if probe.has_video:
            slides = extract_deduped_keyframes(
                local_src,
                tmp_dir / "slides",
                scene_threshold=settings.scene_threshold,
                phash_threshold=settings.phash_threshold,
            )
            for slide in slides:
                slide_key = job_slide_key(job_id, slide.frame_index)
                storage.put_file(slide_key, slide.image_path)
                slide_records.append(
                    SlideKeyframe(
                        job_id=job_uuid,
                        timestamp=slide.timestamp,
                        image_path=slide_key,
                        phash=slide.phash,
                    )
                )

    # Idempotent atomic replacement so task retries never duplicate keyframes
    with sync_session_scope() as session:
        session.execute(delete(SlideKeyframe).where(SlideKeyframe.job_id == job_uuid))
        if slide_records:
            session.add_all(slide_records)

    return {
        "job_id": job_id,
        "duration_seconds": probe.duration_seconds,
        "has_video": probe.has_video,
        "slides": len(slide_records),
    }


def _transcribe_and_diarize_work(job_id: str) -> dict[str, Any]:
    settings = get_settings()
    storage = get_storage()
    job_uuid = uuid.UUID(job_id)

    with tempfile.TemporaryDirectory(prefix=f"asr_{job_id}_") as tmp_dir_str:
        wav_path = storage.materialize_to_path(
            job_audio_key(job_id),
            Path(tmp_dir_str) / "audio.wav",
        )
        whisper_model = get_whisper_model()
        words = transcribe_audio(wav_path, whisper_model)

        diarization_pipeline = get_diarization_pipeline()
        turns = diarize_audio(
            wav_path,
            diarization_pipeline,
            allow_no_diarization=settings.allow_no_diarization,
        )

    fallback_speaker = "SPEAKER_00" if (diarization_pipeline is None and not turns) else "UNKNOWN"
    aligned = align_words_to_speakers(words, turns, fallback_speaker=fallback_speaker)

    segment_rows = [
        TranscriptSegment(
            job_id=job_uuid,
            speaker_label=seg.speaker_label,
            start_time=seg.start_time,
            end_time=seg.end_time,
            text=seg.text,
        )
        for seg in aligned
    ]

    with sync_session_scope() as session:
        session.execute(delete(TranscriptSegment).where(TranscriptSegment.job_id == job_uuid))
        if segment_rows:
            session.add_all(segment_rows)

    return {
        "job_id": job_id,
        "words": len(words),
        "segments": len(segment_rows),
    }


def _ocr_slides_work(job_id: str) -> dict[str, Any]:
    settings = get_settings()
    storage = get_storage()
    job_uuid = uuid.UUID(job_id)

    with sync_session_scope() as session:
        slides = list(
            session.execute(
                select(SlideKeyframe)
                .where(SlideKeyframe.job_id == job_uuid)
                .order_by(SlideKeyframe.timestamp.asc(), SlideKeyframe.id.asc())
            ).scalars()
        )
        slide_refs = [(s.id, s.image_path) for s in slides]

    if not slide_refs:
        return {"job_id": job_id, "slides_ocr": 0, "stage_state": "skipped"}

    engine = get_ocr_engine()
    updates: list[tuple[int, str, float]] = []

    with tempfile.TemporaryDirectory(prefix=f"ocr_{job_id}_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        for slide_id, image_key in slide_refs:
            local_img = storage.materialize_to_path(image_key, tmp_dir / f"slide_{slide_id}.jpg")
            ocr_res = extract_text_from_slide(
                local_img,
                engine=engine,
                min_confidence=settings.ocr_min_confidence,
            )
            updates.append((slide_id, ocr_res.text, ocr_res.confidence))

    with sync_session_scope() as session:
        for slide_id, ocr_text, ocr_conf in updates:
            session.execute(
                update(SlideKeyframe)
                .where(SlideKeyframe.id == slide_id)
                .values(ocr_text=ocr_text, ocr_confidence=ocr_conf)
            )

    return {"job_id": job_id, "slides_ocr": len(updates)}


def _fuse_chunks_work(job_id: str) -> dict[str, Any]:
    settings = get_settings()
    job_uuid = uuid.UUID(job_id)

    with sync_session_scope() as session:
        segments = list(
            session.execute(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == job_uuid)
                .order_by(TranscriptSegment.start_time.asc(), TranscriptSegment.id.asc())
            ).scalars()
        )
        slides = list(
            session.execute(
                select(SlideKeyframe)
                .where(SlideKeyframe.job_id == job_uuid)
                .order_by(SlideKeyframe.timestamp.asc(), SlideKeyframe.id.asc())
            ).scalars()
        )

    fused = build_fused_chunks(
        segments,
        slides,
        window_seconds=float(settings.chunk_window_seconds),
        overlap_seconds=float(settings.chunk_overlap_seconds),
    )

    chunk_rows = [
        KnowledgeChunk(
            job_id=job_uuid,
            start_time=item.start_time,
            end_time=item.end_time,
            speakers=item.speakers,
            content=item.content,
        )
        for item in fused
    ]

    with sync_session_scope() as session:
        session.execute(delete(KnowledgeChunk).where(KnowledgeChunk.job_id == job_uuid))
        if chunk_rows:
            session.add_all(chunk_rows)

    return {"job_id": job_id, "chunks": len(chunk_rows)}


def _synthesize_and_index_work(job_id: str) -> dict[str, Any]:
    settings = get_settings()
    job_uuid = uuid.UUID(job_id)

    with sync_session_scope() as session:
        job = session.get(MediaJob, job_uuid)
        if job is None:
            raise ValueError(f"Job {job_id} not found")
        duration_seconds = job.duration_seconds
        chunks = list(
            session.execute(
                select(KnowledgeChunk)
                .where(KnowledgeChunk.job_id == job_uuid)
                .order_by(KnowledgeChunk.start_time.asc(), KnowledgeChunk.id.asc())
            ).scalars()
        )
        chunk_items = [
            (
                c.id,
                FusedChunkData(
                    start_time=c.start_time,
                    end_time=c.end_time,
                    speakers=list(c.speakers or []),
                    content=c.content,
                ),
            )
            for c in chunks
        ]

    if chunk_items:
        vectors = embed_texts([item.content for _, item in chunk_items], settings=settings)
        with sync_session_scope() as session:
            for (chunk_id, _), vector in zip(chunk_items, vectors, strict=True):
                session.execute(
                    update(KnowledgeChunk)
                    .where(KnowledgeChunk.id == chunk_id)
                    .values(embedding=vector)
                )

    summary = synthesize_summary(
        [item for _, item in chunk_items],
        duration_seconds=duration_seconds,
        settings=settings,
    )

    return {
        "job_id": job_id,
        "indexed": len(chunk_items),
        "summary_json": summary.model_dump(mode="json"),
    }


@celery_app.task(name="pipeline.extract_media")
def extract_media(job_id: str) -> dict[str, Any]:
    return _run_stage(
        job_id,
        stage_key="extract",
        start_status=JobStatus.EXTRACTING,
        start_pct=10,
        done_status=JobStatus.EXTRACTING,
        done_pct=25,
        work=_extract_media_work,
    )


@celery_app.task(name="pipeline.transcribe_and_diarize")
def transcribe_and_diarize(job_id: str) -> dict[str, Any]:
    return _run_stage(
        job_id,
        stage_key="asr",
        start_status=JobStatus.TRANSCRIBING,
        start_pct=35,
        done_status=JobStatus.TRANSCRIBING,
        done_pct=55,
        work=_transcribe_and_diarize_work,
    )


@celery_app.task(name="pipeline.ocr_slides")
def ocr_slides(job_id: str) -> dict[str, Any]:
    return _run_stage(
        job_id,
        stage_key="ocr",
        start_status=JobStatus.OCR,
        start_pct=40,
        done_status=JobStatus.OCR,
        done_pct=65,
        work=_ocr_slides_work,
    )


@celery_app.task(name="pipeline.fuse_chunks")
def fuse_chunks(job_id: str) -> dict[str, Any]:
    return _run_stage(
        job_id,
        stage_key="fuse",
        start_status=JobStatus.FUSING,
        start_pct=75,
        done_status=JobStatus.FUSING,
        done_pct=85,
        work=_fuse_chunks_work,
    )


@celery_app.task(name="pipeline.synthesize_and_index")
def synthesize_and_index(job_id: str) -> dict[str, Any]:
    return _run_stage(
        job_id,
        stage_key="index",
        start_status=JobStatus.FUSING,
        start_pct=90,
        done_status=JobStatus.COMPLETED,
        done_pct=100,
        work=_synthesize_and_index_work,
    )


@celery_app.task(name="pipeline.handle_pipeline_error")
def handle_pipeline_error(
    request: Any,
    exc: Any,
    traceback_str: Any,
    *,
    job_id: str,
) -> None:
    """Safety-net errback for chord/worker failures that bypass task-level exception handlers."""
    job_uuid = uuid.UUID(job_id)
    with sync_session_scope() as session:
        existing = session.get(MediaJob, job_uuid)
        if (
            existing is not None
            and existing.status == JobStatus.FAILED.value
            and existing.error_log
        ):
            return

    task_name = getattr(request, "task", "pipeline")
    error_log = f"[{task_name}] {exc}\n{traceback_str or ''}".strip()
    mark_job_failed(job_id, "pipeline", error_log)


def build_pipeline_workflow(job_id: str) -> Any:
    """Build decoupled chain -> parallel chord([ASR, OCR] -> Fusion) -> Synthesis DAG."""
    errback = handle_pipeline_error.s(job_id=job_id)
    parallel_stage = chord(
        header=[
            transcribe_and_diarize.si(job_id),
            ocr_slides.si(job_id),
        ],
        body=fuse_chunks.si(job_id),
    ).on_error(errback)

    return chain(
        extract_media.si(job_id),
        parallel_stage,
        synthesize_and_index.si(job_id),
    )


def dispatch_pipeline(job_id: str) -> str:
    errback = handle_pipeline_error.s(job_id=job_id)
    result = build_pipeline_workflow(job_id).apply_async(link_error=errback)
    return str(result.id)
