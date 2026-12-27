"""Site visits: open slots, booking, cancelling and outcomes.

Every time returned here is in the organisation's timezone. Slot arithmetic is done in UTC, so a
daylight-saving change cannot shift or stretch a slot.
"""

import secrets
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.common import Actor, DomainError, NotFound, record_activity

MIN_NOTICE = timedelta(hours=2)
MAX_AHEAD = timedelta(days=30)
REFERENCE_DIGITS = 4
_TRIES_PER_WIDTH = 3
_REFERENCE_TRIES = 30

_VISITS = (
    "SELECT v.id, v.lead_id, v.property_id, v.assigned_user_id, v.call_id, v.starts_at,"
    " v.ends_at, v.status, v.reference, v.idempotency_key, v.created_at,"
    " p.name AS property_name, u.full_name AS assigned_user_name"
    " FROM visits v JOIN properties p ON p.id = v.property_id"
    " JOIN users u ON u.id = v.assigned_user_id"
)


@dataclass(frozen=True)
class Slot:
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True)
class Visit:
    id: UUID
    lead_id: UUID
    property_id: UUID
    property_name: str
    assigned_user_id: UUID
    assigned_user_name: str
    call_id: UUID | None
    starts_at: datetime
    ends_at: datetime
    status: str
    reference: str
    created_at: datetime


def require_aware(value: datetime, code: str = "invalid_time") -> datetime:
    """Returns the same instant in UTC. A time without a timezone is refused, never guessed."""
    if value.utcoffset() is None:
        raise DomainError(code, "The time must include a timezone.")
    return value.astimezone(UTC)


async def org_timezone(connection: AsyncConnection, org_id: UUID) -> ZoneInfo:
    zone, _ = await _org_settings(connection, org_id)
    return zone


async def _org_settings(connection: AsyncConnection, org_id: UUID) -> tuple[ZoneInfo, timedelta]:
    result = await connection.execute(
        text("SELECT timezone, visit_minutes FROM organizations WHERE id = :org"), {"org": org_id}
    )
    row = result.one_or_none()
    if row is None:
        raise NotFound("Organisation")
    return ZoneInfo(row.timezone), timedelta(minutes=row.visit_minutes)


async def _visit_hours(connection: AsyncConnection, org_id: UUID) -> dict[int, tuple[time, time]]:
    rows = await connection.execute(
        text("SELECT weekday, opens, closes FROM visit_hours WHERE org_id = :org"), {"org": org_id}
    )
    return {row.weekday: (row.opens, row.closes) for row in rows}


def _day_slots(
    hours: dict[int, tuple[time, time]],
    day: date,
    zone: ZoneInfo,
    duration: timedelta,
    now: datetime,
) -> list[tuple[datetime, datetime]]:
    """The bookable grid of one local day as UTC pairs, ignoring who is busy. now is UTC."""
    if day.weekday() not in hours:
        return []
    opens, closes = hours[day.weekday()]
    start = datetime.combine(day, opens, zone).astimezone(UTC)
    close = datetime.combine(day, closes, zone).astimezone(UTC)
    slots = []
    while start + duration <= close:
        if now + MIN_NOTICE <= start <= now + MAX_AHEAD:
            slots.append((start, start + duration))
        start += duration
    return slots


async def _eligible_users(
    connection: AsyncConnection, org_id: UUID, assigned_user_id: UUID | None
) -> list[UUID]:
    """Who may host this lead's visit: its own salesperson if they take visits, else anyone."""
    rows = await connection.execute(
        text(
            "SELECT id FROM users WHERE org_id = :org AND active AND takes_visits"
            " ORDER BY created_at, id"
        ),
        {"org": org_id},
    )
    users = list(rows.scalars())
    return [assigned_user_id] if assigned_user_id in users else users


def _spread(per_day: list[list[Slot]], limit: int) -> list[Slot]:
    """Shares the limit over the days, then spaces each day's share across its opening hours."""
    share = [0] * len(per_day)
    left = min(limit, sum(len(slots) for slots in per_day))
    while left > 0:
        for index, slots in enumerate(per_day):
            if left and share[index] < len(slots):
                share[index] += 1
                left -= 1
    return [
        slots[i * len(slots) // count]
        for slots, count in zip(per_day, share, strict=True)
        for i in range(count)
    ]


async def available_slots(
    connection: AsyncConnection,
    org_id: UUID,
    now: datetime,
    day_from: date,
    days: int = 3,
    lead_id: UUID | None = None,
    limit: int = 6,
) -> list[Slot]:
    now = require_aware(now)
    zone, duration = await _org_settings(connection, org_id)
    assigned = None
    if lead_id is not None:
        result = await connection.execute(
            text("SELECT assigned_user_id FROM leads WHERE id = :id"), {"id": lead_id}
        )
        row = result.one_or_none()
        if row is None:
            raise NotFound("Lead")
        assigned = row.assigned_user_id
    users = await _eligible_users(connection, org_id, assigned)

    # Only days inside the booking window can have slots, however far the request reaches.
    first = max(day_from, now.astimezone(zone).date())
    last = (now + MAX_AHEAD).astimezone(zone).date()
    if day_from <= last:
        last = min(last, day_from + timedelta(days=min(days, (last - day_from).days + 1) - 1))
    hours = await _visit_hours(connection, org_id)
    grid = [
        _day_slots(hours, first + timedelta(days=n), zone, duration, now)
        for n in range((last - first).days + 1)
    ]
    every = [slot for day in grid for slot in day]
    if not users or not every or limit <= 0:
        return []

    rows = await connection.execute(
        text(
            "SELECT assigned_user_id, starts_at, ends_at FROM visits WHERE org_id = :org"
            " AND status = 'booked' AND starts_at < :until AND ends_at > :since"
        ),
        {"org": org_id, "since": every[0][0], "until": every[-1][1]},
    )
    busy = rows.all()

    def someone_free(start: datetime, end: datetime) -> bool:
        taken = {v.assigned_user_id for v in busy if v.starts_at < end and v.ends_at > start}
        return any(user not in taken for user in users)

    per_day = [
        [
            Slot(start.astimezone(zone), end.astimezone(zone))
            for start, end in day
            if someone_free(start, end)
        ]
        for day in grid
    ]
    return _spread(per_day, limit)


def _visit(row, zone: ZoneInfo) -> Visit:
    return Visit(
        id=row.id,
        lead_id=row.lead_id,
        property_id=row.property_id,
        property_name=row.property_name,
        assigned_user_id=row.assigned_user_id,
        assigned_user_name=row.assigned_user_name,
        call_id=row.call_id,
        starts_at=row.starts_at.astimezone(zone),
        ends_at=row.ends_at.astimezone(zone),
        status=row.status,
        reference=row.reference,
        created_at=row.created_at.astimezone(zone),
    )


def _say(moment: datetime) -> str:
    return f"{moment:%a} {moment.day} {moment:%b} at {moment:%H:%M}"


async def _visit_row(connection: AsyncConnection, visit_id: UUID, lock: bool = False):
    suffix = " FOR UPDATE OF v" if lock else ""
    result = await connection.execute(text(f"{_VISITS} WHERE v.id = :id{suffix}"), {"id": visit_id})
    row = result.one_or_none()
    if row is None:
        raise NotFound("Visit")
    return row


async def _visit_by_key(connection: AsyncConnection, org_id: UUID, key: str):
    result = await connection.execute(
        text(f"{_VISITS} WHERE v.org_id = :org AND v.idempotency_key = :key"),
        {"org": org_id, "key": key},
    )
    return result.one_or_none()


async def _lock_key(connection: AsyncConnection, org_id: UUID, key: str) -> None:
    """Makes a second request with the same key wait until the first has committed."""
    await connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
        {"name": f"visit:{org_id}:{key}"},
    )


async def _lock_lead(connection: AsyncConnection, lead_id: UUID):
    """One booking at a time per lead, so it cannot get two visits for one property."""
    result = await connection.execute(
        text("SELECT id, status, assigned_user_id FROM leads WHERE id = :id FOR NO KEY UPDATE"),
        {"id": lead_id},
    )
    row = result.one_or_none()
    if row is None:
        raise NotFound("Lead")
    return row


def _same_request(row, lead_id: UUID, property_id: UUID, starts_at: datetime) -> bool:
    return (row.lead_id, row.property_id) == (lead_id, property_id) and (
        row.starts_at.astimezone(UTC) == starts_at
    )


def _conflict() -> DomainError:
    return DomainError(
        "idempotency_conflict", "This request was already used for a different booking."
    )


def _new_reference(attempt: int) -> str:
    digits = REFERENCE_DIGITS + attempt // _TRIES_PER_WIDTH
    lowest = 10 ** (digits - 1)
    return f"V-{lowest + secrets.randbelow(9 * lowest)}"


async def _insert(connection: AsyncConnection, values: dict) -> UUID | None:
    """Inserts the visit, or returns None if this person is already booked then.

    The exclusion constraint decides. The lock only queues inserts for one person, because
    simultaneous inserts into an exclusion constraint deadlock each other instead of failing
    cleanly. It is taken inside the savepoint, so a refused insert releases it again and nobody
    holds one person's lock while waiting for the next.
    """
    lock = text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))")
    statement = text(
        "INSERT INTO visits (org_id, lead_id, property_id, assigned_user_id, call_id, starts_at,"
        " ends_at, reference, idempotency_key, created_at) VALUES (:org, :lead, :property, :user,"
        " :call, :starts, :ends, :reference, :key, :now) RETURNING id"
    )
    for attempt in range(_REFERENCE_TRIES):
        try:
            async with connection.begin_nested():
                await connection.execute(lock, {"name": f"visit-user:{values['user']}"})
                return await connection.scalar(
                    statement, {**values, "reference": _new_reference(attempt)}
                )
        except IntegrityError as exc:
            constraint = getattr(exc.orig.__cause__, "constraint_name", None)
            if constraint == "visits_no_overlap":
                return None
            if constraint != "visits_org_id_reference_key":
                raise
    raise DomainError("no_reference", "Could not create a booking reference. Please try again.")


async def book_visit(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    lead_id: UUID,
    property_id: UUID,
    starts_at: datetime,
    idempotency_key: str,
    now: datetime,
) -> Visit:
    now = require_aware(now)
    starts_at = require_aware(starts_at, "invalid_slot")
    zone, duration = await _org_settings(connection, org_id)

    await _lock_key(connection, org_id, idempotency_key)
    original = await _visit_by_key(connection, org_id, idempotency_key)
    if original is not None:
        if not _same_request(original, lead_id, property_id, starts_at):
            raise _conflict()
        return _visit(original, zone)

    lead = await _lock_lead(connection, lead_id)
    result = await connection.execute(
        text("SELECT name, published, available FROM properties WHERE id = :id"),
        {"id": property_id},
    )
    home = result.one_or_none()
    if home is None:
        raise NotFound("Property")
    if not (home.published and home.available):
        raise DomainError("property_unavailable", "This property is not open for visits.")

    result = await connection.execute(
        text(
            "SELECT starts_at, reference FROM visits WHERE lead_id = :lead"
            " AND property_id = :property AND status = 'booked' AND starts_at > :now"
            " ORDER BY starts_at LIMIT 1"
        ),
        {"lead": lead_id, "property": property_id, "now": now},
    )
    booked = result.one_or_none()
    if booked is not None:
        when = _say(booked.starts_at.astimezone(zone))
        raise DomainError(
            "already_booked",
            f"A visit to this property is already booked for {when}"
            f" (reference {booked.reference}).",
        )

    day = starts_at.astimezone(zone).date()
    hours = await _visit_hours(connection, org_id)
    if starts_at not in [start for start, _ in _day_slots(hours, day, zone, duration, now)]:
        raise DomainError("invalid_slot", "That time is not an open visit slot.")
    ends_at = starts_at + duration

    eligible = await _eligible_users(connection, org_id, lead.assigned_user_id)
    rows = await connection.execute(
        text(
            "SELECT u.id FROM users u WHERE u.id = ANY(:users) AND NOT EXISTS"
            " (SELECT 1 FROM visits v WHERE v.assigned_user_id = u.id AND v.status = 'booked'"
            "  AND v.starts_at < :ends AND v.ends_at > :starts)"
            " ORDER BY (SELECT count(*) FROM visits v WHERE v.assigned_user_id = u.id"
            "  AND v.status = 'booked' AND v.starts_at >= :day AND v.starts_at < :next_day),"
            " u.created_at, u.id"
        ),
        {
            "users": eligible,
            "starts": starts_at,
            "ends": ends_at,
            "day": datetime.combine(day, time.min, zone),
            "next_day": datetime.combine(day + timedelta(days=1), time.min, zone),
        },
    )
    for user_id in rows.scalars().all():
        visit_id = await _insert(
            connection,
            {
                "org": org_id,
                "lead": lead_id,
                "property": property_id,
                "user": user_id,
                "call": actor.call_id,
                "starts": starts_at,
                "ends": ends_at,
                "key": idempotency_key,
                "now": now,
            },
        )
        if visit_id is not None:
            break
    else:
        raise DomainError("slot_taken", "That time has just been taken. Please pick another.")

    await connection.execute(
        text(
            "UPDATE leads SET assigned_user_id = COALESCE(assigned_user_id, :user),"
            " status = CASE WHEN status IN ('new', 'contacted', 'qualified', 'nurturing')"
            " THEN 'visit_scheduled' ELSE status END, updated_at = :now WHERE id = :lead"
        ),
        {"user": user_id, "now": now, "lead": lead_id},
    )
    visit = _visit(await _visit_row(connection, visit_id), zone)
    await record_activity(
        connection,
        org_id,
        lead_id,
        actor,
        "visit_booked",
        f"Visit to {visit.property_name} booked for {_say(visit.starts_at)} with"
        f" {visit.assigned_user_name} ({visit.reference}).",
        {
            "visit_id": visit.id,
            "property_id": property_id,
            "starts_at": visit.starts_at.isoformat(),
        },
    )
    return visit


async def cancel_visit(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    visit_id: UUID,
    now: datetime,
) -> Visit:
    """Frees the slot. Cancelling a cancelled visit changes nothing."""
    require_aware(now)
    zone = await org_timezone(connection, org_id)
    # The lead is locked first, as in a reschedule, so the two cannot block each other.
    await _lock_lead(connection, (await _visit_row(connection, visit_id)).lead_id)
    row = await _visit_row(connection, visit_id, lock=True)
    if row.status == "cancelled":
        return _visit(row, zone)
    if row.status != "booked":
        raise DomainError("not_booked", "Only a booked visit can be cancelled.")
    await connection.execute(
        text("UPDATE visits SET status = 'cancelled' WHERE id = :id"), {"id": visit_id}
    )
    await connection.execute(
        text(
            "UPDATE leads SET status = 'qualified', updated_at = :now"
            " WHERE id = :lead AND status = 'visit_scheduled' AND NOT EXISTS"
            " (SELECT 1 FROM visits WHERE lead_id = :lead AND status = 'booked')"
        ),
        {"now": now, "lead": row.lead_id},
    )
    await record_activity(
        connection,
        org_id,
        row.lead_id,
        actor,
        "visit_cancelled",
        f"Visit to {row.property_name} on {_say(row.starts_at.astimezone(zone))} cancelled"
        f" ({row.reference}).",
        {"visit_id": visit_id},
    )
    return _visit(await _visit_row(connection, visit_id), zone)


async def set_outcome(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    visit_id: UUID,
    outcome: str,
    now: datetime,
) -> Visit:
    """Marks attended or no_show once the visit has started. A wrong mark can be corrected."""
    now = require_aware(now)
    if outcome not in ("attended", "no_show"):
        raise DomainError("invalid_outcome", "The outcome must be attended or no_show.")
    zone = await org_timezone(connection, org_id)
    row = await _visit_row(connection, visit_id, lock=True)
    if row.status == "cancelled":
        raise DomainError("not_booked", "This visit was cancelled.")
    if now < row.starts_at:
        raise DomainError("too_early", "The visit has not started yet.")
    if row.status == outcome:
        return _visit(row, zone)
    await connection.execute(
        text("UPDATE visits SET status = :status WHERE id = :id"),
        {"status": outcome, "id": visit_id},
    )
    label = "attended" if outcome == "attended" else "marked as a no-show"
    await record_activity(
        connection,
        org_id,
        row.lead_id,
        actor,
        f"visit_{outcome}",
        f"Visit to {row.property_name} on {_say(row.starts_at.astimezone(zone))} {label}.",
        {"visit_id": visit_id},
    )
    return _visit(await _visit_row(connection, visit_id), zone)


async def reschedule_visit(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    visit_id: UUID,
    starts_at: datetime,
    idempotency_key: str,
    now: datetime,
) -> Visit:
    """Cancel and book as one step: if the new slot fails, the old visit stays booked."""
    starts_at = require_aware(starts_at, "invalid_slot")
    zone = await org_timezone(connection, org_id)
    async with connection.begin_nested():
        await _lock_key(connection, org_id, idempotency_key)
        old = await _visit_row(connection, visit_id)
        await _lock_lead(connection, old.lead_id)
        old = await _visit_row(connection, visit_id, lock=True)

        repeat = await _visit_by_key(connection, org_id, idempotency_key)
        if repeat is not None:
            moved = old.status == "cancelled" or repeat.id == old.id
            if not (moved and _same_request(repeat, old.lead_id, old.property_id, starts_at)):
                raise _conflict()
            return _visit(repeat, zone)

        if old.status != "booked":
            raise DomainError("not_booked", "Only a booked visit can be moved.")
        await cancel_visit(connection, org_id, actor, visit_id, now)
        return await book_visit(
            connection,
            org_id,
            actor,
            old.lead_id,
            old.property_id,
            starts_at,
            idempotency_key,
            now,
        )


async def list_visits(
    connection: AsyncConnection,
    org_id: UUID,
    start: datetime,
    end: datetime,
    assigned_user_id: UUID | None = None,
) -> list[Visit]:
    """Visits of every status that start in [start, end), earliest first."""
    start, end = require_aware(start), require_aware(end)
    zone = await org_timezone(connection, org_id)
    rows = await connection.execute(
        text(
            f"{_VISITS} WHERE v.org_id = :org AND v.starts_at >= :start AND v.starts_at < :end"
            " AND (CAST(:user AS uuid) IS NULL OR v.assigned_user_id = :user)"
            " ORDER BY v.starts_at, v.id"
        ),
        {"org": org_id, "start": start, "end": end, "user": assigned_user_id},
    )
    return [_visit(row, zone) for row in rows]


async def upcoming_visits(
    connection: AsyncConnection, org_id: UUID, now: datetime, limit: int = 5
) -> list[Visit]:
    """Booked visits that have not started, soonest first."""
    now = require_aware(now)
    zone = await org_timezone(connection, org_id)
    rows = await connection.execute(
        text(
            f"{_VISITS} WHERE v.org_id = :org AND v.status = 'booked' AND v.starts_at >= :now"
            " ORDER BY v.starts_at, v.id LIMIT :limit"
        ),
        {"org": org_id, "now": now, "limit": limit},
    )
    return [_visit(row, zone) for row in rows]
