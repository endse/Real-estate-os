"""Database fixtures. Start Postgres first: docker compose up -d --wait postgres.

Every test makes its own organisation and nothing is truncated, so runs can overlap safely.
"""

import os
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.db import Database

HOST = os.environ.get("TEST_DATABASE_HOST", "127.0.0.1:5433")
APP_URL = f"postgresql+asyncpg://app_user:local-dev-only@{HOST}/realestate_test"
OWNER_URL = f"postgresql+asyncpg://realestate_owner:local-dev-only@{HOST}/realestate_test"


@dataclass(frozen=True)
class Org:
    id: UUID
    slug: str
    admin_id: UUID
    sales_id: UUID
    phone_line: str


@pytest.fixture(scope="session")
def migrated() -> None:
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.attributes["url"] = OWNER_URL
    command.upgrade(config, "head")


@pytest.fixture
async def owner(migrated: None) -> AsyncIterator[AsyncEngine]:
    """Bypasses row-level security. For test setup and for checking what is really stored."""
    engine = create_async_engine(OWNER_URL, poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def db(migrated: None) -> AsyncIterator[Database]:
    """What the app uses: the restricted role."""
    database = Database(APP_URL)
    yield database
    await database.dispose()


@pytest.fixture
def make_org(owner: AsyncEngine) -> Callable[[], Awaitable[Org]]:
    """Creates an organisation, open 10:00-18:00 IST daily, with one admin and one salesperson.

    Only the salesperson takes visits. Their password hashes are not usable for logging in.
    """

    async def create() -> Org:
        tag = secrets.token_hex(6)
        async with owner.begin() as connection:
            org_id = await connection.scalar(
                text("INSERT INTO organizations (name, slug) VALUES (:n, :s) RETURNING id"),
                {"n": f"Org {tag}", "s": f"org-{tag}"},
            )
            # Earlier runs leave their lines behind, so a random one may be taken.
            line = None
            while line is None:
                line = await connection.scalar(
                    text(
                        "INSERT INTO phone_lines (e164, org_id) VALUES (:line, :org)"
                        " ON CONFLICT DO NOTHING RETURNING e164"
                    ),
                    {"line": f"+9180{secrets.randbelow(10**8):08d}", "org": org_id},
                )
            ids = {}
            for role in ("admin", "sales"):
                ids[role] = await connection.scalar(
                    text(
                        "INSERT INTO users (org_id, email, full_name, role, password_hash,"
                        " takes_visits) VALUES (:org, :email, :name, :role, '!', :visits)"
                        " RETURNING id"
                    ),
                    {
                        "org": org_id,
                        "email": f"{role}-{tag}@example.test",
                        "name": f"{role.title()} {tag}",
                        "role": role,
                        "visits": role == "sales",
                    },
                )
            await connection.execute(
                text(
                    "INSERT INTO visit_hours (org_id, weekday, opens, closes)"
                    " SELECT :org, day, '10:00', '18:00' FROM generate_series(0, 6) day"
                ),
                {"org": org_id},
            )
        return Org(org_id, f"org-{tag}", ids["admin"], ids["sales"], line)

    return create
