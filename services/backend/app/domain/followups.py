"""Things the team owes a lead: call back, confirm details, take over.

A person handles each one, unless it is a callback the customer agreed to get from the AI agent
(docs/ai-followups.md). Lock order is customer, then lead, then the follow-up and its callback.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain import callback_settings
from app.domain.common import (
    Actor,
    DomainError,
    NotFound,
    record_activity,
    record_audit,
)
from app.domain.visits import org_timezone, require_aware

KINDS = {
    "human_requested": "Asked to speak to a person",
    "confirm_details": "Details to confirm",
    "callback": "Callback",
}
MAX_REASON = 500
MAX_LIST = 200

_UNDER_WAY = ("dialing", "in_call")
# The note hand_back adds to a reason. It is for the team, and never part of what the AI is told.
_NOTE_START = "(AI call not made: "
_NOTE_END = ".)"
_NOTES = re.compile(rf"(?:\s*{re.escape(_NOTE_START)}[^()]*{re.escape(_NOTE_END)})+\s*$")
Handler = Literal["person", "ai"]

# ai_call is the newest callback. For the AI's own, one made for an earlier time does not count:
# the follow-up has since been moved and is not due yet.
_FOLLOWUPS = (
    "SELECT f.id, f.lead_id, f.call_id, f.kind, f.reason, f.due_at, f.status, f.created_at,"
    " f.handler, f.consent_at, c.name AS customer_name, c.phone_e164 AS customer_phone,"
    " a.id AS callback_id, a.status AS callback_status, a.reason AS callback_reason,"
    " a.next_attempt_at, a.call_id AS callback_call_id, a.attempts AS callback_attempts"
    " FROM followups f JOIN leads l ON l.id = f.lead_id JOIN customers c ON c.id = l.customer_id"
    " LEFT JOIN LATERAL (SELECT b.id, b.status, b.reason, b.next_attempt_at,"
    "  (SELECT t.call_id FROM callback_attempts t WHERE t.callback_id = b.id"
    "   AND t.call_id IS NOT NULL ORDER BY t.started_at DESC, t.id LIMIT 1) AS call_id,"
    "  (SELECT count(*) FROM callback_attempts t WHERE t.callback_id = b.id) AS attempts"
    "  FROM callbacks b WHERE b.org_id = f.org_id AND b.followup_id = f.id"
    "  AND (f.handler <> 'ai' OR b.created_at >= f.due_at)"
    "  ORDER BY b.created_at DESC, b.id DESC LIMIT 1) a ON true"
)


@dataclass(frozen=True)
class AiCall:
    callback_id: UUID
    status: str
    reason: str | None
    next_attempt_at: datetime | None
    call_id: UUID | None
    attempts: int
    """How many were made for this callback."""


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
    handler: str = "person"
    ai_call: AiCall | None = None


def _followup(row, zone: ZoneInfo, now: datetime | None = None) -> Followup:
    ai_call = None
    if row.callback_id is not None:
        next_at = row.next_attempt_at
        ai_call = AiCall(
            row.callback_id,
            row.callback_status,
            row.callback_reason,
            next_at.astimezone(zone) if next_at else None,
            row.callback_call_id,
            row.callback_attempts,
        )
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
        handler=row.handler,
        ai_call=ai_call,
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


async def _lock_customer(connection: AsyncConnection, lead_id: UUID) -> None:
    """Before the lead is locked. An opt-out takes the same lock first."""
    await connection.execute(
        text(
            "SELECT 1 FROM customers WHERE id = (SELECT customer_id FROM leads WHERE id = :id)"
            " FOR UPDATE"
        ),
        {"id": lead_id},
    )


async def _lock(connection: AsyncConnection, org_id: UUID, followup_id: UUID):
    """Locks the customer, the lead and the follow-up. Returns (row, opted out)."""
    lead_id = await connection.scalar(
        text("SELECT lead_id FROM followups WHERE org_id = :org AND id = :id"),
        {"org": org_id, "id": followup_id},
    )
    if lead_id is None:
        raise NotFound("Follow-up")
    await _lock_customer(connection, lead_id)
    opted_out_at = await connection.scalar(
        text(
            "SELECT c.do_not_contact_at FROM leads l JOIN customers c ON c.id = l.customer_id"
            " WHERE l.id = :id FOR UPDATE OF l"
        ),
        {"id": lead_id},
    )
    return await _row(connection, followup_id, lock=True), opted_out_at is not None


async def _refuse_if_under_way(
    connection: AsyncConnection, org_id: UUID, followup_id: UUID
) -> None:
    under_way = await connection.scalar(
        text(
            "SELECT status FROM callbacks WHERE org_id = :org AND followup_id = :id"
            " AND status IN ('queued', 'dialing', 'in_call') FOR UPDATE"
        ),
        {"org": org_id, "id": followup_id},
    )
    if under_way in _UNDER_WAY:
        raise DomainError(
            "call_under_way", "The AI is on this call now. Try again when it has ended."
        )


async def _cancel_queued(
    connection: AsyncConnection, org_id: UUID, followup_id: UUID, reason: str, now: datetime
) -> None:
    await connection.execute(
        text(
            "UPDATE callbacks SET status = 'cancelled', reason = :reason, next_attempt_at = NULL,"
            " claimed_until = NULL, updated_at = :now"
            " WHERE org_id = :org AND followup_id = :id AND status = 'queued'"
        ),
        {"org": org_id, "id": followup_id, "reason": reason, "now": now},
    )


async def _check_ai(
    connection: AsyncConnection, org_id: UUID, kind: str, agreed: bool, mode: str
) -> None:
    """Whether a follow-up may be given to the AI now."""
    if kind != "callback":
        raise DomainError("invalid_kind", "The AI can only make callbacks.")
    if not agreed:
        raise DomainError("agreement_needed", "Confirm that the customer agreed to get this call.")
    if not await callback_settings.ai_calls_on(connection, org_id, mode):
        raise DomainError("ai_calls_off", "AI calls are not switched on.")


async def _check_due(
    connection: AsyncConnection, org_id: UUID, due_at: datetime, consent_at: datetime
) -> None:
    days = (await callback_settings.read(connection, org_id)).consent_days
    if due_at > consent_at + timedelta(days=days):
        raise DomainError(
            "due_too_late", f"The AI can call only within {days} days of the customer agreeing."
        )


def _consent(actor: Actor, now: datetime) -> dict:
    """The agreement on record: the caller asked on a call, or a named user says they agreed."""
    staff = actor.type == "user"
    return {
        "basis": "staff_confirmed" if staff else "caller_request",
        "at": now,
        "by": actor.user_id if staff else None,
    }


async def _set_consent(connection: AsyncConnection, followup_id: UUID, consent: dict) -> None:
    await connection.execute(
        text(
            "UPDATE followups SET handler = 'ai', consent_basis = :basis, consent_at = :at,"
            " consent_by = :by, ai_claimed_until = NULL WHERE id = :id"
        ),
        {**consent, "id": followup_id},
    )


def _clean(reason: str) -> str:
    reason = reason.replace("\x00", "").strip()[:MAX_REASON]
    if not reason:
        raise DomainError("invalid_reason", "A follow-up needs a reason.")
    return reason


def _purpose(reason: str) -> str:
    """The reason as the AI may be told it: without any trailing notes."""
    return _clean(_NOTES.sub("", reason))


async def create_followup(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    lead_id: UUID,
    kind: str,
    reason: str,
    due_at: datetime,
    *,
    handler: Handler = "person",
    customer_agreed: bool = False,
    mode: str = "off",
    now: datetime | None = None,
) -> Followup:
    """Reuses the open follow-up of this kind for the same lead and call, if there is one.

    The reused one takes the new reason, time and handler, so "make it six instead" is not lost.
    Outside a call, only one with the same handler is reused, so that nobody's follow-up is taken
    over. A request for a person never moves later.

    `mode` is the server's OUTBOUND_MODE, and matters only for handler "ai".
    """
    if kind not in KINDS:
        raise DomainError("invalid_kind", "Unknown kind of follow-up.")
    reason = _purpose(reason) if handler == "ai" else _clean(reason)
    due_at = require_aware(due_at)
    now = require_aware(now) if now else datetime.now(UTC)
    zone = await org_timezone(connection, org_id)
    if handler == "ai":
        await _lock_customer(connection, lead_id)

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
    if handler == "ai":
        await _check_ai(connection, org_id, kind, customer_agreed, mode)
        await _check_due(connection, org_id, due_at, now)

    result = await connection.execute(
        text(
            "SELECT id, reason, due_at, handler FROM followups WHERE lead_id = :lead"
            " AND kind = :kind AND status = 'open'"
            " AND call_id IS NOT DISTINCT FROM CAST(:call AS uuid)"
            " AND (CAST(:call AS uuid) IS NOT NULL OR handler = :handler)"
            " ORDER BY created_at, id LIMIT 1 FOR UPDATE"
        ),
        {"lead": lead_id, "kind": kind, "call": actor.call_id, "handler": handler},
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
        unchanged = (existing.reason, existing.due_at, existing.handler) == (
            reason,
            due_at,
            handler,
        )
        if unchanged and handler == "person":
            return _followup(await _row(connection, followup_id), zone)
        moved = existing.due_at != due_at
        if existing.handler == "ai" and (moved or handler == "person"):
            await _refuse_if_under_way(connection, org_id, followup_id)
            why = "cancelled_by_team" if handler == "person" else "rescheduled"
            await _cancel_queued(connection, org_id, followup_id, why, now)
        await connection.execute(
            text(
                "UPDATE followups SET reason = :reason, due_at = :due, handler = :handler,"
                " ai_claimed_until = NULL WHERE id = :id"
            ),
            # "ai" is set with its consent below: the database refuses one without the other.
            {
                "reason": reason,
                "due": due_at,
                "handler": "person" if handler == "person" else existing.handler,
                "id": followup_id,
            },
        )
        activity, verb = "followup_updated", "updated"
    data = {"followup_id": followup_id, "kind": kind, "due_at": when.isoformat()}
    summary = f"{KINDS[kind]}: follow-up {verb}, due {when.day} {when:%b %H:%M}. {reason}"
    if handler == "ai":
        consent = _consent(actor, now)
        await _set_consent(connection, followup_id, consent)
        data |= {"handler": "ai", "consent_basis": consent["basis"]}
        summary += " (The AI will call.)"

    await record_activity(connection, org_id, lead_id, actor, activity, summary, data)
    return _followup(await _row(connection, followup_id), zone)


async def update_followup(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    followup_id: UUID,
    *,
    handler: Handler | None = None,
    customer_agreed: bool = False,
    reason: str | None = None,
    due_at: datetime | None = None,
    mode: str = "off",
    now: datetime,
) -> Followup:
    """Changes an open follow-up. Giving it to the AI needs the agreement again each time."""
    now = require_aware(now)
    zone = await org_timezone(connection, org_id)
    row, opted_out = await _lock(connection, org_id, followup_id)
    if handler == "ai" and opted_out:
        raise DomainError("do_not_contact", "This customer has asked not to be contacted.")
    if row.status != "open":
        raise DomainError("not_open", "This follow-up is not open.")
    new_reason = row.reason if reason is None else _clean(reason)
    new_due = row.due_at if due_at is None else require_aware(due_at)
    new_handler = handler or row.handler
    if new_handler == "ai":
        new_reason = _purpose(new_reason)
    moved = new_due != row.due_at
    if handler == "ai":
        await _check_ai(connection, org_id, row.kind, customer_agreed, mode)
    consent = _consent(actor, now) if handler == "ai" else None
    if new_handler == "ai" and (consent or moved):
        await _check_due(connection, org_id, new_due, consent["at"] if consent else row.consent_at)
    changed = [
        name
        for name, differs in (
            ("handler", new_handler != row.handler),
            ("reason", new_reason != row.reason),
            ("due_at", moved),
            ("consent", consent is not None),
        )
        if differs
    ]
    if not changed:
        return _followup(row, zone, now)
    if moved or new_handler != row.handler or consent:
        await _refuse_if_under_way(connection, org_id, followup_id)
    if new_handler == "person":
        await _cancel_queued(connection, org_id, followup_id, "cancelled_by_team", now)
    elif moved:
        await _cancel_queued(connection, org_id, followup_id, "rescheduled", now)
    await connection.execute(
        text(
            "UPDATE followups SET reason = :reason, due_at = :due, handler = :handler,"
            " ai_claimed_until = NULL WHERE id = :id"
        ),
        {
            "reason": new_reason,
            "due": new_due,
            "handler": "person" if new_handler == "person" else row.handler,
            "id": followup_id,
        },
    )
    if consent:
        await _set_consent(connection, followup_id, consent)
    when = new_due.astimezone(zone)
    who = "the AI will call" if new_handler == "ai" else "with the team"
    data = {"followup_id": followup_id, "handler": new_handler, "due_at": when.isoformat()}
    await record_activity(
        connection,
        org_id,
        row.lead_id,
        actor,
        "followup_updated",
        f"{KINDS[row.kind]}: follow-up updated, due {when.day} {when:%b %H:%M}, {who}.",
        data,
    )
    await record_audit(
        connection,
        org_id,
        actor,
        "followup.updated",
        "followup",
        followup_id,
        {"changed": changed, "handler": new_handler, "due_at": when.isoformat()},
    )
    return _followup(await _row(connection, followup_id), zone, now)


async def hand_back(
    connection: AsyncConnection, org_id: UUID, followup_id: UUID, why: str, now: datetime
) -> None:
    """The AI will not call: the same follow-up goes to a person, due now, saying why."""
    row = await _row(connection, followup_id, lock=True)
    if row.status != "open":
        return
    note = f" {_NOTE_START}{why}{_NOTE_END}"
    await connection.execute(
        text(
            "UPDATE followups SET handler = 'person', due_at = :now, reason = :reason,"
            " ai_claimed_until = NULL WHERE id = :id"
        ),
        {"now": now, "reason": row.reason[: MAX_REASON - len(note)] + note, "id": followup_id},
    )
    await record_activity(
        connection,
        org_id,
        row.lead_id,
        Actor("system"),
        "followup_updated",
        f"{KINDS[row.kind]}: the AI did not call, {why}. With the team now.",
        {"followup_id": followup_id, "handler": "person"},
    )


async def give_to_person(connection: AsyncConnection, org_id: UUID, followup_id: UUID) -> None:
    """The team cancelled the AI call. The follow-up stays open and keeps its time."""
    await connection.execute(
        text(
            "UPDATE followups SET handler = 'person' WHERE org_id = :org AND id = :id"
            " AND status = 'open'"
        ),
        {"org": org_id, "id": followup_id},
    )


async def take_back(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    call_id: UUID,
    now: datetime,
) -> bool:
    """The caller gave another number: the AI calls arranged in this call go to a person.
    True if there was one."""
    ids = await connection.scalars(
        text(
            "SELECT id FROM followups WHERE org_id = :org AND call_id = :call"
            " AND status = 'open' AND handler = 'ai' ORDER BY id"
        ),
        {"org": org_id, "call": call_id},
    )
    taken = False
    for followup_id in ids.all():
        row, _ = await _lock(connection, org_id, followup_id)
        if row.status != "open" or row.handler != "ai":
            continue
        await _cancel_queued(connection, org_id, followup_id, "another_number", now)
        await give_to_person(connection, org_id, followup_id)
        await record_activity(
            connection,
            org_id,
            row.lead_id,
            actor,
            "followup_updated",
            f"{KINDS[row.kind]}: the caller gave another number. With the team, not the AI.",
            {"followup_id": followup_id, "handler": "person"},
        )
        taken = True
    return taken


async def suppress(connection: AsyncConnection, org_id: UUID, followup_id: UUID) -> None:
    """The customer opted out."""
    await connection.execute(
        text(
            "UPDATE followups SET status = 'suppressed' WHERE org_id = :org AND id = :id"
            " AND status = 'open'"
        ),
        {"org": org_id, "id": followup_id},
    )


async def spoken(connection: AsyncConnection, org_id: UUID, followup_id: UUID) -> None:
    """The AI rang and they spoke."""
    row = await _row(connection, followup_id, lock=True)
    if row.status == "open":
        await _done(connection, org_id, Actor("system"), row)


async def _done(connection: AsyncConnection, org_id: UUID, actor: Actor, row) -> None:
    await connection.execute(
        text("UPDATE followups SET status = 'done' WHERE id = :id"), {"id": row.id}
    )
    await record_activity(
        connection,
        org_id,
        row.lead_id,
        actor,
        "followup_completed",
        f"{KINDS[row.kind]}: follow-up done.",
        {"followup_id": row.id, "kind": row.kind},
    )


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
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    followup_id: UUID,
    *,
    now: datetime | None = None,
) -> Followup:
    """Completing a completed follow-up changes nothing."""
    zone = await org_timezone(connection, org_id)
    row, _ = await _lock(connection, org_id, followup_id)
    if row.status == "done":
        return _followup(row, zone)
    if row.status != "open":
        raise DomainError("not_open", "This follow-up is not open.")
    await _refuse_if_under_way(connection, org_id, followup_id)
    await _cancel_queued(
        connection, org_id, followup_id, "cancelled_by_team", now or datetime.now(UTC)
    )
    await _done(connection, org_id, actor, row)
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


async def list_for_lead(
    connection: AsyncConnection, org_id: UUID, lead_id: UUID, now: datetime, limit: int = 100
) -> list[Followup]:
    """The lead's open follow-ups by due time."""
    now = require_aware(now)
    zone = await org_timezone(connection, org_id)
    rows = await connection.execute(
        text(
            f"{_FOLLOWUPS} WHERE f.org_id = :org AND f.lead_id = :lead AND f.status = 'open'"
            " ORDER BY f.due_at, f.created_at, f.id LIMIT :limit"
        ),
        {"org": org_id, "lead": lead_id, "limit": limit},
    )
    return [_followup(row, zone, now) for row in rows]
