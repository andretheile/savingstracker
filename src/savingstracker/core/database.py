"""Async database engine, lazy session factory, and ORM model registry helper."""

from __future__ import annotations

import importlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from savingstracker.config import get_settings
from savingstracker.db import asyncpg_server_settings, normalize_asyncpg_url

_MODEL_MODULES: tuple[str, ...] = (
    "savingstracker.accounts.models",
    "savingstracker.auth.models",
    "savingstracker.banking.models",
    "savingstracker.classification.models",
    "savingstracker.insights.models",
    "savingstracker.kpis.models",
    "savingstracker.projections.models",
    "savingstracker.scheduler.models",
    "savingstracker.transactions.models",
    "savingstracker.users.models",
)


def import_all_models() -> None:
    """Import every ORM model module so SQLAlchemy relationships resolve cleanly."""
    for module_name in _MODEL_MODULES:
        importlib.import_module(module_name)


def build_async_engine(
    url: str | None = None,
    *,
    use_null_pool: bool = False,
    echo: bool | None = None,
) -> AsyncEngine:
    """Create an async SQLAlchemy engine honoring ``PGOPTIONS`` and schema settings."""
    cfg = get_settings()
    raw_url = (url or cfg.effective_database_url).strip()
    clean_url, _ = normalize_asyncpg_url(raw_url)

    engine_kwargs: dict[str, Any] = {
        "echo": cfg.debug if echo is None else echo,
    }
    if "sqlite" in clean_url:
        engine_kwargs["connect_args"] = {"check_same_thread": False}
    else:
        server_settings = asyncpg_server_settings(raw_url)
        if server_settings:
            engine_kwargs["connect_args"] = {"server_settings": server_settings}
        if use_null_pool:
            engine_kwargs["poolclass"] = NullPool
        else:
            engine_kwargs.update(
                {
                    "pool_size": cfg.db_pool_size,
                    "max_overflow": cfg.db_max_overflow,
                    "pool_pre_ping": True,
                }
            )

    return create_async_engine(clean_url, **engine_kwargs)


# Lazily initialized on first access so importing this module (e.g. during `db migrate`)
# never eagerly parses DATABASE_URL or constructs an async engine.
engine: AsyncEngine | None = None
async_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    """Return the shared async engine, creating it lazily on first use."""
    global engine  # noqa: PLW0603
    if engine is None:
        cfg = get_settings()
        engine = build_async_engine(cfg.effective_database_url, echo=cfg.debug)
    return engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the shared async session factory, creating it lazily on first use."""
    global async_session_factory  # noqa: PLW0603
    if async_session_factory is None:
        async_session_factory = async_sessionmaker(
            get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
        )
    return async_session_factory


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency — yields an async DB session, auto-closes on exit."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def get_standalone_session() -> AsyncGenerator[AsyncSession, None]:
    """Context manager for use outside FastAPI (Celery tasks, scripts)."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def open_cli_session(
    url: str | None = None,
) -> AsyncGenerator[AsyncSession, None]:
    """Open a fresh async session from current env vars (with NullPool) for CLI commands."""
    import_all_models()
    cli_engine = build_async_engine(url, use_null_pool=True, echo=False)
    factory = async_sessionmaker(cli_engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise
    finally:
        await cli_engine.dispose()


async def ensure_schema() -> None:
    """Add columns that create_all will not apply to an existing SQLite/Postgres DB."""
    from sqlalchemy import inspect, text

    async with get_engine().begin() as conn:

        def column_names(sync_conn, table: str) -> set[str]:
            insp = inspect(sync_conn)
            if not insp.has_table(table):
                return set()
            return {c["name"] for c in insp.get_columns(table)}

        dialect = conn.engine.dialect.name
        bool_false = "FALSE" if dialect == "postgresql" else "0"
        bool_true = "TRUE" if dialect == "postgresql" else "1"

        cols = await conn.run_sync(lambda c: column_names(c, "transactions"))
        if cols and "exclude_from_totals" not in cols:
            await conn.execute(
                text(
                    "ALTER TABLE transactions ADD COLUMN exclude_from_totals "
                    f"BOOLEAN DEFAULT {bool_false} NOT NULL"
                )
            )

        acc_cols = await conn.run_sync(lambda c: column_names(c, "accounts"))
        if acc_cols and "include_in_household" not in acc_cols:
            await conn.execute(
                text(
                    "ALTER TABLE accounts ADD COLUMN include_in_household "
                    f"BOOLEAN DEFAULT {bool_true} NOT NULL"
                )
            )
        if acc_cols and "is_depot" not in acc_cols:
            await conn.execute(
                text(
                    "ALTER TABLE accounts ADD COLUMN is_depot "
                    f"BOOLEAN DEFAULT {bool_false} NOT NULL"
                )
            )

        if acc_cols and "securities_value" not in acc_cols:
            await conn.execute(text("ALTER TABLE accounts ADD COLUMN securities_value NUMERIC(14, 2)"))
        if acc_cols and "securities_value_at" not in acc_cols:
            ts_type = "TIMESTAMPTZ" if dialect == "postgresql" else "DATETIME"
            await conn.execute(text(f"ALTER TABLE accounts ADD COLUMN securities_value_at {ts_type}"))

        bank_cols = await conn.run_sync(lambda c: column_names(c, "bank_connections"))
        if bank_cols and "pin_encrypted" not in bank_cols:
            await conn.execute(
                text("ALTER TABLE bank_connections ADD COLUMN pin_encrypted TEXT")
            )
        if bank_cols and "session_state_encrypted" not in bank_cols:
            await conn.execute(
                text("ALTER TABLE bank_connections ADD COLUMN session_state_encrypted TEXT")
            )
        if bank_cols:
            from savingstracker.banking.banks import LEGACY_FINTS_URLS

            for old, new in LEGACY_FINTS_URLS.items():
                await conn.execute(
                    text(
                        "UPDATE bank_connections SET fints_url = :new "
                        "WHERE fints_url = :old OR fints_url = :old_slash"
                    ),
                    {"new": new, "old": old, "old_slash": old + "/"},
                )

        user_cols = await conn.run_sync(lambda c: column_names(c, "users"))
        user_alters = {
            "telegram_bot_token_encrypted": "TEXT",
            "telegram_bot_username": "VARCHAR(255)",
            "telegram_bot_name": "VARCHAR(255)",
            "telegram_allowed_user_ids": "VARCHAR(512) DEFAULT '' NOT NULL",
            "telegram_allowed_chat_ids": "VARCHAR(512) DEFAULT '' NOT NULL",
            "openrouter_api_key_encrypted": "TEXT",
            "openrouter_model": "VARCHAR(128)",
        }
        for col, ddl in user_alters.items():
            if user_cols and col not in user_cols:
                await conn.execute(text(f"ALTER TABLE users ADD COLUMN {col} {ddl}"))


async def dispose_engine() -> None:
    """Gracefully close all connections on shutdown."""
    global engine, async_session_factory  # noqa: PLW0603
    if engine is not None:
        await engine.dispose()
        engine = None
    async_session_factory = None
