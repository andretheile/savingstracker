"""FastAPI dependency providers."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Annotated, Any

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from savingstracker.core.database import get_session_factory

# Optional override hook for tests (`patch("savingstracker.core.dependencies.async_session_factory", ...)`).
async_session_factory: Any = None


async def db_session() -> AsyncGenerator[AsyncSession, None]:
    """Open a session, and save its changes at the end."""
    factory = async_session_factory or get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_db(
    session: Annotated[AsyncSession, Depends(db_session, scope="function")],
) -> AsyncSession:
    """The database session of a request. Its changes are saved before the answer leaves.

    Without `scope="function"` FastAPI answers first. The page would load its numbers again before
    the change is stored, and a change that can't be stored would be reported as done.
    """
    return session
