from logging.config import fileConfig

from sqlalchemy import create_engine, pool

import app.models.job  # noqa: F401 — registers all ORM tables on Base.metadata
from alembic import context
from app.core.config import get_settings
from app.db.base import Base
from app.db.session import normalize_db_url

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _get_direct_url() -> tuple[str, dict]:
    settings = get_settings()
    return normalize_db_url(settings.alembic_database_url, "psycopg", pooled=False)


def run_migrations_offline() -> None:
    url, _ = _get_direct_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url, connect_args = _get_direct_url()
    connectable = create_engine(
        url,
        connect_args=connect_args,
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()

    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
