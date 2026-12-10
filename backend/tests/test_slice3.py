import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.db.session import get_async_session
from app.main import create_app
from app.models.job import JobStatus, MediaJob, SlideKeyframe
from app.services.media import (
    ExtractedSlide,
    MediaProbeResult,
    deduplicate_keyframes,
    parse_showinfo_timestamps,
)
from app.services.storage import LocalStorageBackend, get_storage
from app.workers import tasks


def _make_slide_image(path: Path, bg: tuple[int, int, int], pattern: str) -> Path:
    img = Image.new("RGB", (320, 180), bg)
    draw = ImageDraw.Draw(img)
    if pattern == "bars":
        for x in range(10, 310, 40):
            draw.rectangle([x, 20, x + 18, 160], fill=(240, 240, 240))
    elif pattern == "diagonal":
        for i in range(0, 320, 24):
            draw.line([(i, 0), (0, i)], fill=(255, 220, 60), width=6)
            draw.line([(i, 180), (320, i)], fill=(40, 200, 140), width=6)
    elif pattern == "grid":
        for x in range(0, 320, 32):
            draw.line([(x, 0), (x, 180)], fill=(20, 20, 20), width=4)
        for y in range(0, 180, 32):
            draw.line([(0, y), (320, y)], fill=(20, 20, 20), width=4)
        draw.ellipse([100, 40, 220, 140], fill=(220, 60, 40))
    img.save(path, format="JPEG", quality=90)
    return path


def test_parse_showinfo_timestamps() -> None:
    stderr = """
    [Parsed_showinfo_1 @ 0x1] n:   0 pts:      0 pts_time:0       pos:     48
    [Parsed_showinfo_1 @ 0x1] n:   1 pts:  90123 pts_time:12.458  pos: 102400
    [Parsed_showinfo_1 @ 0x1] n:   2 pts: 300000 pts_time:48.5    pos: 309000
    """
    assert parse_showinfo_timestamps(stderr) == [0.0, 12.458, 48.5]


def test_deduplicate_keyframes_with_real_phash(tmp_path: Path) -> None:
    slide_a1 = _make_slide_image(tmp_path / "f1.jpg", (20, 40, 90), "bars")
    slide_b = _make_slide_image(tmp_path / "f2.jpg", (180, 40, 30), "diagonal")
    # Duplicate of Slide A (e.g. presenter returned to earlier slide)
    slide_a2 = _make_slide_image(tmp_path / "f3.jpg", (20, 40, 90), "bars")
    slide_c = _make_slide_image(tmp_path / "f4.jpg", (235, 235, 225), "grid")

    deduped = deduplicate_keyframes(
        [
            (0.0, slide_a1),
            (15.25, slide_b),
            (31.5, slide_a2),
            (47.0, slide_c),
        ],
        phash_threshold=6,
    )

    assert len(deduped) == 3
    assert [s.timestamp for s in deduped] == [0.0, 15.25, 47.0]
    assert [s.frame_index for s in deduped] == [0, 1, 2]
    assert all(len(s.phash) == 16 for s in deduped)
    # Dropped duplicate temp file was cleaned up
    assert not slide_a2.exists()


def test_extract_media_work_video_and_audio_only(tmp_path: Path) -> None:
    storage = LocalStorageBackend(tmp_path / "store")
    job_id = str(uuid.uuid4())
    job_uuid = uuid.UUID(job_id)

    src_file = tmp_path / "input.mp4"
    src_file.write_bytes(b"fake-video-bytes")
    source_key = f"jobs/{job_id}/source.mp4"
    storage.put_file(source_key, src_file)

    job = MediaJob(
        id=job_uuid,
        title="Lecture",
        file_path=source_key,
        status=JobStatus.EXTRACTING.value,
        progress_pct=10,
    )
    persisted_slides: list[SlideKeyframe] = []

    class FakeSyncSession:
        def get(self, model: Any, pk: uuid.UUID) -> MediaJob | None:
            return job if pk == job_uuid else None

        def execute(self, stmt: Any) -> MagicMock:
            # Simulates DELETE FROM slide_keyframes WHERE job_id = ...
            persisted_slides.clear()
            return MagicMock()

        def add_all(self, items: list[SlideKeyframe]) -> None:
            persisted_slides.extend(items)

    @contextmanager
    def fake_scope():
        yield FakeSyncSession()

    def fake_wav(src: Path, dst: Path) -> Path:
        dst.write_bytes(b"RIFF16kmono")
        return dst

    def fake_keyframes(src: Path, out_dir: Path, **_: Any) -> list[ExtractedSlide]:
        out_dir.mkdir(parents=True, exist_ok=True)
        img = _make_slide_image(out_dir / "s0.jpg", (20, 40, 90), "bars")
        return [
            ExtractedSlide(
                frame_index=0,
                timestamp=4.2,
                image_path=img,
                phash="abcd1234abcd1234",
            )
        ]

    with (
        patch("app.workers.tasks.sync_session_scope", fake_scope),
        patch("app.workers.tasks.get_storage", return_value=storage),
        patch(
            "app.workers.tasks.probe_media",
            return_value=MediaProbeResult(duration_seconds=120.5, has_video=True, has_audio=True),
        ),
        patch("app.workers.tasks.extract_audio_wav", side_effect=fake_wav),
        patch("app.workers.tasks.extract_deduped_keyframes", side_effect=fake_keyframes),
    ):
        res1 = tasks._extract_media_work(job_id)
        # Re-run to verify idempotency (still 1 slide, not 2!)
        res2 = tasks._extract_media_work(job_id)

    assert res1["duration_seconds"] == 120.5
    assert res1["slides"] == 1
    assert res2["slides"] == 1
    assert len(persisted_slides) == 1
    assert storage.resolve_local_path(f"jobs/{job_id}/audio.wav") is not None
    assert storage.resolve_local_path(f"jobs/{job_id}/slides/frame_0000.jpg") is not None

    # Audio-only skips keyframe extraction cleanly
    with (
        patch("app.workers.tasks.sync_session_scope", fake_scope),
        patch("app.workers.tasks.get_storage", return_value=storage),
        patch(
            "app.workers.tasks.probe_media",
            return_value=MediaProbeResult(duration_seconds=45.0, has_video=False, has_audio=True),
        ),
        patch("app.workers.tasks.extract_audio_wav", side_effect=fake_wav),
        patch("app.workers.tasks.extract_deduped_keyframes") as mock_kf,
    ):
        audio_res = tasks._extract_media_work(job_id)

    assert audio_res["slides"] == 0
    assert len(persisted_slides) == 0
    mock_kf.assert_not_called()


def test_slides_list_and_image_endpoints(tmp_path: Path) -> None:
    app = create_app()
    storage = LocalStorageBackend(tmp_path)
    job_id = uuid.uuid4()
    img_path = _make_slide_image(tmp_path / "frame.jpg", (25, 25, 25), "grid")
    slide_key = f"jobs/{job_id}/slides/frame_0000.jpg"
    storage.put_file(slide_key, img_path)

    job = MediaJob(
        id=job_id,
        title="Slides Test",
        file_path=f"jobs/{job_id}/source.mp4",
        status=JobStatus.COMPLETED.value,
        progress_pct=100,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    frame = SlideKeyframe(
        id=7,
        job_id=job_id,
        timestamp=12.5,
        image_path=slide_key,
        phash="0011223344556677",
        ocr_text="System Architecture",
        ocr_confidence=0.92,
    )

    class FakeAsyncSession:
        async def get(self, model: Any, pk: uuid.UUID) -> MediaJob | None:
            return job if pk == job_id else None

        async def execute(self, stmt: Any) -> MagicMock:
            res = MagicMock()
            res.scalars.return_value.all.return_value = [frame]
            res.scalar_one_or_none.return_value = frame
            return res

    async def override_session():
        yield FakeAsyncSession()

    app.dependency_overrides[get_async_session] = override_session
    app.dependency_overrides[get_storage] = lambda: storage

    client = TestClient(app)
    resp = client.get(f"/api/v1/jobs/{job_id}/slides")
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1
    assert items[0]["timestamp"] == 12.5
    assert items[0]["image_url"] == f"/api/v1/jobs/{job_id}/slides/7/image"

    img_resp = client.get(items[0]["image_url"])
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"] == "image/jpeg"
    assert img_resp.content[:2] == b"\xff\xd8"  # Valid JPEG magic header


def test_extract_media_rejects_video_without_audio(tmp_path: Path) -> None:
    storage = LocalStorageBackend(tmp_path)
    job_id = str(uuid.uuid4())
    src = tmp_path / "mute.mp4"
    src.write_bytes(b"mute")
    storage.put_file(f"jobs/{job_id}/source.mp4", src)

    job = MediaJob(
        id=uuid.UUID(job_id),
        title="Mute",
        file_path=f"jobs/{job_id}/source.mp4",
        status=JobStatus.EXTRACTING.value,
        progress_pct=10,
    )

    class FakeSyncSession:
        def get(self, model: Any, pk: uuid.UUID) -> MediaJob | None:
            return job

    @contextmanager
    def fake_scope():
        yield FakeSyncSession()

    with (
        patch("app.workers.tasks.sync_session_scope", fake_scope),
        patch("app.workers.tasks.get_storage", return_value=storage),
        patch(
            "app.workers.tasks.probe_media",
            return_value=MediaProbeResult(duration_seconds=10.0, has_video=True, has_audio=False),
        ),
    ):
        with pytest.raises(ValueError, match="no audio stream"):
            tasks._extract_media_work(job_id)
