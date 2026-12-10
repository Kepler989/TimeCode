import io
import json
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import UploadFile
from fastapi.testclient import TestClient

from app.core.events import sse_job_event_stream
from app.db.session import get_async_session
from app.main import create_app
from app.models.job import JobStatus, MediaJob
from app.services.storage import (
    EmptyFileError,
    FileTooLargeError,
    LocalStorageBackend,
    detect_media_info,
    get_storage,
    sanitize_key,
)
from app.workers import tasks


def test_sanitize_key_and_media_validation() -> None:
    assert sanitize_key("jobs/123/source.mp4") == "jobs/123/source.mp4"
    for bad in ("", "/etc/passwd", "../secret.mp4", "jobs/../x.mp4", "a\\b.mp4", "a\x00.mp4"):
        with pytest.raises(ValueError):
            sanitize_key(bad)

    assert detect_media_info("lecture.MP4") == (".mp4", "video/mp4", "video")
    assert detect_media_info("call.wav") == (".wav", "audio/wav", "audio")
    with pytest.raises(ValueError, match="Unsupported file format"):
        detect_media_info("malware.exe")


async def test_local_storage_streaming_limits_and_cleanup(tmp_path: Path) -> None:
    storage = LocalStorageBackend(tmp_path)

    # Normal upload
    ok_upload = UploadFile(filename="clip.mp4", file=io.BytesIO(b"0123456789abcdef"))
    written = await storage.save_upload_file("jobs/j1/source.mp4", ok_upload, max_bytes=1024)
    assert written == 16
    assert storage.resolve_local_path("jobs/j1/source.mp4") == (tmp_path / "jobs/j1/source.mp4")

    # Oversized upload fails and deletes .part file
    big_upload = UploadFile(filename="big.mp4", file=io.BytesIO(b"x" * 64))
    with pytest.raises(FileTooLargeError):
        await storage.save_upload_file("jobs/j2/source.mp4", big_upload, max_bytes=32)
    assert not (tmp_path / "jobs/j2/source.mp4").exists()
    assert not (tmp_path / "jobs/j2/source.mp4.part").exists()

    # Empty upload fails cleanly
    empty_upload = UploadFile(filename="empty.mp3", file=io.BytesIO(b""))
    with pytest.raises(EmptyFileError):
        await storage.save_upload_file("jobs/j3/source.mp3", empty_upload, max_bytes=1024)

    # Prefix cleanup removes job directory
    storage.delete_prefix("jobs/j1")
    assert not (tmp_path / "jobs/j1").exists()


def test_upload_and_range_streaming(tmp_path: Path) -> None:
    app = create_app()
    storage = LocalStorageBackend(tmp_path)
    saved_jobs: dict[uuid.UUID, MediaJob] = {}

    class FakeAsyncSession:
        def add(self, obj: MediaJob) -> None:
            now = datetime.now(UTC)
            obj.created_at = obj.created_at or now
            obj.updated_at = obj.updated_at or now
            saved_jobs[obj.id] = obj

        async def commit(self) -> None:
            return None

        async def refresh(self, obj: MediaJob) -> None:
            return None

        async def rollback(self) -> None:
            return None

        async def get(self, model: Any, pk: uuid.UUID) -> MediaJob | None:
            return saved_jobs.get(pk)

    async def override_session():
        yield FakeAsyncSession()

    app.dependency_overrides[get_async_session] = override_session
    app.dependency_overrides[get_storage] = lambda: storage

    payload = b"abcdefghijklmnopqrstuvwxyz0123456789"
    with (
        patch("app.api.jobs.init_job_stages_async", new=AsyncMock()),
        patch("app.api.jobs.dispatch_pipeline", return_value="celery-root-1") as mock_dispatch,
    ):
        client = TestClient(app)

        # Reject invalid extension
        bad = client.post(
            "/api/v1/jobs",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )
        assert bad.status_code == 400

        # Upload valid video
        resp = client.post(
            "/api/v1/jobs",
            files={"file": ("Lecture_01.mp4", payload, "video/mp4")},
            data={"title": "Distributed Systems — Week 1"},
        )
        assert resp.status_code == 201
        body = resp.json()
        job_id = body["id"]
        assert body["title"] == "Distributed Systems — Week 1"
        assert body["status"] == "PENDING"
        assert body["progress_pct"] == 0
        mock_dispatch.assert_called_once_with(job_id)

        # Range request seeking returns 206 Partial Content
        range_resp = client.get(
            f"/api/v1/jobs/{job_id}/media",
            headers={"Range": "bytes=0-15"},
        )
        assert range_resp.status_code == 206
        assert range_resp.content == payload[:16]
        assert range_resp.headers["content-range"] == f"bytes 0-15/{len(payload)}"


def test_upload_marks_failed_when_broker_unavailable(tmp_path: Path) -> None:
    app = create_app()
    storage = LocalStorageBackend(tmp_path)
    saved_jobs: dict[uuid.UUID, MediaJob] = {}

    class FakeAsyncSession:
        def add(self, obj: MediaJob) -> None:
            now = datetime.now(UTC)
            obj.created_at = now
            obj.updated_at = now
            saved_jobs[obj.id] = obj

        async def commit(self) -> None:
            return None

        async def refresh(self, obj: MediaJob) -> None:
            return None

        async def rollback(self) -> None:
            return None

    async def override_session():
        yield FakeAsyncSession()

    app.dependency_overrides[get_async_session] = override_session
    app.dependency_overrides[get_storage] = lambda: storage

    with (
        patch("app.api.jobs.init_job_stages_async", new=AsyncMock()),
        patch("app.api.jobs.dispatch_pipeline", side_effect=ConnectionError("redis down")),
    ):
        client = TestClient(app)
        resp = client.post(
            "/api/v1/jobs",
            files={"file": ("clip.wav", b"RIFFdata", "audio/wav")},
        )
        assert resp.status_code == 503
        job = next(iter(saved_jobs.values()))
        assert job.status == JobStatus.FAILED.value
        assert job.error_log and "redis down" in job.error_log


def test_pipeline_dag_structure_and_failure_capture() -> None:
    job_id = str(uuid.uuid4())
    workflow = tasks.build_pipeline_workflow(job_id)
    # Celery 5 folds `chain(extract, chord([asr, ocr], fuse), index)` into:
    # extract_media | chord([asr, ocr], body=(fuse_chunks | synthesize_and_index))
    assert len(workflow.tasks) == 2
    assert workflow.tasks[0].task == "pipeline.extract_media"
    chord_sig = workflow.tasks[1]
    assert [t.task for t in chord_sig.tasks] == [
        "pipeline.transcribe_and_diarize",
        "pipeline.ocr_slides",
    ]
    assert [t.task for t in chord_sig.body.tasks] == [
        "pipeline.fuse_chunks",
        "pipeline.synthesize_and_index",
    ]

    # Verify _run_stage records stage + traceback atomically on failure
    recorded_failure: dict[str, Any] = {}

    def boom(_: str) -> dict[str, Any]:
        raise RuntimeError("ffmpeg exit code 1")

    with (
        patch("app.workers.tasks.update_job_state") as mock_update,
        patch(
            "app.workers.tasks.mark_job_failed",
            side_effect=lambda jid, stage, err: recorded_failure.update(
                {"job_id": jid, "stage": stage, "error_log": err}
            ),
        ),
    ):
        with pytest.raises(RuntimeError, match="ffmpeg exit code 1"):
            tasks._run_stage(
                job_id,
                stage_key="extract",
                start_status=JobStatus.EXTRACTING,
                start_pct=10,
                done_status=JobStatus.EXTRACTING,
                done_pct=25,
                work=boom,
            )

    assert mock_update.call_count == 1
    assert recorded_failure["job_id"] == job_id
    assert recorded_failure["stage"] == "extract"
    assert "[extract]" in recorded_failure["error_log"]
    assert "RuntimeError: ffmpeg exit code 1" in recorded_failure["error_log"]


def test_update_job_state_publishes_atomic_monotonic_event() -> None:
    job_id = str(uuid.uuid4())
    published: list[dict[str, Any]] = []

    fake_session = MagicMock()
    fake_session.execute.return_value.first.return_value = (JobStatus.TRANSCRIBING.value, 55)

    @contextmanager
    def fake_scope():
        yield fake_session

    with (
        patch("app.workers.tasks.sync_session_scope", fake_scope),
        patch(
            "app.workers.tasks.publish_stage_update_sync",
            side_effect=lambda **kw: published.append(kw) or kw,
        ),
    ):
        tasks.update_job_state(
            job_id,
            status=JobStatus.TRANSCRIBING,
            progress_pct=55,
            stage_key="asr",
            stage_state="done",
        )

    assert len(published) == 1
    assert published[0]["status"] == "TRANSCRIBING"
    assert published[0]["progress_pct"] == 55
    assert published[0]["stage_key"] == "asr"
    assert published[0]["stage_state"] == "done"


async def test_sse_stream_emits_snapshot_keepalive_and_terminal_event() -> None:
    job_id = str(uuid.uuid4())
    initial = {
        "job_id": job_id,
        "status": "PENDING",
        "current_stage": "Queued",
        "progress_pct": 0,
        "stages": {
            "extract": "pending",
            "asr": "pending",
            "ocr": "pending",
            "fuse": "pending",
            "index": "pending",
        },
        "error_log": None,
        "updated_at": "2026-12-10T00:00:00+00:00",
    }

    async def fetch_snapshot() -> dict[str, Any]:
        return initial

    fake_messages = [
        None,  # triggers keepalive
        {
            "type": "message",
            "data": json.dumps({**initial, "status": "EXTRACTING", "progress_pct": 25}),
        },
        {
            "type": "message",
            "data": json.dumps({**initial, "status": "COMPLETED", "progress_pct": 100}),
        },
    ]

    fake_pubsub = AsyncMock()
    fake_pubsub.get_message = AsyncMock(side_effect=fake_messages)

    fake_redis = MagicMock()
    fake_redis.pubsub.return_value = fake_pubsub
    fake_redis.aclose = AsyncMock()

    with patch("app.core.events.aioredis.from_url", return_value=fake_redis):
        chunks = [
            chunk
            async for chunk in sse_job_event_stream(
                job_id, fetch_snapshot, heartbeat_seconds=0.01
            )
        ]

    assert chunks[0].startswith("event: status\ndata: ")
    assert '"status": "PENDING"' in chunks[0]
    assert chunks[1] == ": keepalive\n\n"
    assert '"status": "EXTRACTING"' in chunks[2]
    assert chunks[3] and '"status": "COMPLETED"' in chunks[3]
    assert len(chunks) == 4
    fake_pubsub.unsubscribe.assert_awaited_once()
    fake_redis.aclose.assert_awaited_once()


def test_sse_http_endpoint_returns_event_stream_for_completed_job() -> None:
    app = create_app()
    job_id = uuid.uuid4()
    job = MediaJob(
        id=job_id,
        title="Arch Review",
        file_path=f"jobs/{job_id}/source.mp4",
        status=JobStatus.COMPLETED.value,
        progress_pct=100,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    class FakeSessionCM:
        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, model: Any, pk: uuid.UUID) -> MediaJob | None:
            return job if pk == job_id else None

    with (
        patch("app.api.jobs.get_async_session_factory", return_value=lambda: FakeSessionCM()),
        patch(
            "app.api.jobs.get_job_stages_async",
            new=AsyncMock(
                return_value={
                    "extract": "done",
                    "asr": "done",
                    "ocr": "done",
                    "fuse": "done",
                    "index": "done",
                }
            ),
        ),
    ):
        client = TestClient(app)
        missing = client.get(f"/api/v1/jobs/{uuid.uuid4()}/stream")
        assert missing.status_code == 404

        resp = client.get(f"/api/v1/jobs/{job_id}/stream")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert "event: status" in resp.text
        assert '"progress_pct": 100' in resp.text
