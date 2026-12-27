"""Site visit routes."""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Query

from app.api.deps import Db, SignedIn
from app.api.leads import AssigneeFilter, Body, Now, actor, assignee
from app.domain import visits

router = APIRouter(prefix="/api/visits")

# The CRM shows every open slot, not the handful the voice agent reads out.
_ALL_SLOTS = 1000

# Required on booking and rescheduling, so a retried request cannot book twice.
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=200)]


class NewVisit(Body):
    lead_id: UUID
    property_id: UUID
    starts_at: datetime


class Reschedule(Body):
    starts_at: datetime


class Outcome(Body):
    outcome: Literal["attended", "no_show"]


def _key(value: str) -> str:
    """Kept apart from the keys that calls use."""
    return f"web:{value}"


@router.get("")
async def list_visits(
    user: SignedIn,
    db: Db,
    start: Annotated[datetime, Query(alias="from")],
    end: Annotated[datetime, Query(alias="to")],
    assigned_user_id: AssigneeFilter = None,
) -> dict:
    async with db.tenant(user.org_id) as connection:
        found = await visits.list_visits(
            connection, user.org_id, start, end, assignee(assigned_user_id, user)
        )
    return {"items": found}


@router.get("/slots")
async def slots(
    user: SignedIn,
    db: Db,
    now: Now,
    day: date,
    days: Annotated[int, Query(ge=1, le=31)] = 3,
    lead_id: UUID | None = None,
) -> dict:
    async with db.tenant(user.org_id) as connection:
        found = await visits.available_slots(
            connection, user.org_id, now, day, days, lead_id, limit=_ALL_SLOTS
        )
    return {"items": found}


@router.post("", status_code=201)
async def book(
    body: NewVisit, key: IdempotencyKey, user: SignedIn, db: Db, now: Now
) -> visits.Visit:
    async with db.tenant(user.org_id) as connection:
        return await visits.book_visit(
            connection,
            user.org_id,
            actor(user),
            body.lead_id,
            body.property_id,
            body.starts_at,
            _key(key),
            now,
        )


@router.post("/{visit_id}/cancel")
async def cancel(visit_id: UUID, user: SignedIn, db: Db, now: Now) -> visits.Visit:
    async with db.tenant(user.org_id) as connection:
        return await visits.cancel_visit(connection, user.org_id, actor(user), visit_id, now)


@router.post("/{visit_id}/reschedule")
async def reschedule(
    visit_id: UUID, body: Reschedule, key: IdempotencyKey, user: SignedIn, db: Db, now: Now
) -> visits.Visit:
    async with db.tenant(user.org_id) as connection:
        return await visits.reschedule_visit(
            connection, user.org_id, actor(user), visit_id, body.starts_at, _key(key), now
        )


@router.post("/{visit_id}/outcome")
async def outcome(visit_id: UUID, body: Outcome, user: SignedIn, db: Db, now: Now) -> visits.Visit:
    async with db.tenant(user.org_id) as connection:
        return await visits.set_outcome(
            connection, user.org_id, actor(user), visit_id, body.outcome, now
        )
