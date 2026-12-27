"""A call's record in the database: set up when the phone rings, completed when it ends."""

import asyncio
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import phonenumbers
from sqlalchemy import text

from app.agent.persona import CallContext
from app.db import Database
from app.domain import calls, leads
from app.domain.common import Actor, DomainError
from app.domain.phones import normalize_phone
from app.voice import exotel

FINISH_TRIES = 3
FINISH_TIMEOUT_S = 5.0
RETRY_DELAY_S = 0.2
_FAILED_REASONS = ("connect_failed", "provider_error", "error")
# What the model may be told about a returning caller. Never notes, status, phone or ids.
_KNOWN_FIELDS = (
    "name",
    "city",
    "locality",
    "property_type",
    "bhk",
    "budget_min_inr",
    "budget_max_inr",
    "purpose",
    "timeline",
)


class UnknownLine(Exception):
    """No organisation owns the dialled number."""


class CallAlreadyEnded(Exception):
    """This telephony call was recorded before and is over."""


@dataclass(frozen=True)
class OpenedCall:
    org_id: UUID
    call_id: UUID
    lead_id: UUID | None
    caller_lead_id: UUID | None
    """The lead found by caller ID. Only its details may be repeated to the caller."""
    context: CallContext


def dialled_line(raw: str | None) -> str | None:
    """E.164 for any possible Indian number: Exotel sends forms like 08047111222."""
    candidate = (raw or "").strip()
    if not re.fullmatch(r"\+?[0-9 ().\-]{6,24}", candidate):
        return None
    try:
        number = phonenumbers.parse(candidate, "IN")
    except phonenumbers.NumberParseException:
        return None
    if number.country_code != 91 or not phonenumbers.is_possible_number(number):
        return None
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def _caller_number(raw: str | None) -> str | None:
    try:
        return normalize_phone(raw or "")
    except DomainError:
        return None  # withheld or unreadable: the call goes on without a lead


async def open_call(
    database: Database,
    start: exotel.Start,
    *,
    telephony_provider: str,
    voice_provider: str,
    voice_model: str,
    now: datetime,
) -> OpenedCall:
    """The dialled number picks the organisation; the caller ID, if any, picks the lead."""
    line = dialled_line(start.to_number)
    if line is None:
        raise UnknownLine
    async with database.anonymous() as connection:
        org_id = await connection.scalar(text("SELECT org_for_line(:line)"), {"line": line})
    if org_id is None:
        raise UnknownLine

    caller = _caller_number(start.from_number)
    async with database.tenant(org_id) as connection:
        result = await connection.execute(
            text("SELECT name, agent_name, timezone FROM organizations WHERE id = :org"),
            {"org": org_id},
        )
        org = result.one()
        lead = None
        if caller:
            lead, _ = await leads.open_lead(connection, org_id, Actor("ai"), caller, "inbound_call")
        call = await calls.start_call(
            connection,
            org_id,
            telephony_provider,
            start.call_sid or start.stream_sid,
            "inbound",
            voice_provider,
            voice_model,
            lead_id=lead.id if lead else None,
            started_at=now,
        )
        if call.status != "in_progress":
            raise CallAlreadyEnded  # rolls the transaction back
        lead_id = call.lead_id
        if lead and lead_id is None:
            lead_id = (await calls.attach_lead(connection, org_id, call.id, lead.id)).lead_id

    known = {}
    if lead:
        known = {name: v for name in _KNOWN_FIELDS if (v := getattr(lead, name)) is not None}
    context = CallContext(org.agent_name, org.name, now.astimezone(ZoneInfo(org.timezone)), known)
    return OpenedCall(org_id, call.id, lead_id, lead.id if lead else None, context)


async def save_call(
    database: Database,
    opened: OpenedCall,
    end_reason: str,
    metrics: dict[str, Any],
    usage: dict[str, Any] | None,
    turns: list[tuple[str, str, int | None]],
    recording_path: str | None = None,
) -> None:
    """Completes the record, with the transcript as spoken. Raises after a few failed tries."""
    status = "failed" if end_reason in _FAILED_REASONS else "completed"
    ended_at = datetime.now(UTC)
    for attempt in range(1, FINISH_TRIES + 1):
        try:
            async with asyncio.timeout(FINISH_TIMEOUT_S):
                async with database.tenant(opened.org_id) as connection:
                    # A repeat after a lost commit reply changes nothing.
                    await calls.finish_call(
                        connection,
                        opened.org_id,
                        opened.call_id,
                        status,
                        end_reason,
                        ended_at,
                        metrics,
                        usage,
                        [calls.Turn(*turn) for turn in turns],
                        recording_path=recording_path,
                    )
            return
        except Exception:
            if attempt == FINISH_TRIES:
                raise
            await asyncio.sleep(RETRY_DELAY_S)
