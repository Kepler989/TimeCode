from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import Engine, create_engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

_SSL_REQUIRED_MODES = {"require", "verify-ca", "verify-full", "prefer"}

_async_engine: AsyncEngine | None = None
_async_session_factory: async_sessionmaker[AsyncSession] | None = None
_sync_engine: Engine | None = None
_sync_session_factory: sessionmaker[Session] | None = None


def normalize_db_url(
    raw_url: str,
    driver: Literal["asyncpg", "psycopg"],
    *,
    pooled: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Normalize Postgres URLs for asyncpg or psycopg with Neon PgBouncer compatibility."""
    parts = urlsplit(raw_url.strip())
    scheme = parts.scheme.lower()
    if scheme not in {
        "postgres",
        "postgresql",
        "postgresql+asyncpg",
        "postgresql+psycopg",
        "postgresql+psycopg2",
    }:
        raise ValueError(f"Unsupported database URL scheme: {parts.scheme!r}")

    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    connect_args: dict[str, Any] = {}

    if driver == "asyncpg":
        filtered_pairs: list[tuple[str, str]] = []
        for k, v in query_pairs:
            kl = k.lower()
            if kl == "sslmode":
                if v.lower() in _SSL_REQUIRED_MODES:
                    connect_args["ssl"] = "require"
            elif kl == "channel_binding":
                # asyncpg does not accept libpq's channel_binding kwarg
                continue
            else:
                filtered_pairs.append((k, v))
        if pooled:
            # Neon -pooler runs PgBouncer transaction pooling; prepared statements must be off
            connect_args["statement_cache_size"] = 0
        query = urlencode(filtered_pairs)
    else:
        query = urlencode(query_pairs)
        if pooled:
            connect_args["prepare_threshold"] = None

    normalized = urlunsplit(
        (f"postgresql+{driver}", parts.netloc, parts.path, query, parts.fragment)
    )
    return normalized, connect_args


def get_async_engine() -> AsyncEngine:
    global _async_engine
    if _async_engine is None:
        settings = get_settings()
        url, connect_args = normalize_db_url(settings.database_url, "asyncpg", pooled=True)
        _async_engine = create_async_engine(
            url,
            connect_args=connect_args,
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=10,
            pool_recycle=300,
        )
    return _async_engine


def get_async_session_factory() -> async_sessionmaker[AsyncSession]:
    global _async_session_factory
    if _async_session_factory is None:
        _async_session_factory = async_sessionmaker(
            bind=get_async_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
        )
    return _async_session_factory


async def get_async_session() -> AsyncIterator[AsyncSession]:
    async with get_async_session_factory()() as session:
        yield session


def get_sync_engine() -> Engine:
    global _sync_engine
    if _sync_engine is None:
        settings = get_settings()
        url, connect_args = normalize_db_url(settings.database_url, "psycopg", pooled=True)
        _sync_engine = create_engine(
            url,
            connect_args=connect_args,
            pool_pre_ping=True,
            pool_size=3,
            max_overflow=5,
            pool_recycle=300,
        )
    return _sync_engine


def get_sync_session_factory() -> sessionmaker[Session]:
    global _sync_session_factory
    if _sync_session_factory is None:
        _sync_session_factory = sessionmaker(
            bind=get_sync_engine(),
            class_=Session,
            expire_on_commit=False,
        )
    return _sync_session_factory


@contextmanager
def sync_session_scope() -> Iterator[Session]:
    session = get_sync_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


async def dispose_async_engine() -> None:
    global _async_engine, _async_session_factory
    if _async_engine is not None:
        await _async_engine.dispose()
        _async_engine = None
        _async_session_factory = None


def dispose_sync_engine() -> None:
    global _sync_engine, _sync_session_factory
    if _sync_engine is not None:
        _sync_engine.dispose()
        _sync_engine = None
        _sync_session_factory = None
