"""Lead routes, and the small helpers the other CRM routers share."""

from dataclasses import asdict, is_dataclass, replace
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api.deps import Db, SignedIn
from app.domain import auth, leads, matching, properties, visits
from app.domain.common import Actor, DomainError

router = APIRouter(prefix="/api/leads")

_RELATED_LIMIT = 100


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _now(request: Request) -> datetime:
    return request.app.state.clock()


Now = Annotated[datetime, Depends(_now)]
AssigneeFilter = UUID | Literal["me"] | None
PageSize = Annotated[int, Query(ge=1, le=100)]


def actor(user: auth.CurrentUser) -> Actor:
    return Actor("user", user_id=user.user_id)


def assignee(value: AssigneeFilter, user: auth.CurrentUser) -> UUID | None:
    return user.user_id if value == "me" else value


def localise(value: Any, zone: ZoneInfo) -> Any:
    """Plain JSON-ready data, with every time in the organisation's timezone."""
    if is_dataclass(value):
        value = asdict(value)
    if isinstance(value, dict):
        return {key: localise(item, zone) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [localise(item, zone) for item in value]
    if isinstance(value, datetime):
        return value.astimezone(zone)
    return value


async def in_org_time(connection: AsyncConnection, org_id: UUID, value: Any) -> Any:
    return localise(value, await visits.org_timezone(connection, org_id))


class NewLead(Body):
    phone: str = Field(min_length=1, max_length=40)
    name: str | None = Field(None, max_length=200)


class LeadPatch(Body):
    """A field left out is unchanged. Only assigned_user_id may be null, which unassigns."""

    name: str | None = Field(None, max_length=200)
    requirements: leads.Requirements | None = None
    status: leads.Status | None = None
    assigned_user_id: UUID | None = None

    @field_validator("name", "requirements", "status", mode="before")
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Leave this out instead of sending null.")
        return value


@router.get("")
async def list_leads(
    user: SignedIn,
    db: Db,
    status: leads.Status | None = None,
    assigned_user_id: AssigneeFilter = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: PageSize = 50,
) -> dict:
    async with db.tenant(user.org_id) as connection:
        page = await leads.list_leads(
            connection,
            user.org_id,
            status=status,
            assigned_user_id=assignee(assigned_user_id, user),
            search=search,
            cursor=cursor,
            limit=limit,
        )
        return await in_org_time(connection, user.org_id, page)


@router.post("", status_code=201)
async def create_lead(body: NewLead, response: Response, user: SignedIn, db: Db) -> dict:
    """200 with created false when this customer already has an open lead."""
    async with db.tenant(user.org_id) as connection:
        lead, created = await leads.open_lead(
            connection, user.org_id, actor(user), body.phone, "manual"
        )
        # Through set_name, so the timeline and the field's source say a person entered it.
        if body.name and body.name.strip():
            result = await leads.set_name(connection, user.org_id, lead.id, actor(user), body.name)
            lead = result.lead
        if not created:
            response.status_code = 200
        return await in_org_time(connection, user.org_id, {"created": created, "lead": lead})


async def _rows(connection: AsyncConnection, query: str, **params: object) -> list[dict]:
    result = await connection.execute(text(query), {**params, "limit": _RELATED_LIMIT})
    return [dict(row._mapping) for row in result]


@router.get("/{lead_id}")
async def get_lead(lead_id: UUID, user: SignedIn, db: Db, now: Now) -> dict:
    async with db.tenant(user.org_id) as connection:
        key = {"org": user.org_id, "lead": lead_id}
        lead = await leads.get_lead(connection, user.org_id, lead_id)
        detail = {
            "lead": lead,
            "timeline": await leads.lead_timeline(connection, user.org_id, lead_id),
            "calls": await _rows(
                connection,
                "SELECT id, direction, status, end_reason, started_at, ended_at,"
                " recording_path IS NOT NULL AS has_recording,"
                " telephony_provider IN ('dev', 'browser') AS is_test FROM calls"
                " WHERE org_id = :org AND lead_id = :lead"
                " ORDER BY started_at DESC, id DESC LIMIT :limit",
                **key,
            ),
            "visits": await _rows(
                connection,
                "SELECT v.id, v.lead_id, v.property_id, p.name AS property_name,"
                " v.assigned_user_id, u.full_name AS assigned_user_name, v.call_id,"
                " v.starts_at, v.ends_at, v.status, v.reference, v.created_at"
                " FROM visits v JOIN properties p ON p.id = v.property_id"
                " JOIN users u ON u.id = v.assigned_user_id"
                " WHERE v.org_id = :org AND v.lead_id = :lead"
                " ORDER BY v.starts_at DESC, v.id LIMIT :limit",
                **key,
            ),
            "followups": await _rows(
                connection,
                "SELECT id, lead_id, call_id, kind, reason, due_at, status, created_at,"
                " due_at < :now AS overdue FROM followups"
                " WHERE org_id = :org AND lead_id = :lead AND status = 'open'"
                " ORDER BY due_at, created_at, id LIMIT :limit",
                now=now,
                **key,
            ),
        }
        return await in_org_time(connection, user.org_id, detail)


@router.patch("/{lead_id}")
async def update_lead(lead_id: UUID, body: LeadPatch, user: SignedIn, db: Db) -> dict:
    """All the changes are made in one transaction, or none of them."""
    given = body.model_fields_set
    if (
        "assigned_user_id" in given
        and user.role != "admin"
        and body.assigned_user_id != user.user_id
    ):
        raise DomainError("forbidden", "Only an admin can assign a lead to someone else.")
    who = actor(user)
    async with db.tenant(user.org_id) as connection:
        # The domain's lock order is customer before lead; take the customer before any change.
        await connection.execute(
            text(
                "SELECT id FROM customers WHERE org_id = :org AND id ="
                " (SELECT customer_id FROM leads WHERE org_id = :org AND id = :lead) FOR UPDATE"
            ),
            {"org": user.org_id, "lead": lead_id},
        )
        await leads.get_lead(connection, user.org_id, lead_id)
        if body.name is not None:
            await leads.set_name(connection, user.org_id, lead_id, who, body.name)
        if body.requirements is not None:
            await leads.update_requirements(
                connection, user.org_id, lead_id, who, body.requirements
            )
        # After the requirements, which can move the status by themselves.
        if body.status is not None:
            await leads.set_status(connection, user.org_id, lead_id, who, body.status)
        if "assigned_user_id" in given:
            await leads.assign(connection, user.org_id, lead_id, who, body.assigned_user_id)
        lead = await leads.get_lead(connection, user.org_id, lead_id)
        return await in_org_time(connection, user.org_id, lead)


@router.post("/{lead_id}/do-not-contact")
async def do_not_contact(lead_id: UUID, user: SignedIn, db: Db) -> dict:
    async with db.tenant(user.org_id) as connection:
        lead = await leads.get_lead(connection, user.org_id, lead_id)
        await leads.mark_do_not_contact(connection, user.org_id, lead.customer_id, actor(user))
        lead = await leads.get_lead(connection, user.org_id, lead_id)
        return await in_org_time(connection, user.org_id, lead)


@router.get("/{lead_id}/matches")
async def lead_matches(lead_id: UUID, user: SignedIn, db: Db, now: Now) -> dict:
    async with db.tenant(user.org_id) as connection:
        lead = await leads.get_lead(connection, user.org_id, lead_id)
        query = matching.SearchQuery(
            city=lead.city,
            locality=lead.locality,
            bhk=lead.bhk,
            max_price_inr=lead.budget_max_inr,
            min_price_inr=lead.budget_min_inr,
            property_type=lead.property_type,
            purpose=lead.purpose,
        )
        found = await matching.search(connection, user.org_id, query, now)
        # The screen shows pictures. The search itself, which calls use too, does not load them.
        shown = [*found.results, *([found.closest] if found.closest else [])]
        listings = await properties.with_images(
            connection, user.org_id, [match.property for match in shown]
        )
        shown = [replace(match, property=item) for match, item in zip(shown, listings, strict=True)]
        found = matching.SearchResult(
            shown[: len(found.results)], shown[-1] if found.closest else None
        )
        return await in_org_time(connection, user.org_id, found)
