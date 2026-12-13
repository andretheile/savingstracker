"""FastAPI dependency providers."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from savingstracker.core.database import get_session_factory

# Optional override hook for tests (`patch("savingstracker.core.dependencies.async_session_factory", ...)`).
async_session_factory: Any = None


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async database session for a single request lifecycle."""
    factory = async_session_factory or get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
