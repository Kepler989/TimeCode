# syntax=docker/dockerfile:1

FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app

WORKDIR /app

COPY pyproject.toml ./
RUN pip install --upgrade pip && pip install .

# --- FastAPI & Flower target (lean, no ML weights) ---
FROM base AS api
# shortcut: upgrade redis>=6.1 for kombu 5.7 post-base to preserve cached 7.28GB worker ML layer; bump in pyproject.toml on next clean build
RUN pip install --upgrade "redis>=6.1.0,<8.0.0"
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

# --- Celery Worker target (FFmpeg + Tesseract + optional ML extras) ---
FROM base AS worker
ARG INSTALL_ML=false

RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg \
      tesseract-ocr \
      libgl1 \
      libglib2.0-0 \
      libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# shortcut: pass INSTALL_ML=true once Slices 3-5 ML workers are enabled to avoid multi-GB builds in early slices
RUN if [ "$INSTALL_ML" = "true" ]; then pip install ".[ml]"; fi
RUN pip install --upgrade "redis>=6.1.0,<8.0.0"

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
CMD ["celery", "-A", "app.workers.celery_app:celery_app", "worker", "--loglevel=info", "--concurrency=1", "--max-tasks-per-child=50"]
