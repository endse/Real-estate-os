"""Things a person still has to do for a lead: call back, confirm details, take over."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.common import Actor, DomainError, NotFound, record_activity
from app.domain.visits import org_timezone, require_aware

KINDS = {
    "human_requested": "Asked to speak to a person",
    "confirm_details": "Details to confirm",
    "callback": "Callback",
}
MAX_REASON = 500
MAX_LIST = 200

_FOLLOWUPS = (
    "SELECT f.id, f.lead_id, f.call_id, f.kind, f.reason, f.due_at, f.status, f.created_at,"
    " c.name AS customer_name, c.phone_e164 AS customer_phone"
    " FROM followups f JOIN leads l ON l.id = f.lead_id JOIN customers c ON c.id = l.customer_id"
)


@dataclass(frozen=True)
class Followup:
    id: UUID
    lead_id: UUID
    call_id: UUID | None
    kind: str
    reason: str
    due_at: datetime
    status: str
    created_at: datetime
    customer_name: str | None
    customer_phone: str
    overdue: bool = False


def _followup(row, zone: ZoneInfo, now: datetime | None = None) -> Followup:
    return Followup(
        id=row.id,
        lead_id=row.lead_id,
        call_id=row.call_id,
        kind=row.kind,
        reason=row.reason,
        due_at=row.due_at.astimezone(zone),
        status=row.status,
        created_at=row.created_at.astimezone(zone),
        customer_name=row.customer_name,
        customer_phone=row.customer_phone,
        overdue=now is not None and row.status == "open" and row.due_at < now,
    )


async def _row(connection: AsyncConnection, followup_id: UUID, lock: bool = False):
    suffix = " FOR UPDATE OF f" if lock else ""
    result = await connection.execute(
        text(f"{_FOLLOWUPS} WHERE f.id = :id{suffix}"), {"id": followup_id}
    )
    row = result.one_or_none()
    if row is None:
        raise NotFound("Follow-up")
    return row


async def create_followup(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    lead_id: UUID,
    kind: str,
    reason: str,
    due_at: datetime,
) -> Followup:
    """Reuses the open follow-up of this kind for the same lead and call, if there is one.

    The reused one takes the new reason and time, so "make it six instead" is not lost. A request
    for a person never moves later.
    """
    if kind not in KINDS:
        raise DomainError("invalid_kind", "Unknown kind of follow-up.")
    reason = reason.replace("\x00", "").strip()[:MAX_REASON]
    if not reason:
        raise DomainError("invalid_reason", "A follow-up needs a reason.")
    due_at = require_aware(due_at)
    zone = await org_timezone(connection, org_id)

    # Locking the lead stops two simultaneous requests from both inserting.
    result = await connection.execute(
        text(
            "SELECT c.do_not_contact_at FROM leads l JOIN customers c ON c.id = l.customer_id"
            " WHERE l.id = :id FOR NO KEY UPDATE OF l"
        ),
        {"id": lead_id},
    )
    lead = result.one_or_none()
    if lead is None:
        raise NotFound("Lead")
    if kind == "callback" and lead.do_not_contact_at is not None:
        raise DomainError("do_not_contact", "This customer has asked not to be contacted.")

    result = await connection.execute(
        text(
            "SELECT id, reason, due_at FROM followups WHERE lead_id = :lead AND kind = :kind"
            " AND status = 'open' AND call_id IS NOT DISTINCT FROM CAST(:call AS uuid)"
            " ORDER BY created_at, id LIMIT 1 FOR UPDATE"
        ),
        {"lead": lead_id, "kind": kind, "call": actor.call_id},
    )
    existing = result.one_or_none()
    when = due_at.astimezone(zone)
    if existing is None:
        followup_id = await connection.scalar(
            text(
                "INSERT INTO followups (org_id, lead_id, call_id, kind, reason, due_at)"
                " VALUES (:org, :lead, :call, :kind, :reason, :due) RETURNING id"
            ),
            {
                "org": org_id,
                "lead": lead_id,
                "call": actor.call_id,
                "kind": kind,
                "reason": reason,
                "due": due_at,
            },
        )
        activity, verb = "followup_created", "added"
    else:
        followup_id = existing.id
        if kind == "human_requested" and existing.due_at < due_at:
            due_at, when = existing.due_at, existing.due_at.astimezone(zone)
        if (existing.reason, existing.due_at) == (reason, due_at):
            return _followup(await _row(connection, followup_id), zone)
        await connection.execute(
            text("UPDATE followups SET reason = :reason, due_at = :due WHERE id = :id"),
            {"reason": reason, "due": due_at, "id": followup_id},
        )
        activity, verb = "followup_updated", "updated"

    await record_activity(
        connection,
        org_id,
        lead_id,
        actor,
        activity,
        f"{KINDS[kind]}: follow-up {verb}, due {when.day} {when:%b %H:%M}. {reason}",
        {"followup_id": followup_id, "kind": kind, "due_at": when.isoformat()},
    )
    return _followup(await _row(connection, followup_id), zone)


async def request_human(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    lead_id: UUID,
    reason: str,
    now: datetime,
) -> Followup:
    return await create_followup(connection, org_id, actor, lead_id, "human_requested", reason, now)


async def complete_followup(
    connection: AsyncConnection, org_id: UUID, actor: Actor, followup_id: UUID
) -> Followup:
    """Completing a completed follow-up changes nothing."""
    zone = await org_timezone(connection, org_id)
    row = await _row(connection, followup_id, lock=True)
    if row.status == "done":
        return _followup(row, zone)
    if row.status != "open":
        raise DomainError("not_open", "This follow-up is not open.")
    await connection.execute(
        text("UPDATE followups SET status = 'done' WHERE id = :id"), {"id": followup_id}
    )
    await record_activity(
        connection,
        org_id,
        row.lead_id,
        actor,
        "followup_completed",
        f"{KINDS[row.kind]}: follow-up done.",
        {"followup_id": followup_id, "kind": row.kind},
    )
    return _followup(await _row(connection, followup_id), zone)


async def list_open(
    connection: AsyncConnection, org_id: UUID, now: datetime, limit: int = 100
) -> list[Followup]:
    """Open follow-ups by due time, so the most overdue come first."""
    now = require_aware(now)
    zone = await org_timezone(connection, org_id)
    rows = await connection.execute(
        text(
            f"{_FOLLOWUPS} WHERE f.org_id = :org AND f.status = 'open'"
            " ORDER BY f.due_at, f.created_at, f.id LIMIT :limit"
        ),
        {"org": org_id, "limit": max(1, min(limit, MAX_LIST))},
    )
    return [_followup(row, zone, now) for row in rows]
