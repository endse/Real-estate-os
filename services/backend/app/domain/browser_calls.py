"""Calls an admin makes to the agent from the CRM: the one-time token that admits each."""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.common import DomainError
from app.domain.phones import normalize_phone
from app.domain.visits import org_timezone

TOKEN_TTL = timedelta(seconds=60)
DAILY_LIMIT = 50
MAX_CALL_SECONDS = 300


@dataclass(frozen=True)
class Token:
    token: str
    expires_at: datetime

    def __repr__(self) -> str:  # never the token
        return "Token()"


@dataclass(frozen=True)
class Redeemed:
    phone: str | None


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).digest()


async def create_token(
    connection: AsyncConnection, org_id: UUID, user_id: UUID, phone: str | None, now: datetime
) -> Token:
    """At most DAILY_LIMIT per organisation per day in its timezone."""
    number = normalize_phone(phone) if phone and phone.strip() else None
    # Requests of one organisation take turns, so the count below cannot be overtaken.
    await connection.execute(
        text("SELECT 1 FROM organizations WHERE id = :org FOR NO KEY UPDATE"), {"org": org_id}
    )
    zone = await org_timezone(connection, org_id)
    today = now.astimezone(zone).date()
    made = await connection.scalar(
        text(
            "SELECT count(*) FROM browser_call_tokens WHERE org_id = :org"
            " AND created_at >= :since AND created_at < :until"
        ),
        {
            "org": org_id,
            "since": datetime.combine(today, time.min, zone),
            "until": datetime.combine(today + timedelta(days=1), time.min, zone),
        },
    )
    if made >= DAILY_LIMIT:
        raise DomainError("rate_limited", "Too many test calls today. Try again tomorrow.")
    token = secrets.token_urlsafe(32)
    expires_at = now + TOKEN_TTL
    await connection.execute(
        text(
            "INSERT INTO browser_call_tokens (org_id, user_id, phone_e164, token_hash,"
            " created_at, expires_at) VALUES (:org, :user, :phone, :hash, :now, :expires)"
        ),
        {
            "org": org_id,
            "user": user_id,
            "phone": number,
            "hash": _hash(token),
            "now": now,
            "expires": expires_at,
        },
    )
    return Token(token, expires_at)


async def find_token(connection: AsyncConnection, token: str) -> tuple[UUID, UUID] | None:
    """(org_id, token_id), before the organisation is known."""
    row = (
        await connection.execute(
            text("SELECT org_id, token_id FROM find_browser_call_token(:hash)"),
            {"hash": _hash(token)},
        )
    ).one_or_none()
    return None if row is None else (row.org_id, row.token_id)


async def redeem(
    connection: AsyncConnection, org_id: UUID, token_id: UUID, now: datetime
) -> Redeemed | None:
    """Uses a token once. None means refuse the call."""
    params = {"org": org_id, "id": token_id, "now": now}
    # Locked, so that a deactivation or demotion cannot slip in before the call is created.
    admin = await connection.scalar(
        text(
            "SELECT u.id FROM users u JOIN browser_call_tokens t"
            " ON t.org_id = u.org_id AND t.user_id = u.id"
            " WHERE t.org_id = :org AND t.id = :id AND u.active AND u.role = 'admin'"
            " FOR SHARE OF u"
        ),
        params,
    )
    if admin is None:
        return None
    # A second connection waits for this row, then finds it used.
    row = (
        await connection.execute(
            text(
                "UPDATE browser_call_tokens SET used_at = :now WHERE org_id = :org AND id = :id"
                " AND used_at IS NULL AND expires_at > :now RETURNING phone_e164"
            ),
            params,
        )
    ).one_or_none()
    return None if row is None else Redeemed(row.phone_e164)


async def link_call(
    connection: AsyncConnection, org_id: UUID, token_id: UUID, call_id: UUID
) -> None:
    await connection.execute(
        text("UPDATE browser_call_tokens SET call_id = :call WHERE org_id = :org AND id = :id"),
        {"call": call_id, "org": org_id, "id": token_id},
    )
