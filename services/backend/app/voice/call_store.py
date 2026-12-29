"""A call's record in the database: set up when the phone rings, completed when it ends."""

import asyncio
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import phonenumbers
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.agent.persona import CallContext
from app.db import Database
from app.domain import browser_calls, callbacks, calls, leads, visits
from app.domain.common import Actor, DomainError
from app.domain.phones import normalize_phone
from app.tools.call_tools import spoken_time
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


class CallbackRefused(Exception):
    """The callback attempt cannot be used. The call must never be treated as inbound."""


class BrowserCallRefused(Exception):
    """The token of a call from the CRM cannot be used."""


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
        # A call we placed that arrived without its token.
        if start.call_sid and await callbacks.is_outbound_call(connection, org_id, start.call_sid):
            raise CallbackRefused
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

        context = await _context(connection, org_id, lead, now)
    return OpenedCall(org_id, call.id, lead_id, lead.id if lead else None, context)


async def open_browser_call(
    database: Database,
    *,
    token: str | None,
    voice_provider: str,
    voice_model: str,
    now: datetime,
) -> OpenedCall:
    """A call from the CRM. The token, never a dialled number, picks the organisation and, if it
    names a phone number, the lead. The token is used and the call created in one transaction."""
    async with database.anonymous() as connection:
        found = await browser_calls.find_token(connection, token) if token else None
    if found is None:
        raise BrowserCallRefused
    org_id, token_id = found
    async with database.tenant(org_id) as connection:
        redeemed = await browser_calls.redeem(connection, org_id, token_id, now)
        if redeemed is None:
            raise BrowserCallRefused
        lead = None
        if redeemed.phone:
            lead, _ = await leads.open_lead(
                connection, org_id, Actor("ai"), redeemed.phone, "inbound_call"
            )
        lead_id = lead.id if lead else None
        call = await calls.start_call(
            connection,
            org_id,
            "browser",
            f"browser-{token_id.hex}",
            "inbound",
            voice_provider,
            voice_model,
            lead_id=lead_id,
            started_at=now,
        )
        await browser_calls.link_call(connection, org_id, token_id, call.id)
        context = await _context(connection, org_id, lead, now)
    return OpenedCall(org_id, call.id, lead_id, lead_id, context)


async def _upcoming_visits(
    connection: AsyncConnection, org_id: UUID, lead_id: UUID, now: datetime
) -> list[dict[str, str]]:
    result = await connection.execute(
        text(
            "SELECT p.name, v.starts_at, v.reference FROM visits v"
            " JOIN properties p ON p.id = v.property_id"
            " WHERE v.org_id = :org AND v.lead_id = :lead AND v.status = 'booked'"
            " AND v.starts_at > :now ORDER BY v.starts_at, v.id LIMIT 5"
        ),
        {"org": org_id, "lead": lead_id, "now": now},
    )
    zone = await visits.org_timezone(connection, org_id)
    return [
        {
            "property": row.name,
            "time": spoken_time(row.starts_at.astimezone(zone)),
            "reference": row.reference,
        }
        for row in result
    ]


async def _last_summary(connection: AsyncConnection, org_id: UUID, lead_id: UUID) -> str | None:
    row = (
        await connection.execute(
            text(
                "SELECT s.summary, s.next_step FROM call_summaries s"
                " JOIN calls c ON c.org_id = s.org_id AND c.id = s.call_id"
                " WHERE s.org_id = :org AND c.lead_id = :lead AND s.status = 'done'"
                " ORDER BY c.started_at DESC, c.id DESC LIMIT 1"
            ),
            {"org": org_id, "lead": lead_id},
        )
    ).one_or_none()
    if row is None or not (row.summary or "").strip():
        return None
    parts = [row.summary.strip()]
    if (row.next_step or "").strip():
        parts.append(f"Next step: {row.next_step.strip()}")
    return " ".join(parts)[:350]


async def _context(
    connection: AsyncConnection,
    org_id: UUID,
    lead: leads.Lead | None,
    now: datetime,
    *,
    outbound: bool = False,
) -> CallContext:
    result = await connection.execute(
        text("SELECT name, agent_name, timezone FROM organizations WHERE id = :org"),
        {"org": org_id},
    )
    org = result.one()
    city_rows = await connection.scalars(
        text(
            "SELECT DISTINCT city FROM properties"
            " WHERE org_id = :org AND published AND available ORDER BY city"
        ),
        {"org": org_id},
    )
    cities = tuple(city.strip() for city in city_rows if city and city.strip())
    local = now.astimezone(ZoneInfo(org.timezone))
    known: dict[str, Any] = {}
    booked: list[dict[str, str]] = []
    summary: str | None = None
    if lead:
        known = {name: v for name in _KNOWN_FIELDS if (v := getattr(lead, name)) is not None}
        booked = await _upcoming_visits(connection, org_id, lead.id, local)
        summary = await _last_summary(connection, org_id, lead.id)
    return CallContext(
        org.agent_name,
        org.name,
        local,
        known,
        outbound,
        visits=booked,
        last_summary=summary,
        available_cities=cities,
    )


async def _followup_context(
    connection: AsyncConnection, org_id: UUID, callback: callbacks.Locked, context: CallContext
) -> CallContext:
    """Why we are ringing for a follow-up callback."""
    purpose = await connection.scalar(
        text("SELECT reason FROM followups WHERE org_id = :org AND id = :id"),
        {"org": org_id, "id": callback.followup_id},
    )
    return replace(context, purpose=purpose)


async def _enquiry_context(
    connection: AsyncConnection, org_id: UUID, callback: callbacks.Locked, context: CallContext
) -> CallContext:
    """What the caller wrote in the enquiry form, if anything."""
    message = await connection.scalar(
        text("SELECT message FROM enquiries WHERE org_id = :org AND id = :id"),
        {"org": org_id, "id": callback.enquiry_id},
    )
    cleaned = (message or "").strip()[:400] or None
    return replace(context, enquiry_message=cleaned)


async def open_callback_call(
    database: Database,
    start: exotel.Start,
    *,
    token: str | None = None,
    dev_line: str | None = None,
    telephony_provider: str,
    voice_provider: str,
    voice_model: str,
    now: datetime,
) -> OpenedCall:
    """The answered outbound call: by its one-time token, or, for the dev phone only, the attempt
    now ringing for the organisation of `dev_line`. The from and to numbers are never used."""
    async with database.anonymous() as connection:
        if dev_line is not None:
            org_id = await connection.scalar(
                text("SELECT org_for_line(:line)"), {"line": dialled_line(dev_line)}
            )
            found = (org_id, None) if org_id else None
        else:
            found = await callbacks.find_token(connection, token) if token else None
    if found is None:
        raise CallbackRefused
    org_id, attempt_id = found
    async with database.tenant(org_id) as connection:
        if dev_line is not None:
            attempt_id = await callbacks.ringing_attempt(connection, org_id, now)
        callback = attempt_id and await callbacks.redeem(
            connection, org_id, attempt_id, now, dev_only=dev_line is not None
        )
        if not callback:
            raise CallbackRefused
        sid = start.call_sid or start.stream_sid
        call = await calls.start_call(
            connection,
            org_id,
            telephony_provider,
            sid,
            "outbound",
            voice_provider,
            voice_model,
            lead_id=callback.lead_id,
            started_at=now,
        )
        if (call.status, call.direction, call.lead_id) != (
            "in_progress",
            "outbound",
            callback.lead_id,
        ):
            raise CallbackRefused  # rolls back, leaving the token unused
        await callbacks.link_call(connection, org_id, attempt_id, call.id, sid)
        lead = await leads.get_lead(connection, org_id, callback.lead_id)
        context = await _context(connection, org_id, lead, now, outbound=True)
        if callback.followup_id:
            context = await _followup_context(connection, org_id, callback, context)
        elif callback.enquiry_id:
            context = await _enquiry_context(connection, org_id, callback, context)
    return OpenedCall(org_id, call.id, lead.id, lead.id, context)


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
