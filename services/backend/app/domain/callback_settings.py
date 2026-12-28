"""An organisation's callback switch and hours, its operator approval and its enquiry forms."""

import json
import secrets
from dataclasses import asdict, dataclass
from datetime import datetime, time
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.common import Actor, DomainError, NotFound, record_audit

MAX_FORM_NAME = 120
MAX_CONSENT_TEXT = 1000
EARLIEST = time(9)
LATEST = time(21)


@dataclass(frozen=True)
class OrgSettings:
    """The defaults are what an organisation without a stored row has."""

    enabled: bool = False
    caller_id: str | None = None
    opens: time = time(10)
    closes: time = time(19)
    weekdays: tuple[int, ...] = (0, 1, 2, 3, 4, 5)
    consent_days: int = 7
    max_attempts: int = 3
    max_concurrent: int = 2


@dataclass(frozen=True)
class Approval:
    id: UUID
    kind: str
    reference: str
    approved_by: str
    valid_from: datetime
    valid_until: datetime


@dataclass(frozen=True)
class Form:
    key: str
    name: str
    consent_text: str
    active: bool


async def read(connection: AsyncConnection, org_id: UUID, *, lock: bool = False) -> OrgSettings:
    """With lock=True, attempts for one organisation start one at a time."""
    suffix = " FOR UPDATE" if lock else ""
    row = (
        await connection.execute(
            text(
                "SELECT enabled, caller_id, opens, closes, weekdays, consent_days, max_attempts,"
                f" max_concurrent FROM callback_settings WHERE org_id = :org{suffix}"
            ),
            {"org": org_id},
        )
    ).one_or_none()
    if row is None:
        return OrgSettings()
    return OrgSettings(**{**row._mapping, "weekdays": tuple(row.weekdays)})


async def ai_calls_on(connection: AsyncConnection, org_id: UUID, mode: str) -> bool:
    """Whether follow-ups can be given to the AI: server mode, organisation switch, caller ID."""
    if mode not in ("dev", "test", "live"):
        return False
    stored = await read(connection, org_id)
    return stored.enabled and stored.caller_id is not None


async def valid_approval(
    connection: AsyncConnection, org_id: UUID, caller_id: str | None, mode: str, now: datetime
) -> Approval | None:
    """`dev` approvals count only in dev mode, `operator` ones only outside it."""
    if caller_id is None or mode == "off":
        return None
    row = (
        await connection.execute(
            text(
                "SELECT id, kind, reference, approved_by, valid_from, valid_until"
                " FROM callback_approvals WHERE org_id = :org AND caller_id = :caller"
                " AND kind = :kind AND revoked_at IS NULL AND valid_from <= :now"
                " AND valid_until > :now ORDER BY valid_until DESC, id LIMIT 1"
            ),
            {
                "org": org_id,
                "caller": caller_id,
                "kind": "dev" if mode == "dev" else "operator",
                "now": now,
            },
        )
    ).one_or_none()
    return None if row is None else Approval(**row._mapping)


async def update(
    connection: AsyncConnection, org_id: UUID, actor: Actor, changes: dict
) -> OrgSettings:
    """`changes` may hold enabled, opens, closes, weekdays and max_attempts."""
    allowed = ("enabled", "opens", "closes", "weekdays", "max_attempts")
    if not set(changes) <= set(allowed):
        raise DomainError("invalid", "That setting cannot be changed.")
    await connection.execute(
        text("INSERT INTO callback_settings (org_id) VALUES (:org) ON CONFLICT DO NOTHING"),
        {"org": org_id},
    )
    current = await read(connection, org_id, lock=True)
    new = OrgSettings(**{**asdict(current), **changes})
    if not (EARLIEST <= new.opens < new.closes <= LATEST):
        raise DomainError("invalid_hours", "Calling hours must be between 09:00 and 21:00.")
    days = sorted(set(new.weekdays))
    if not days or not all(0 <= day <= 6 for day in days):
        raise DomainError("invalid_weekdays", "Choose days from 0 (Monday) to 6 (Sunday).")
    if not 1 <= new.max_attempts <= 3:
        raise DomainError("invalid_attempts", "Attempts must be 1 to 3.")
    await connection.execute(
        text(
            "UPDATE callback_settings SET enabled = :enabled, opens = :opens, closes = :closes,"
            " weekdays = :weekdays, max_attempts = :max_attempts WHERE org_id = :org"
        ),
        {
            "enabled": new.enabled,
            "opens": new.opens,
            "closes": new.closes,
            "weekdays": days,
            "max_attempts": new.max_attempts,
            "org": org_id,
        },
    )
    await record_audit(
        connection,
        org_id,
        actor,
        "callback_settings.updated",
        "callback_settings",
        org_id,
        json.loads(json.dumps(changes, default=str)),
    )
    return await read(connection, org_id)


async def list_forms(connection: AsyncConnection, org_id: UUID) -> list[Form]:
    rows = await connection.execute(
        text(
            "SELECT key, name, consent_text, active FROM enquiry_forms WHERE org_id = :org"
            " ORDER BY created_at, id"
        ),
        {"org": org_id},
    )
    return [Form(**row._mapping) for row in rows]


async def create_form(
    connection: AsyncConnection, org_id: UUID, actor: Actor, name: str, consent_text: str
) -> Form:
    name = " ".join(name.replace("\x00", "").split())
    consent_text = consent_text.replace("\x00", "").strip()
    if not 0 < len(name) <= MAX_FORM_NAME:
        raise DomainError("invalid_name", "Give the form a short name.")
    if not 0 < len(consent_text) <= MAX_CONSENT_TEXT:
        raise DomainError("invalid_consent_text", "Give the consent wording, up to 1000 letters.")
    form = Form(secrets.token_urlsafe(16), name, consent_text, True)
    await connection.execute(
        text(
            "INSERT INTO enquiry_forms (org_id, key, name, consent_text)"
            " VALUES (:org, :key, :name, :consent)"
        ),
        {"org": org_id, "key": form.key, "name": name, "consent": consent_text},
    )
    await record_audit(
        connection, org_id, actor, "enquiry_form.created", "enquiry_form", form.key, {"name": name}
    )
    return form


async def set_form_active(
    connection: AsyncConnection, org_id: UUID, actor: Actor, key: str, active: bool
) -> Form:
    row = (
        await connection.execute(
            text(
                "UPDATE enquiry_forms SET active = :active WHERE org_id = :org AND key = :key"
                " RETURNING key, name, consent_text, active"
            ),
            {"org": org_id, "key": key.replace("\x00", ""), "active": active},
        )
    ).one_or_none()
    if row is None:
        raise NotFound("Form")
    await record_audit(
        connection, org_id, actor, "enquiry_form.updated", "enquiry_form", key, {"active": active}
    )
    return Form(**row._mapping)
