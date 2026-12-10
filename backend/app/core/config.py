from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database (Neon pooled for runtime, direct for Alembic)
    database_url: str = "postgresql://postgres:postgres@localhost:5432/speech_recog"
    database_url_direct: str | None = None

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # Storage
    storage_backend: Literal["local", "s3"] = "local"
    local_storage_dir: str = "/data/media"
    max_upload_mb: int = 2048
    s3_bucket: str = ""
    s3_region: str = "us-east-1"
    s3_endpoint_url: str = ""
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""

    # Celery / Worker
    celery_concurrency: int = 1
    worker_preload_models: str = ""

    # Stage 1: FFmpeg & Slide Dedup
    scene_threshold: float = 0.3
    phash_threshold: int = 6

    # Stage 2A: ASR & Diarization
    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    hf_token: str = ""
    allow_no_diarization: bool = False

    # Stage 2B: Slide OCR
    ocr_min_confidence: float = 0.65

    # Stage 3: Temporal Fusion
    chunk_window_seconds: int = 75
    chunk_overlap_seconds: int = 15

    # Stage 4: Embeddings & LLM ($0 defaults: Gemini free tier or local Ollama)
    llm_provider: Literal["gemini", "openai", "ollama"] = "gemini"
    llm_api_key: str = ""
    llm_model: str = "gemini-2.0-flash"
    embedding_model: str = "gemini-embedding-001"
    embedding_dim: int = 768
    ollama_base_url: str = "http://host.docker.internal:11434"

    # API
    cors_origins: str = "http://localhost:3000"
    log_level: str = "INFO"

    @property
    def alembic_database_url(self) -> str:
        return self.database_url_direct or self.database_url

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def preload_models_set(self) -> set[str]:
        return {m.strip().lower() for m in self.worker_preload_models.split(",") if m.strip()}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
