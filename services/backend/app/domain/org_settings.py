"""An organisation's agent settings."""

import unicodedata
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.common import Actor, DomainError, record_audit

MAX_AGENT_NAME = 40
_PUNCTUATION = " .'-"
_RANGES = {
    "visit_minutes": (15, 240, "Visit length"),
    "price_fresh_days": (1, 90, "Price confirmation period"),
}
_UPDATE = text(
    "UPDATE organizations SET agent_name = COALESCE(:agent_name, agent_name),"
    " visit_minutes = COALESCE(:visit_minutes, visit_minutes),"
    " price_fresh_days = COALESCE(:price_fresh_days, price_fresh_days) WHERE id = :org"
)


@dataclass(frozen=True)
class OrgProfile:
    agent_name: str
    visit_minutes: int
    price_fresh_days: int
    lines: list[str]


def clean_agent_name(name: str) -> str:
    """The name is spoken and goes into the prompt: letters and their marks, spaces and .'-"""
    cleaned = name.strip(" ")
    kinds = [unicodedata.category(char)[0] for char in cleaned]
    allowed = all(
        char in _PUNCTUATION or kind in "LM" for char, kind in zip(cleaned, kinds, strict=True)
    )
    if not allowed or "L" not in kinds or len(cleaned) > MAX_AGENT_NAME:
        raise DomainError(
            "invalid",
            f"The agent name must be 1 to {MAX_AGENT_NAME} letters, spaces and . ' - only.",
        )
    return cleaned


async def read(connection: AsyncConnection, org_id: UUID) -> OrgProfile:
    row = (
        await connection.execute(
            text(
                "SELECT agent_name, visit_minutes, price_fresh_days FROM organizations"
                " WHERE id = :org"
            ),
            {"org": org_id},
        )
    ).one()
    lines = await connection.scalars(
        text("SELECT e164 FROM phone_lines WHERE org_id = :org ORDER BY e164"), {"org": org_id}
    )
    return OrgProfile(row.agent_name, row.visit_minutes, row.price_fresh_days, list(lines))


async def update(
    connection: AsyncConnection, org_id: UUID, actor: Actor, changes: dict[str, Any]
) -> None:
    """A setting left out is unchanged."""
    unknown = set(changes) - {"agent_name", *_RANGES}
    if unknown or any(value is None for value in changes.values()):
        raise DomainError("invalid", "That setting cannot be changed.")
    values = dict(changes)
    if "agent_name" in values:
        values["agent_name"] = clean_agent_name(values["agent_name"])
    for name, (low, high, label) in _RANGES.items():
        if name in values and not low <= values[name] <= high:
            raise DomainError("invalid", f"{label} must be from {low} to {high}.")
    if not values:
        return
    await connection.execute(
        _UPDATE, {"org": org_id, "agent_name": None, **dict.fromkeys(_RANGES), **values}
    )
    await record_audit(
        connection, org_id, actor, "org_settings.updated", "organization", org_id, values
    )
