import logging
from typing import Any

from celery import Celery
from celery.signals import worker_process_init, worker_process_shutdown

from app.core.config import get_settings
from app.db.session import dispose_sync_engine

logger = logging.getLogger(__name__)


class ModelRegistry:
    """Fork-safe per-worker-process lazy ML model holder (init via worker_process_init)."""

    def __init__(self) -> None:
        self._models: dict[str, Any] = {}

    def get_or_load(self, name: str, loader: Any) -> Any:
        if name not in self._models:
            logger.info("Loading ML model %r into worker process", name)
            self._models[name] = loader()
        return self._models[name]

    def clear(self) -> None:
        self._models.clear()


_model_registry: ModelRegistry | None = None


def get_model_registry() -> ModelRegistry:
    global _model_registry
    if _model_registry is None:
        _model_registry = ModelRegistry()
    return _model_registry


def _create_celery_app() -> Celery:
    settings = get_settings()
    app = Celery(
        "speech_recog",
        broker=settings.redis_url,
        backend=settings.redis_url,
        include=["app.workers.tasks"],
    )
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        # Strict OOM / fault-tolerance guardrails
        worker_prefetch_multiplier=1,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_allow_error_cb_on_chord_header=True,
        result_expires=86400,
        broker_connection_retry_on_startup=True,
    )
    return app


celery_app = _create_celery_app()


def get_whisper_model() -> Any:
    from app.services.asr import load_whisper_model

    return get_model_registry().get_or_load("whisper", lambda: load_whisper_model(get_settings()))


def get_diarization_pipeline() -> Any | None:
    from app.services.asr import load_diarization_pipeline

    return get_model_registry().get_or_load(
        "pyannote", lambda: load_diarization_pipeline(get_settings())
    )


def get_ocr_engine() -> Any | None:
    from app.services.ocr import load_ocr_engine

    return get_model_registry().get_or_load("ocr", load_ocr_engine)


@worker_process_init.connect
def _on_worker_process_init(**_: Any) -> None:
    global _model_registry
    # Dispose any inherited DB sockets and initialize a fresh per-process model registry post-fork
    dispose_sync_engine()
    _model_registry = ModelRegistry()
    preload = get_settings().preload_models_set
    if "whisper" in preload:
        get_whisper_model()
    if "pyannote" in preload:
        get_diarization_pipeline()
    if "ocr" in preload:
        get_ocr_engine()
    logger.info(
        "Initialized fork-safe ModelRegistry for Celery worker process (preloaded=%s)",
        sorted(preload),
    )


@worker_process_shutdown.connect
def _on_worker_process_shutdown(**_: Any) -> None:
    if _model_registry is not None:
        _model_registry.clear()
    dispose_sync_engine()
