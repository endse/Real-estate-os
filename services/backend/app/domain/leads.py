"""Customers and leads: opening, requirements, status, assignment and do-not-contact.

Lock order is always customer before lead, so these functions cannot deadlock each other.
"""

import base64
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.common import Actor, DomainError, NotFound, record_activity
from app.domain.phones import normalize_phone

Source = Literal["manual", "import", "web", "inbound_call"]
Status = Literal[
    "new",
    "contacted",
    "qualified",
    "visit_scheduled",
    "nurturing",
    "converted",
    "lost",
    "do_not_contact",
]
MAX_PAGE = 100
MAX_NAME = 120
MAX_MONEY = 10**12
_SOURCE_OF_ACTOR = {"ai": "ai_call", "user": "user", "system": "system"}


class Requirements(BaseModel):
    """What the customer wants. A field left out is unchanged; an explicit None clears it."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    city: str | None = Field(None, max_length=60)
    locality: str | None = Field(None, max_length=80)
    property_type: Literal["apartment", "builder_floor", "villa", "plot"] | None = None
    bhk: int | None = Field(None, ge=1, le=10)
    budget_min_inr: int | None = Field(None, ge=0, le=MAX_MONEY)
    budget_max_inr: int | None = Field(None, gt=0, le=MAX_MONEY)
    purpose: Literal["live_in", "investment"] | None = None
    timeline: str | None = Field(None, max_length=120)
    notes: str | None = Field(None, max_length=2000)

    @field_validator("city", "locality", "timeline", "notes")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return value.replace("\x00", "").strip() or None if value else None


@dataclass(frozen=True)
class Customer:
    id: UUID
    phone_e164: str
    name: str | None
    do_not_contact_at: datetime | None
    created_at: datetime


@dataclass(frozen=True)
class Lead:
    id: UUID
    customer_id: UUID
    phone_e164: str
    name: str | None
    do_not_contact_at: datetime | None
    assigned_user_id: UUID | None
    source: str
    source_reference: str | None
    status: str
    city: str | None
    locality: str | None
    property_type: str | None
    bhk: int | None
    budget_min_inr: int | None
    budget_max_inr: int | None
    purpose: str | None
    timeline: str | None
    notes: str | None
    field_sources: dict[str, Any]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class UpdateResult:
    lead: Lead
    changed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    """Fields an AI wanted to change but a person had entered. Worth a follow-up."""


@dataclass(frozen=True)
class LeadPage:
    items: list[Lead]
    next_cursor: str | None


@dataclass(frozen=True)
class Activity:
    id: int
    actor_type: str
    actor_user_id: UUID | None
    kind: str
    summary: str
    data: dict[str, Any]
    created_at: datetime


_CUSTOMER_COLUMNS = "id, phone_e164, name, do_not_contact_at, created_at"
_SELECT_LEAD = """
    SELECT l.id, l.customer_id, c.phone_e164, c.name, c.do_not_contact_at, l.assigned_user_id,
           l.source, l.source_reference, l.status, l.city, l.locality, l.property_type, l.bhk,
           l.budget_min_inr, l.budget_max_inr, l.purpose, l.timeline, l.notes, l.field_sources,
           l.created_at, l.updated_at
    FROM leads l JOIN customers c ON c.org_id = l.org_id AND c.id = l.customer_id
    WHERE l.org_id = :org
"""


def _clean_name(name: str | None) -> str | None:
    cleaned = " ".join((name or "").replace("\x00", "").split())
    if len(cleaned) > MAX_NAME:
        raise DomainError("invalid_name", "That name is too long.")
    return cleaned or None


async def get_or_create_customer(
    connection: AsyncConnection,
    org_id: UUID,
    phone: str,
    name: str | None = None,
    *,
    replace_name: bool = True,
) -> Customer:
    """One customer per number in an organisation. The row stays locked until commit.

    A blank name never replaces a stored one; with replace_name=False no stored name is replaced.
    """
    params = {"org": org_id, "phone": normalize_phone(phone), "name": _clean_name(name)}
    await connection.execute(
        text(
            "INSERT INTO customers (org_id, phone_e164, name) VALUES (:org, :phone, :name)"
            " ON CONFLICT (org_id, phone_e164) DO NOTHING"
        ),
        params,
    )
    select = text(
        f"SELECT {_CUSTOMER_COLUMNS} FROM customers"
        " WHERE org_id = :org AND phone_e164 = :phone FOR UPDATE"
    )
    customer = Customer(**(await connection.execute(select, params)).one()._mapping)
    new_name = params["name"]
    if new_name and new_name != customer.name and (replace_name or not customer.name):
        await connection.execute(
            text("UPDATE customers SET name = :name WHERE org_id = :org AND id = :id"),
            {"org": org_id, "id": customer.id, "name": new_name},
        )
        customer = Customer(**(await connection.execute(select, params)).one()._mapping)
    return customer


async def get_lead(
    connection: AsyncConnection, org_id: UUID, lead_id: UUID, *, for_update: bool = False
) -> Lead:
    query = _SELECT_LEAD + " AND l.id = :id" + (" FOR UPDATE OF l" if for_update else "")
    row = (await connection.execute(text(query), {"org": org_id, "id": lead_id})).one_or_none()
    if row is None:
        raise NotFound("Lead")
    return Lead(**row._mapping)


async def open_lead(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    phone: str,
    source: Source,
    name: str | None = None,
    source_reference: str | None = None,
) -> tuple[Lead, bool]:
    """Returns the customer's latest lead that is not converted or lost, else creates one."""
    if source not in get_args(Source):
        raise DomainError("invalid_source", "Unknown lead source.")
    # Locking the customer makes two simultaneous calls from one number take turns.
    customer = await get_or_create_customer(
        connection, org_id, phone, name, replace_name=actor.type != "ai"
    )
    existing = await connection.scalar(
        text(
            "SELECT id FROM leads WHERE org_id = :org AND customer_id = :customer"
            " AND status NOT IN ('converted', 'lost') ORDER BY created_at DESC, id DESC LIMIT 1"
        ),
        {"org": org_id, "customer": customer.id},
    )
    if existing is not None:
        return await get_lead(connection, org_id, existing), False
    status = "do_not_contact" if customer.do_not_contact_at else "new"
    lead_id = await connection.scalar(
        text(
            "INSERT INTO leads (org_id, customer_id, source, source_reference, status,"
            " created_at, updated_at) VALUES (:org, :customer, :source, :reference, :status,"
            " clock_timestamp(), clock_timestamp()) RETURNING id"
        ),
        {
            "org": org_id,
            "customer": customer.id,
            "source": source,
            "reference": source_reference,
            "status": status,
        },
    )
    await record_activity(
        connection,
        org_id,
        lead_id,
        actor,
        "lead_created",
        "Lead created.",
        {"source": source, "status": status},
    )
    return await get_lead(connection, org_id, lead_id), True


async def update_requirements(
    connection: AsyncConnection,
    org_id: UUID,
    lead_id: UUID,
    actor: Actor,
    changes: Requirements,
    *,
    now: datetime | None = None,
) -> UpdateResult:
    lead = await get_lead(connection, org_id, lead_id, for_update=True)
    sources = dict(lead.field_sources)
    merged = {name: getattr(lead, name) for name in Requirements.model_fields}
    old: dict[str, Any] = {}
    new: dict[str, Any] = {}
    skipped: list[str] = []
    applied = False
    stamp = {
        "source": _SOURCE_OF_ACTOR[actor.type],
        "call_id": str(actor.call_id) if actor.call_id else None,
        "at": (now or datetime.now(UTC)).isoformat(),
    }
    for name in Requirements.model_fields:
        if name not in changes.model_fields_set:
            continue
        value = getattr(changes, name)
        if actor.type == "ai" and sources.get(name, {}).get("source") == "user":
            if value != merged[name]:
                skipped.append(name)
            continue
        applied = True
        sources[name] = stamp
        if value != merged[name]:
            old[name], new[name] = merged[name], value
            merged[name] = value

    low, high = merged["budget_min_inr"], merged["budget_max_inr"]
    if low is not None and high is not None and low > high:
        raise DomainError("invalid_budget", "The minimum budget is above the maximum budget.")
    if not applied:
        return UpdateResult(lead, skipped=skipped)

    status = lead.status
    if actor.type in ("ai", "user") and status in ("new", "contacted"):

        def supplied(name: str) -> bool:
            by_person_or_call = sources.get(name, {}).get("source") in ("ai_call", "user")
            return merged[name] is not None and by_person_or_call

        if (
            supplied("city")
            and supplied("budget_max_inr")
            and (supplied("bhk") or supplied("property_type"))
        ):
            status = "qualified"
        else:
            status = "contacted"

    await connection.execute(
        text(
            "UPDATE leads SET city = :city, locality = :locality, property_type = :property_type,"
            " bhk = :bhk, budget_min_inr = :budget_min_inr, budget_max_inr = :budget_max_inr,"
            " purpose = :purpose, timeline = :timeline, notes = :notes, status = :status,"
            " field_sources = CAST(:sources AS jsonb), updated_at = now()"
            " WHERE org_id = :org AND id = :id"
        ),
        {**merged, "status": status, "sources": json.dumps(sources), "org": org_id, "id": lead_id},
    )
    if new or status != lead.status:
        data: dict[str, Any] = {"old": old, "new": new, "skipped": skipped}
        if status != lead.status:
            old["status"], new["status"] = lead.status, status
        await record_activity(
            connection,
            org_id,
            lead_id,
            actor,
            "requirements_updated",
            f"Updated {', '.join(new)}.",
            data,
        )
    changed = [name for name in new if name != "status"]
    return UpdateResult(await get_lead(connection, org_id, lead_id), changed, skipped)


async def set_status(
    connection: AsyncConnection, org_id: UUID, lead_id: UUID, actor: Actor, status: Status
) -> Lead:
    """Setting do_not_contact applies to the whole customer, as mark_do_not_contact does."""
    if status not in get_args(Status):
        raise DomainError("invalid_status", "Unknown lead status.")
    if status == "do_not_contact":
        lead = await get_lead(connection, org_id, lead_id)
        await mark_do_not_contact(connection, org_id, lead.customer_id, actor)
    lead = await get_lead(connection, org_id, lead_id, for_update=True)
    if lead.status != status:
        await _change_status(connection, org_id, lead_id, actor, lead.status, status)
        lead = await get_lead(connection, org_id, lead_id)
    return lead


async def _change_status(
    connection: AsyncConnection, org_id: UUID, lead_id: UUID, actor: Actor, old: str, new: str
) -> None:
    await connection.execute(
        text(
            "UPDATE leads SET status = :status, updated_at = now() WHERE org_id = :org AND id = :id"
        ),
        {"status": new, "org": org_id, "id": lead_id},
    )
    await record_activity(
        connection,
        org_id,
        lead_id,
        actor,
        "status_changed",
        f"Status changed from {old} to {new}.",
        {"old": {"status": old}, "new": {"status": new}},
    )


async def assign(
    connection: AsyncConnection,
    org_id: UUID,
    lead_id: UUID,
    actor: Actor,
    user_id: UUID | None,
) -> Lead:
    """None removes the assignment."""
    lead = await get_lead(connection, org_id, lead_id, for_update=True)
    if user_id is not None:
        found = await connection.scalar(
            text("SELECT id FROM users WHERE org_id = :org AND id = :id AND active FOR SHARE"),
            {"org": org_id, "id": user_id},
        )
        if found is None:
            raise DomainError("invalid_assignee", "That user cannot be assigned.")
    if lead.assigned_user_id == user_id:
        return lead
    await connection.execute(
        text(
            "UPDATE leads SET assigned_user_id = :user, updated_at = now()"
            " WHERE org_id = :org AND id = :id"
        ),
        {"user": user_id, "org": org_id, "id": lead_id},
    )
    await record_activity(
        connection,
        org_id,
        lead_id,
        actor,
        "assigned",
        "Lead assigned." if user_id else "Lead unassigned.",
        {"old": {"assigned_user_id": lead.assigned_user_id}, "new": {"assigned_user_id": user_id}},
    )
    return await get_lead(connection, org_id, lead_id)


async def set_name(
    connection: AsyncConnection,
    org_id: UUID,
    lead_id: UUID,
    actor: Actor,
    name: str,
    *,
    now: datetime | None = None,
) -> UpdateResult:
    """Renames the lead's customer. An AI may only fill a blank name or correct its own."""
    cleaned = _clean_name(name)
    if cleaned is None:
        raise DomainError("invalid_name", "A name is required.")
    customer_id = (await get_lead(connection, org_id, lead_id)).customer_id
    await connection.execute(
        text("SELECT id FROM customers WHERE org_id = :org AND id = :id FOR UPDATE"),
        {"org": org_id, "id": customer_id},
    )
    lead = await get_lead(connection, org_id, lead_id, for_update=True)
    ai_wrote_it = lead.field_sources.get("name", {}).get("source") == "ai_call"
    if actor.type == "ai" and lead.name and not ai_wrote_it:
        return UpdateResult(lead, skipped=["name"] if cleaned != lead.name else [])
    stamp = {
        "source": _SOURCE_OF_ACTOR[actor.type],
        "call_id": str(actor.call_id) if actor.call_id else None,
        "at": (now or datetime.now(UTC)).isoformat(),
    }
    await connection.execute(
        text("UPDATE customers SET name = :name WHERE org_id = :org AND id = :id"),
        {"name": cleaned, "org": org_id, "id": customer_id},
    )
    # The name belongs to the customer, so its source is recorded on every one of their leads.
    await connection.execute(
        text(
            "UPDATE leads SET field_sources = field_sources || CAST(:source AS jsonb),"
            " updated_at = now() WHERE org_id = :org AND customer_id = :customer"
        ),
        {"source": json.dumps({"name": stamp}), "org": org_id, "customer": customer_id},
    )
    changed: list[str] = []
    if cleaned != lead.name:
        changed = ["name"]
        await record_activity(
            connection,
            org_id,
            lead_id,
            actor,
            "name_changed",
            "Name updated.",
            {"old": {"name": lead.name}, "new": {"name": cleaned}},
        )
    return UpdateResult(await get_lead(connection, org_id, lead_id), changed)


def _encode_cursor(lead: Lead) -> str:
    return base64.urlsafe_b64encode(f"{lead.created_at.isoformat()}|{lead.id}".encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        stamp, lead_id = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        created = datetime.fromisoformat(stamp)
        if created.tzinfo is None:
            raise ValueError("naive time")
        return created, UUID(lead_id)
    except ValueError:
        raise DomainError("invalid_cursor", "That page link is not valid.") from None


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


async def list_leads(
    connection: AsyncConnection,
    org_id: UUID,
    *,
    status: Status | None = None,
    assigned_user_id: UUID | None = None,
    search: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> LeadPage:
    """Newest first. `search` matches part of a name, or part of a phone number."""
    limit = max(1, min(limit, MAX_PAGE))
    term = (search or "").replace("\x00", "").strip()
    digits = ""
    if re.fullmatch(r"[0-9 ()+.\-]+", term):
        digits = re.sub(r"[^0-9]", "", term).lstrip("0")
    after_at, after_id = _decode_cursor(cursor) if cursor else (None, None)
    query = (
        _SELECT_LEAD
        + """
        AND (CAST(:status AS text) IS NULL OR l.status = CAST(:status AS text))
        AND (CAST(:user AS uuid) IS NULL OR l.assigned_user_id = CAST(:user AS uuid))
        AND (CAST(:name AS text) IS NULL OR c.name ILIKE CAST(:name AS text)
             OR c.phone_e164 LIKE CAST(:digits AS text))
        AND (CAST(:after_at AS timestamptz) IS NULL
             OR (l.created_at, l.id) < (CAST(:after_at AS timestamptz), CAST(:after_id AS uuid)))
        ORDER BY l.created_at DESC, l.id DESC LIMIT :limit
    """
    )
    rows = await connection.execute(
        text(query),
        {
            "org": org_id,
            "status": status,
            "user": assigned_user_id,
            "name": _like(term) if term else None,
            "digits": _like(digits) if digits else None,
            "after_at": after_at,
            "after_id": after_id,
            "limit": limit + 1,
        },
    )
    leads = [Lead(**row._mapping) for row in rows]
    more = len(leads) > limit
    leads = leads[:limit]
    return LeadPage(leads, _encode_cursor(leads[-1]) if more else None)


async def lead_timeline(
    connection: AsyncConnection, org_id: UUID, lead_id: UUID, *, limit: int = MAX_PAGE
) -> list[Activity]:
    """The latest activities, newest first."""
    await get_lead(connection, org_id, lead_id)
    rows = await connection.execute(
        text(
            "SELECT id, actor_type, actor_user_id, kind, summary, data, created_at"
            " FROM activities WHERE org_id = :org AND lead_id = :lead"
            " ORDER BY created_at DESC, id DESC LIMIT :limit"
        ),
        {"org": org_id, "lead": lead_id, "limit": max(1, min(limit, MAX_PAGE))},
    )
    return [Activity(**row._mapping) for row in rows]


async def mark_do_not_contact(
    connection: AsyncConnection,
    org_id: UUID,
    customer_id: UUID,
    actor: Actor,
    *,
    now: datetime | None = None,
) -> None:
    """Flags the customer, closes their open leads to contact and cancels pending callbacks,
    both the automatic ones and those left for a person."""
    params = {"org": org_id, "customer": customer_id}
    flagged = await connection.execute(
        text(
            "UPDATE customers SET do_not_contact_at = COALESCE(do_not_contact_at, :now)"
            " WHERE org_id = :org AND id = :customer"
        ),
        {**params, "now": now or datetime.now(UTC)},
    )
    if flagged.rowcount == 0:
        raise NotFound("Customer")
    leads = await connection.execute(
        text(
            "SELECT id, status FROM leads WHERE org_id = :org AND customer_id = :customer"
            " AND status NOT IN ('converted', 'lost', 'do_not_contact') ORDER BY id FOR UPDATE"
        ),
        params,
    )
    for lead_id, status in leads.all():
        await _change_status(connection, org_id, lead_id, actor, status, "do_not_contact")
    await connection.execute(
        text(
            "UPDATE followups SET status = 'suppressed' WHERE org_id = :org AND status = 'open'"
            " AND kind = 'callback' AND lead_id IN"
            " (SELECT id FROM leads WHERE org_id = :org AND customer_id = :customer)"
        ),
        params,
    )
    await connection.execute(
        text(
            "UPDATE callbacks SET status = 'cancelled', reason = 'do_not_contact',"
            " next_attempt_at = NULL, claimed_until = NULL, updated_at = :now"
            " WHERE org_id = :org AND customer_id = :customer"
            " AND status IN ('queued', 'dialing', 'in_call')"
        ),
        {**params, "now": now or datetime.now(UTC)},
    )
