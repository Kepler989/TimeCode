import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import redis as sync_redis
import redis.asyncio as aioredis

from app.core.config import get_settings
from app.models.job import JobStatus

logger = logging.getLogger(__name__)

STAGE_KEYS = ("extract", "asr", "ocr", "fuse", "index")
STAGE_HASH_TTL_SECONDS = 86400
TERMINAL_STATUSES = {JobStatus.COMPLETED.value, JobStatus.FAILED.value}

STATUS_LABELS: dict[str, str] = {
    JobStatus.PENDING.value: "Queued",
    JobStatus.EXTRACTING.value: "Extracting Audio",
    JobStatus.TRANSCRIBING.value: "Diarizing",
    JobStatus.OCR.value: "Slide OCR",
    JobStatus.FUSING.value: "Indexing",
    JobStatus.COMPLETED.value: "Completed",
    JobStatus.FAILED.value: "Failed",
}


def event_channel(job_id: str) -> str:
    return f"job_events:{job_id}"


def stages_hash_key(job_id: str) -> str:
    return f"job_stages:{job_id}"


def default_stages() -> dict[str, str]:
    return {key: "pending" for key in STAGE_KEYS}


def derive_stages_from_status(status: str) -> dict[str, str]:
    """Fallback stage map when Redis hash is absent or expired."""
    stages = default_stages()
    if status == JobStatus.EXTRACTING.value:
        stages["extract"] = "running"
    elif status == JobStatus.TRANSCRIBING.value:
        stages["extract"] = "done"
        stages["asr"] = "running"
    elif status == JobStatus.OCR.value:
        stages["extract"] = "done"
        stages["ocr"] = "running"
    elif status == JobStatus.FUSING.value:
        stages["extract"] = "done"
        stages["asr"] = "done"
        stages["ocr"] = "done"
        stages["fuse"] = "running"
    elif status == JobStatus.COMPLETED.value:
        return {key: "done" for key in STAGE_KEYS}
    elif status == JobStatus.FAILED.value:
        stages["extract"] = "failed"
    return stages


def build_event_payload(
    *,
    job_id: str,
    status: str,
    progress_pct: int,
    stages: dict[str, str],
    error_log: str | None = None,
    updated_at: datetime | None = None,
) -> dict[str, Any]:
    ts = (updated_at or datetime.now(UTC)).isoformat()
    return {
        "job_id": str(job_id),
        "status": status,
        "current_stage": STATUS_LABELS.get(status, status),
        "progress_pct": int(progress_pct),
        "stages": stages,
        "error_log": error_log,
        "updated_at": ts,
    }


def format_sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


def publish_stage_update_sync(
    *,
    job_id: str,
    status: str,
    progress_pct: int,
    stage_key: str | None = None,
    stage_state: str | None = None,
    error_log: str | None = None,
    updated_at: datetime | None = None,
) -> dict[str, Any]:
    """Atomically update Redis per-stage hash and broadcast SSE event from Celery workers."""
    stages = derive_stages_from_status(status)
    client = sync_redis.from_url(
        get_settings().redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    try:
        key = stages_hash_key(job_id)
        pipe = client.pipeline()
        if stage_key and stage_state:
            pipe.hset(key, stage_key, stage_state)
        elif status == JobStatus.PENDING.value:
            pipe.hset(key, mapping=default_stages())
        elif status == JobStatus.COMPLETED.value:
            pipe.hset(key, "index", "done")
        pipe.expire(key, STAGE_HASH_TTL_SECONDS)
        pipe.hgetall(key)
        results = pipe.execute()
        stored = results[-1] if isinstance(results[-1], dict) else {}
        if stored:
            stages = {**default_stages(), **stored}

        payload = build_event_payload(
            job_id=job_id,
            status=status,
            progress_pct=progress_pct,
            stages=stages,
            error_log=error_log,
            updated_at=updated_at,
        )
        client.publish(event_channel(job_id), json.dumps(payload))
        return payload
    except Exception:
        logger.warning("Failed to publish SSE event for job %s", job_id, exc_info=True)
        return build_event_payload(
            job_id=job_id,
            status=status,
            progress_pct=progress_pct,
            stages=stages,
            error_log=error_log,
            updated_at=updated_at,
        )
    finally:
        client.close()


async def init_job_stages_async(job_id: str) -> dict[str, str]:
    stages = default_stages()
    client = aioredis.from_url(
        get_settings().redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    try:
        key = stages_hash_key(job_id)
        await client.hset(key, mapping=stages)
        await client.expire(key, STAGE_HASH_TTL_SECONDS)
    except Exception:
        logger.warning("Failed to initialize Redis stages for job %s", job_id, exc_info=True)
    finally:
        await client.aclose()
    return stages


async def get_job_stages_async(job_id: str, fallback_status: str) -> dict[str, str]:
    client = aioredis.from_url(
        get_settings().redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    try:
        stored = await client.hgetall(stages_hash_key(job_id))
        if stored:
            return {**default_stages(), **stored}
    except Exception:
        logger.warning("Failed to read Redis stages for job %s", job_id, exc_info=True)
    finally:
        await client.aclose()
    return derive_stages_from_status(fallback_status)


async def clear_job_stages_async(job_id: str) -> None:
    client = aioredis.from_url(
        get_settings().redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    try:
        await client.delete(stages_hash_key(job_id))
    except Exception:
        logger.warning("Failed to clear Redis stages for job %s", job_id, exc_info=True)
    finally:
        await client.aclose()


async def sse_job_event_stream(
    job_id: str,
    fetch_snapshot: Callable[[], Awaitable[dict[str, Any] | None]],
    *,
    heartbeat_seconds: float = 15.0,
) -> AsyncIterator[str]:
    """Stream real-time SSE job status events backed by Redis pub/sub + DB snapshot."""
    initial = await fetch_snapshot()
    if initial is None:
        return

    yield format_sse("status", initial)
    if initial["status"] in TERMINAL_STATUSES:
        return

    client = aioredis.from_url(get_settings().redis_url, decode_responses=True)
    pubsub = client.pubsub()
    try:
        await pubsub.subscribe(event_channel(job_id))

        # Re-read DB once after subscribing to close any pub/sub race window
        latest = await fetch_snapshot()
        if latest is None:
            return
        if (
            latest["status"] != initial["status"]
            or latest["progress_pct"] != initial["progress_pct"]
            or latest["stages"] != initial["stages"]
        ):
            yield format_sse("status", latest)
            if latest["status"] in TERMINAL_STATUSES:
                return

        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True,
                timeout=heartbeat_seconds,
            )
            if message is None:
                yield ": keepalive\n\n"
                continue

            raw_data = message.get("data")
            if not isinstance(raw_data, str):
                continue
            try:
                payload = json.loads(raw_data)
            except json.JSONDecodeError:
                continue

            yield format_sse("status", payload)
            if payload.get("status") in TERMINAL_STATUSES:
                break
    finally:
        await pubsub.unsubscribe(event_channel(job_id))
        await pubsub.aclose()
        await client.aclose()
