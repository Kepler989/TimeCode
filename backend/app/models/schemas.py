import uuid
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database: Literal["ok", "error"]
    pgvector: Literal["ok", "error"]
    redis: Literal["ok", "error"]
    detail: str | None = None


class ChapterItem(BaseModel):
    title: str
    start_time: float = Field(ge=0.0)
    end_time: float = Field(ge=0.0)
    summary: str


class ActionItem(BaseModel):
    task: str
    assignee: str | None = None
    timestamp: float | None = Field(default=None, ge=0.0)


class JobSummaryOutput(BaseModel):
    executive_summary: str
    chapters: list[ChapterItem] = Field(default_factory=list)
    action_items: list[ActionItem] = Field(default_factory=list)


class JobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    file_path: str
    duration_seconds: float | None
    status: str
    progress_pct: int
    summary_json: JobSummaryOutput | None = None
    error_log: str | None = None
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def media_type(self) -> Literal["video", "audio"]:
        ext = Path(self.file_path).suffix.lower()
        return "audio" if ext in {".mp3", ".wav"} else "video"


class JobListResponse(BaseModel):
    items: list[JobResponse]
    total: int


class SlideKeyframeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job_id: uuid.UUID
    timestamp: float
    image_path: str
    image_url: str
    phash: str | None = None
    ocr_text: str | None = None
    ocr_confidence: float | None = None


class TranscriptSegmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job_id: uuid.UUID
    speaker_label: str
    start_time: float
    end_time: float
    text: str


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    job_id: uuid.UUID | None = None
    limit: int = Field(default=10, ge=1, le=30)
    include_answer: bool = False


class SearchHit(BaseModel):
    chunk_id: int
    job_id: uuid.UUID
    job_title: str
    start_time: float
    end_time: float
    speakers: list[str]
    content: str
    snippet: str
    score: float
    match_type: Literal["hybrid", "semantic", "keyword"]
    slide_image_url: str | None = None


class SearchResponse(BaseModel):
    query: str
    mode: Literal["hybrid", "keyword_only"]
    answer: str | None = None
    hits: list[SearchHit]
