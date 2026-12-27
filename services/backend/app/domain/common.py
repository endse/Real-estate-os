"""Shared by every domain module.

Domain functions take an open connection from Database.tenant(), so one transaction can cover
several of them, plus the org_id for inserts. They never commit.
"""

import json
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


class DomainError(Exception):
    """A business rule said no. The message is safe to show to users and to the voice model."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class NotFound(DomainError):
    def __init__(self, what: str) -> None:
        super().__init__("not_found", f"{what} not found.")


@dataclass(frozen=True)
class Actor:
    """Who is making a change. An AI actor acts for a call, a user actor for a login."""

    type: Literal["user", "ai", "system"]
    user_id: UUID | None = None
    call_id: UUID | None = None


async def record_activity(
    connection: AsyncConnection,
    org_id: UUID,
    lead_id: UUID,
    actor: Actor,
    kind: str,
    summary: str,
    data: dict[str, Any] | None = None,
) -> None:
    """Adds to the lead's timeline, which salespeople read."""
    await connection.execute(
        text(
            "INSERT INTO activities (org_id, lead_id, actor_type, actor_user_id, kind, summary,"
            " data) VALUES (:org, :lead, :type, :user, :kind, :summary, CAST(:data AS jsonb))"
        ),
        {
            "org": org_id,
            "lead": lead_id,
            "type": actor.type,
            "user": actor.user_id,
            "kind": kind,
            "summary": summary,
            "data": json.dumps(data or {}, default=str),
        },
    )


async def record_audit(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    action: str,
    target_type: str,
    target_id: object = None,
    data: dict[str, Any] | None = None,
) -> None:
    """Security-relevant history: logins, user changes, imports, exports. No secrets in data."""
    await connection.execute(
        text(
            "INSERT INTO audit_logs (org_id, actor_user_id, action, target_type, target_id, data)"
            " VALUES (:org, :user, :action, :type, :target, CAST(:data AS jsonb))"
        ),
        {
            "org": org_id,
            "user": actor.user_id,
            "action": action,
            "type": target_type,
            "target": None if target_id is None else str(target_id),
            "data": json.dumps(data or {}, default=str),
        },
    )
