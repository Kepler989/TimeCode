import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.db.session import get_async_session
from app.main import create_app
from app.models.job import JobStatus, MediaJob, TranscriptSegment
from app.services.asr import (
    SpeakerTurn,
    WordToken,
    align_words_to_speakers,
    diarize_audio,
    transcribe_audio,
)
from app.services.storage import LocalStorageBackend
from app.workers import tasks


def test_align_words_maximum_temporal_overlap_and_gap_fallback() -> None:
    words = [
        WordToken("Welcome", 0.0, 0.6),
        WordToken("everyone", 0.65, 1.2),
        # Crosses boundary: 0.1s in SPEAKER_00, 0.4s in SPEAKER_01 -> SPEAKER_01 wins
        WordToken("thanks", 1.9, 2.4),
        WordToken("for", 2.45, 2.7),
        # Tiny 0.2s gap after SPEAKER_01 turn (within 0.5s tolerance -> SPEAKER_01)
        WordToken("joining.", 3.2, 3.5),
        # Far gap (>0.5s away from any turn -> UNKNOWN)
        WordToken("hello?", 10.0, 10.4),
    ]
    turns = [
        SpeakerTurn(0.0, 2.0, "SPEAKER_00"),
        SpeakerTurn(2.0, 3.0, "SPEAKER_01"),
    ]

    segments = align_words_to_speakers(words, turns)
    assert len(segments) == 3
    assert segments[0].speaker_label == "SPEAKER_00"
    assert segments[0].text == "Welcome everyone"
    assert segments[1].speaker_label == "SPEAKER_01"
    assert segments[1].text == "thanks for joining."
    assert segments[2].speaker_label == "UNKNOWN"
    assert segments[2].text == "hello?"


def test_align_words_splits_on_long_pause_and_duration_cap() -> None:
    words = [
        WordToken("First", 0.0, 0.5),
        WordToken("sentence.", 0.6, 1.0),
        # 2.5s pause > 1.5s triggers new segment for same speaker
        WordToken("Second", 3.5, 4.0),
        WordToken("sentence.", 4.1, 4.5),
        # Exceeds 30s segment span
        WordToken("Later", 34.0, 34.5),
    ]
    turns = [SpeakerTurn(0.0, 40.0, "SPEAKER_00")]

    segments = align_words_to_speakers(words, turns, max_pause=1.5, max_segment_seconds=30.0)
    assert len(segments) == 3
    assert [s.text for s in segments] == ["First sentence.", "Second sentence.", "Later"]


def test_transcribe_and_diarize_parsers(tmp_path: Path) -> None:
    wav = tmp_path / "audio.wav"
    wav.write_bytes(b"RIFF")

    fake_whisper = MagicMock()
    fake_whisper.transcribe.return_value = (
        [
            SimpleNamespace(
                start=0.0,
                end=1.5,
                text=" Hello world ",
                words=[
                    SimpleNamespace(word=" Hello", start=0.0, end=0.5, probability=0.95),
                    SimpleNamespace(word=" world", start=0.6, end=1.2, probability=0.91),
                ],
            )
        ],
        SimpleNamespace(language="en"),
    )
    tokens = transcribe_audio(wav, fake_whisper)
    assert [t.word for t in tokens] == ["Hello", "world"]

    # Test pyannote 4.x DiarizeOutput wrapper compatibility
    fake_annotation = MagicMock()
    fake_annotation.itertracks.return_value = [
        (SimpleNamespace(start=0.0, end=2.0), "track_0", "SPEAKER_00"),
    ]
    fake_pipeline = MagicMock(return_value=SimpleNamespace(speaker_diarization=fake_annotation))
    turns = diarize_audio(wav, fake_pipeline)
    assert turns == [SpeakerTurn(0.0, 2.0, "SPEAKER_00")]


def test_transcribe_and_diarize_task_idempotent(tmp_path: Path) -> None:
    storage = LocalStorageBackend(tmp_path)
    job_id = str(uuid.uuid4())
    wav = tmp_path / "sample.wav"
    wav.write_bytes(b"RIFFdata")
    storage.put_file(f"jobs/{job_id}/audio.wav", wav)

    persisted: list[TranscriptSegment] = []

    class FakeSyncSession:
        def execute(self, stmt: Any) -> MagicMock:
            persisted.clear()
            return MagicMock()

        def add_all(self, rows: list[TranscriptSegment]) -> None:
            persisted.extend(rows)

    @contextmanager
    def fake_scope():
        yield FakeSyncSession()

    with (
        patch("app.workers.tasks.sync_session_scope", fake_scope),
        patch("app.workers.tasks.get_storage", return_value=storage),
        patch("app.workers.tasks.get_whisper_model", return_value=MagicMock()),
        patch("app.workers.tasks.get_diarization_pipeline", return_value=None),
        patch(
            "app.workers.tasks.transcribe_audio",
            return_value=[WordToken("Testing", 0.0, 0.5), WordToken("ASR", 0.6, 1.0)],
        ),
        patch("app.workers.tasks.diarize_audio", return_value=[]),
    ):
        res1 = tasks._transcribe_and_diarize_work(job_id)
        res2 = tasks._transcribe_and_diarize_work(job_id)

    assert res1["segments"] == 1
    assert res2["segments"] == 1
    assert len(persisted) == 1
    assert persisted[0].speaker_label == "SPEAKER_00"
    assert persisted[0].text == "Testing ASR"


def test_transcript_endpoint() -> None:
    app = create_app()
    job_id = uuid.uuid4()
    job = MediaJob(
        id=job_id,
        title="Sync",
        file_path=f"jobs/{job_id}/source.wav",
        status=JobStatus.COMPLETED.value,
        progress_pct=100,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    seg = TranscriptSegment(
        id=1,
        job_id=job_id,
        speaker_label="SPEAKER_01",
        start_time=5.2,
        end_time=9.8,
        text="Let us ship Slice 4.",
    )

    class FakeAsyncSession:
        async def get(self, model: Any, pk: uuid.UUID) -> MediaJob | None:
            return job if pk == job_id else None

        async def execute(self, stmt: Any) -> MagicMock:
            res = MagicMock()
            res.scalars.return_value.all.return_value = [seg]
            return res

    async def override_session():
        yield FakeAsyncSession()

    app.dependency_overrides[get_async_session] = override_session
    client = TestClient(app)
    resp = client.get(f"/api/v1/jobs/{job_id}/transcript?speaker=SPEAKER_01")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 1
    assert body[0]["speaker_label"] == "SPEAKER_01"
    assert body[0]["text"] == "Let us ship Slice 4."
