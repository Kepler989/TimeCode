import json
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from PIL import Image

from app.core.config import Settings
from app.models.job import JobStatus, KnowledgeChunk, MediaJob, SlideKeyframe, TranscriptSegment
from app.services.fusion import FusedChunkData, build_fused_chunks
from app.services.llm import answer_question, embed_texts, synthesize_summary
from app.services.ocr import OCRBlock, extract_text_from_slide, filter_and_clean_ocr_blocks
from app.services.storage import LocalStorageBackend
from app.workers import tasks


def test_ocr_confidence_filtering_and_paddle_to_tesseract_fallback(tmp_path: Path) -> None:
    blocks = [
        OCRBlock("Architecture Overview", 0.94),
        OCRBlock("noisy watermark", 0.42),
        OCRBlock("|", 0.99),  # single-symbol noise dropped
        OCRBlock("pgvector HNSW index", 88.0),  # 0-100 scale normalized -> 0.88
    ]
    res = filter_and_clean_ocr_blocks(blocks, min_confidence=0.65)
    assert res.text == "Architecture Overview\npgvector HNSW index"
    assert res.confidence == pytest.approx(0.91, abs=1e-3)

    img_path = tmp_path / "slide.jpg"
    Image.new("RGB", (100, 50), (255, 255, 255)).save(img_path, format="JPEG")

    # PaddleOCR 3.x predict() output parsed cleanly
    fake_paddle_v3 = MagicMock(spec=["predict"])
    fake_paddle_v3.predict.return_value = [
        {"rec_texts": ["Distributed Consensus", "blur"], "rec_scores": [0.95, 0.30]}
    ]
    paddle_res = extract_text_from_slide(img_path, engine=fake_paddle_v3, min_confidence=0.65)
    assert paddle_res.text == "Distributed Consensus"
    assert paddle_res.confidence == 0.95

    # PaddleOCR 2.x ocr() output also supported
    fake_paddle_v2 = MagicMock(spec=["ocr"])
    fake_paddle_v2.ocr.return_value = [
        [
            [[[0, 0], [10, 0], [10, 10], [0, 10]], ("Legacy Slide", 0.91)],
        ]
    ]
    assert extract_text_from_slide(img_path, engine=fake_paddle_v2).text == "Legacy Slide"

    # When PaddleOCR raises, automatically falls back to Tesseract
    broken_paddle = MagicMock(spec=["predict"])
    broken_paddle.predict.side_effect = RuntimeError("paddle segfault")
    with patch(
        "app.services.ocr._run_tesseract",
        return_value=[OCRBlock("Fallback Slide Text", 0.86)],
    ):
        fallback_res = extract_text_from_slide(img_path, engine=broken_paddle, min_confidence=0.65)
    assert fallback_res.text == "Fallback Slide Text"
    assert fallback_res.confidence == 0.86


def test_temporal_fusion_sliding_windows_and_slide_carry_forward() -> None:
    segments = [
        SimpleNamespace(speaker_label="SPEAKER_00", start_time=0.0, end_time=35.0, text="Intro."),
        SimpleNamespace(
            speaker_label="SPEAKER_01", start_time=36.0, end_time=72.0, text="Details on sharding."
        ),
        SimpleNamespace(
            speaker_label="SPEAKER_00",
            start_time=74.0,
            end_time=125.0,
            text="Latency benchmarks.",
        ),
        SimpleNamespace(
            speaker_label="SPEAKER_01",
            start_time=126.0,
            end_time=155.0,
            text="Action items wrap up.",
        ),
    ]
    slides = [
        SimpleNamespace(timestamp=0.0, ocr_text="Slide 1: Sharding Overview"),
        SimpleNamespace(timestamp=90.0, ocr_text="Slide 2: P99 Latency Chart"),
    ]

    chunks = build_fused_chunks(segments, slides, window_seconds=75.0, overlap_seconds=15.0)
    assert len(chunks) >= 2
    # Window 1 includes Slide 1 and both speakers
    assert "Slide 1: Sharding Overview" in chunks[0].content
    assert chunks[0].speakers == ["SPEAKER_00", "SPEAKER_01"]
    # Later window starting after 0s still carries forward prior active slide + new Slide 2
    assert any("Slide 2: P99 Latency Chart" in c.content for c in chunks)
    # Overlapping coverage: second window starts before first window ended
    assert chunks[1].start_time < chunks[0].end_time

    # Slide-only recording still yields searchable chunks
    slide_only = build_fused_chunks([], slides, window_seconds=75.0, overlap_seconds=15.0)
    assert len(slide_only) == 2
    assert "Slide 1: Sharding Overview" in slide_only[0].content


def test_gemini_and_ollama_embeddings_and_429_retry() -> None:
    calls = 0

    def gemini_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "rate limit"})
        body = json.loads(request.content)
        reqs = body["requests"]
        assert reqs[0]["outputDimensionality"] == 768
        return httpx.Response(
            200,
            json={"embeddings": [{"values": [0.1] * 768} for _ in reqs]},
        )

    gemini_settings = Settings(
        llm_provider="gemini",
        llm_api_key="free-key",
        embedding_model="gemini-embedding-001",
        embedding_dim=768,
    )
    with httpx.Client(transport=httpx.MockTransport(gemini_handler)) as client:
        vecs = embed_texts(["chunk one", "chunk two"], settings=gemini_settings, client=client)
    assert calls == 2
    assert len(vecs) == 2
    assert len(vecs[0]) == 768

    # Ollama 100% local $0 provider
    def ollama_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/embed"
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={"embeddings": [[0.25] * 768 for _ in body["input"]]},
        )

    ollama_settings = Settings(
        llm_provider="ollama",
        embedding_model="nomic-embed-text",
        embedding_dim=768,
        ollama_base_url="http://ollama.local:11434",
    )
    with httpx.Client(transport=httpx.MockTransport(ollama_handler)) as client:
        local_vecs = embed_texts(["local chunk"], settings=ollama_settings, client=client)
    assert len(local_vecs) == 1
    assert local_vecs[0][0] == 0.25


def test_structured_summary_json_and_rag_answer() -> None:
    summary_payload = {
        "executive_summary": "The team reviewed pgvector HNSW tuning and assigned benchmarks.",
        "chapters": [
            {
                "title": "Vector Index Tuning",
                "start_time": 0.0,
                "end_time": 75.0,
                "summary": "Discussed m=16 and ef_construction=64 parameters.",
            }
        ],
        "action_items": [
            {
                "task": "Run recall benchmark on Neon free tier",
                "assignee": "SPEAKER_01",
                "timestamp": 62.5,
            }
        ],
    }

    def ollama_chat_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("format") == "json":
            # Include markdown fences to verify resilient JSON cleanup on local models
            content = f"```json\n{json.dumps(summary_payload)}\n```"
        else:
            content = "They chose m=16 and ef_construction=64 [00:45]."
        return httpx.Response(200, json={"message": {"content": content}})

    settings = Settings(
        llm_provider="ollama",
        llm_model="llama3.2:3b",
        ollama_base_url="http://ollama.local:11434",
    )
    chunks = [
        FusedChunkData(
            start_time=0.0,
            end_time=75.0,
            speakers=["SPEAKER_00", "SPEAKER_01"],
            content="[00:00 - 01:15]\nSPEAKER_00: Let us set m=16, ef_construction=64.",
        )
    ]

    with httpx.Client(transport=httpx.MockTransport(ollama_chat_handler)) as client:
        summary = synthesize_summary(
            chunks, duration_seconds=75.0, settings=settings, client=client
        )
        rag = answer_question(
            "What HNSW parameters were chosen?",
            [(0.0, 75.0, chunks[0].content)],
            settings=settings,
            client=client,
        )

    assert "pgvector" in summary.executive_summary
    assert len(summary.chapters) == 1
    assert summary.action_items[0].assignee == "SPEAKER_01"
    assert "[00:45]" in rag


def test_stage2b_stage3_stage4_worker_flow(tmp_path: Path) -> None:
    storage = LocalStorageBackend(tmp_path)
    job_id = str(uuid.uuid4())
    job_uuid = uuid.UUID(job_id)

    slide_img = tmp_path / "slide.jpg"
    Image.new("RGB", (64, 64), (255, 255, 255)).save(slide_img, format="JPEG")
    slide_key = f"jobs/{job_id}/slides/frame_0000.jpg"
    storage.put_file(slide_key, slide_img)

    job = MediaJob(
        id=job_uuid,
        title="Demo",
        file_path=f"jobs/{job_id}/source.mp4",
        duration_seconds=60.0,
        status=JobStatus.OCR.value,
        progress_pct=40,
    )
    slide = SlideKeyframe(
        id=1,
        job_id=job_uuid,
        timestamp=2.0,
        image_path=slide_key,
        phash="abcd",
    )
    segment = TranscriptSegment(
        id=1,
        job_id=job_uuid,
        speaker_label="SPEAKER_00",
        start_time=0.0,
        end_time=20.0,
        text="Hybrid search combines pgvector and tsvector.",
    )
    chunks_store: list[KnowledgeChunk] = []

    class FakeSyncSession:
        def get(self, model: Any, pk: uuid.UUID) -> MediaJob | None:
            return job if pk == job_uuid else None

        def execute(self, stmt: Any) -> MagicMock:
            sql = str(stmt)
            res = MagicMock()
            if "FROM slide_keyframes" in sql:
                res.scalars.return_value = [slide]
            elif "FROM transcript_segments" in sql:
                res.scalars.return_value = [segment]
            elif "FROM knowledge_chunks" in sql:
                res.scalars.return_value = chunks_store
            elif "UPDATE slide_keyframes" in sql:
                slide.ocr_text = "Hybrid Search Diagram"
                slide.ocr_confidence = 0.93
            elif "DELETE FROM knowledge_chunks" in sql:
                chunks_store.clear()
            return res

        def add_all(self, rows: list[KnowledgeChunk]) -> None:
            for idx, r in enumerate(rows, start=1):
                r.id = idx
            chunks_store.extend(rows)

    @contextmanager
    def fake_scope():
        yield FakeSyncSession()

    with (
        patch("app.workers.tasks.sync_session_scope", fake_scope),
        patch("app.workers.tasks.get_storage", return_value=storage),
        patch("app.workers.tasks.get_ocr_engine", return_value=None),
        patch(
            "app.workers.tasks.extract_text_from_slide",
            return_value=SimpleNamespace(text="Hybrid Search Diagram", confidence=0.93),
        ),
        patch("app.workers.tasks.embed_texts", return_value=[[0.5] * 768]),
        patch(
            "app.workers.tasks.synthesize_summary",
            return_value=MagicMock(
                model_dump=lambda mode="json": {
                    "executive_summary": "Overview of hybrid search.",
                    "chapters": [],
                    "action_items": [],
                }
            ),
        ),
    ):
        ocr_out = tasks._ocr_slides_work(job_id)
        fuse_out = tasks._fuse_chunks_work(job_id)
        index_out = tasks._synthesize_and_index_work(job_id)

    assert ocr_out["slides_ocr"] == 1
    assert fuse_out["chunks"] == 1
    assert "Hybrid Search Diagram" in chunks_store[0].content
    assert index_out["indexed"] == 1
    assert index_out["summary_json"]["executive_summary"] == "Overview of hybrid search."
