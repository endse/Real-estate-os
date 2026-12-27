"""Database access. Every query about a tenant's data runs inside tenant()."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine


class Database:
    def __init__(self, url: str) -> None:
        self._engine: AsyncEngine = create_async_engine(url, pool_pre_ping=True, pool_size=10)

    @asynccontextmanager
    async def tenant(self, org_id: UUID) -> AsyncIterator[AsyncConnection]:
        """One transaction in which row-level security shows only this organisation.

        Commits on success and rolls back on any exception. The tenant setting is local to the
        transaction, so it cannot leak to the next user of a pooled connection.
        """
        async with self._engine.begin() as connection:
            await connection.execute(
                text("SELECT set_config('app.org_id', :org, true)"), {"org": str(org_id)}
            )
            yield connection

    @asynccontextmanager
    async def anonymous(self) -> AsyncIterator[AsyncConnection]:
        """Before the tenant is known. Only the auth_* and org_for_line functions return data."""
        async with self._engine.begin() as connection:
            yield connection

    async def dispose(self) -> None:
        await self._engine.dispose()
