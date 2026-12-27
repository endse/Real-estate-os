"""Call records: the call, its transcript and the tools it ran."""

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.common import Actor, DomainError, NotFound, record_activity
from app.domain.visits import org_timezone, require_aware

MAX_PAGE = 100

_CALLS = (
    "SELECT id, customer_id, lead_id, telephony_provider, provider_call_id, direction,"
    " voice_provider, voice_model, status, end_reason, started_at, ended_at, metrics, usage,"
    " recording_path FROM calls"
)


@dataclass(frozen=True)
class Turn:
    speaker: str  # "caller" or "agent"
    text: str
    start_ms: int | None = None


@dataclass(frozen=True)
class Call:
    id: UUID
    customer_id: UUID | None
    lead_id: UUID | None
    telephony_provider: str
    provider_call_id: str
    direction: str
    voice_provider: str
    voice_model: str
    status: str
    end_reason: str | None
    started_at: datetime
    ended_at: datetime | None
    metrics: dict[str, Any] | None
    usage: dict[str, Any] | None
    recording_path: str | None = None
    """Relative to the data directory."""
    transcript: tuple[Turn, ...] = ()  # filled by get_call and finish_call only


@dataclass(frozen=True)
class CallPage:
    items: list[Call]
    next_cursor: str | None


@dataclass(frozen=True)
class ToolInvocation:
    call_id: UUID
    provider_tool_call_id: str
    name: str
    arguments: Any
    result: Any
    duration_ms: int


def _json(value: Any) -> Any:
    """jsonb comes back from a text() query as a string."""
    return json.loads(value) if isinstance(value, str) else value


def _dump(value: Any) -> str | None:
    """Postgres cannot store a NUL character in jsonb, and model or caller text may hold one."""
    if value is None:
        return None
    return json.dumps(value, default=str).replace("\\u0000", "")


def _call(row, zone: ZoneInfo) -> Call:
    return Call(
        id=row.id,
        customer_id=row.customer_id,
        lead_id=row.lead_id,
        telephony_provider=row.telephony_provider,
        provider_call_id=row.provider_call_id,
        direction=row.direction,
        voice_provider=row.voice_provider,
        voice_model=row.voice_model,
        status=row.status,
        end_reason=row.end_reason,
        started_at=row.started_at.astimezone(zone),
        ended_at=None if row.ended_at is None else row.ended_at.astimezone(zone),
        metrics=_json(row.metrics),
        usage=_json(row.usage),
        recording_path=row.recording_path,
    )


async def _row(connection: AsyncConnection, call_id: UUID, lock: bool = False):
    suffix = " FOR UPDATE" if lock else ""
    result = await connection.execute(text(f"{_CALLS} WHERE id = :id{suffix}"), {"id": call_id})
    row = result.one_or_none()
    if row is None:
        raise NotFound("Call")
    return row


async def start_call(
    connection: AsyncConnection,
    org_id: UUID,
    telephony_provider: str,
    provider_call_id: str,
    direction: str,
    voice_provider: str,
    voice_model: str,
    customer_id: UUID | None = None,
    lead_id: UUID | None = None,
    *,
    started_at: datetime,
) -> Call:
    """Creates the record, or returns the existing one for this telephony call unchanged."""
    started_at = require_aware(started_at)
    if direction not in ("inbound", "outbound"):
        raise DomainError("invalid_direction", "The direction must be inbound or outbound.")
    zone = await org_timezone(connection, org_id)
    if lead_id is not None:
        result = await connection.execute(
            text("SELECT customer_id FROM leads WHERE id = :id"), {"id": lead_id}
        )
        lead = result.one_or_none()
        if lead is None:
            raise NotFound("Lead")
        customer_id = customer_id or lead.customer_id
    if customer_id is not None:
        found = await connection.scalar(
            text("SELECT id FROM customers WHERE id = :id"), {"id": customer_id}
        )
        if found is None:
            raise NotFound("Customer")

    key = {"telephony": telephony_provider, "external": provider_call_id}
    await connection.execute(
        text(
            "INSERT INTO calls (org_id, customer_id, lead_id, telephony_provider,"
            " provider_call_id, direction, voice_provider, voice_model, started_at)"
            " VALUES (:org, :customer, :lead, :telephony, :external, :direction, :voice, :model,"
            " :started) ON CONFLICT (telephony_provider, provider_call_id) DO NOTHING"
        ),
        {
            **key,
            "org": org_id,
            "customer": customer_id,
            "lead": lead_id,
            "direction": direction,
            "voice": voice_provider,
            "model": voice_model,
            "started": started_at,
        },
    )
    result = await connection.execute(
        text(f"{_CALLS} WHERE telephony_provider = :telephony AND provider_call_id = :external"),
        key,
    )
    row = result.one_or_none()
    if row is None:  # the id exists, but row-level security hides it
        raise DomainError("call_id_conflict", "This call id is already in use.")
    return _call(row, zone)


async def attach_lead(
    connection: AsyncConnection, org_id: UUID, call_id: UUID, lead_id: UUID
) -> Call:
    """Links a call to a lead, once. A call that already has a lead keeps it."""
    row = await _row(connection, call_id, lock=True)
    if row.lead_id is None:
        customer = await connection.scalar(
            text("SELECT customer_id FROM leads WHERE org_id = :org AND id = :id"),
            {"org": org_id, "id": lead_id},
        )
        if customer is None:
            raise NotFound("Lead")
        await connection.execute(
            text(
                "UPDATE calls SET lead_id = :lead, customer_id = COALESCE(customer_id, :customer)"
                " WHERE org_id = :org AND id = :id"
            ),
            {"lead": lead_id, "customer": customer, "org": org_id, "id": call_id},
        )
    return await get_call(connection, org_id, call_id)


async def get_call(connection: AsyncConnection, org_id: UUID, call_id: UUID) -> Call:
    zone = await org_timezone(connection, org_id)
    call = _call(await _row(connection, call_id), zone)
    rows = await connection.execute(
        text(
            "SELECT speaker, text, start_ms FROM transcript_turns WHERE call_id = :id ORDER BY seq"
        ),
        {"id": call_id},
    )
    return replace(call, transcript=tuple(Turn(r.speaker, r.text, r.start_ms) for r in rows))


async def finish_call(
    connection: AsyncConnection,
    org_id: UUID,
    call_id: UUID,
    status: str,
    end_reason: str,
    ended_at: datetime,
    metrics: dict[str, Any] | None,
    usage: dict[str, Any] | None,
    turns: Sequence[Turn],
    recording_path: str | None = None,
) -> Call:
    """Closes the call and writes its transcript once. A repeat changes nothing."""
    from app.domain import callbacks, summaries  # summaries imports Turn from here

    ended_at = require_aware(ended_at)
    if status not in ("completed", "failed"):
        raise DomainError("invalid_status", "A call ends as completed or failed.")
    if any(turn.speaker not in ("caller", "agent") for turn in turns):
        raise DomainError("invalid_speaker", "The speaker must be caller or agent.")
    # An outbound callback locks its customer and lead before the call row.
    callback = await callbacks.lock_for_call(connection, org_id, call_id)
    row = await _row(connection, call_id, lock=True)
    if row.status != "in_progress":
        return await get_call(connection, org_id, call_id)

    await connection.execute(
        text(
            "UPDATE calls SET status = :status, end_reason = :reason, ended_at = :ended,"
            " metrics = CAST(:metrics AS jsonb), usage = CAST(:usage AS jsonb),"
            " recording_path = :recording WHERE id = :id"
        ),
        {
            "status": status,
            "reason": end_reason,
            "ended": ended_at,
            "metrics": _dump(metrics),
            "usage": _dump(usage),
            "recording": recording_path,
            "id": call_id,
        },
    )
    if turns:
        await connection.execute(
            text(
                "INSERT INTO transcript_turns (org_id, call_id, seq, speaker, text, start_ms)"
                " VALUES (:org, :call, :seq, :speaker, :text, :start)"
            ),
            [
                {
                    "org": org_id,
                    "call": call_id,
                    "seq": seq,
                    "speaker": turn.speaker,
                    "text": turn.text.replace("\x00", ""),
                    "start": turn.start_ms,
                }
                for seq, turn in enumerate(turns)
            ],
        )
    await summaries.queue(connection, org_id, call_id, status, turns)
    if callback:
        spoke = any(turn.speaker == "caller" and turn.text.strip() for turn in turns)
        await callbacks.call_finished(connection, org_id, *callback, spoke, ended_at)
    if row.lead_id is not None:
        seconds = max(0, round((ended_at - row.started_at).total_seconds()))
        await record_activity(
            connection,
            org_id,
            row.lead_id,
            Actor("ai", call_id=call_id),
            "call",
            f"{row.direction.title()} call {status}, {seconds // 60} min {seconds % 60} s.",
            {"call_id": call_id, "status": status, "end_reason": end_reason},
        )
    return await get_call(connection, org_id, call_id)


async def get_tool_invocation(
    connection: AsyncConnection, org_id: UUID, call_id: UUID, provider_tool_call_id: str
) -> ToolInvocation | None:
    result = await connection.execute(
        text(
            "SELECT call_id, provider_tool_call_id, name, arguments, result, duration_ms"
            " FROM tool_invocations WHERE org_id = :org AND call_id = :call"
            " AND provider_tool_call_id = :tool"
        ),
        {"org": org_id, "call": call_id, "tool": provider_tool_call_id},
    )
    row = result.one_or_none()
    if row is None:
        return None
    return ToolInvocation(
        row.call_id,
        row.provider_tool_call_id,
        row.name,
        _json(row.arguments),
        _json(row.result),
        row.duration_ms,
    )


async def record_tool_invocation(
    connection: AsyncConnection,
    org_id: UUID,
    call_id: UUID,
    provider_tool_call_id: str,
    name: str,
    arguments: Any,
    result: Any,
    duration_ms: int,
) -> ToolInvocation:
    """Stores one tool run. For a repeated id the first one stored is returned unchanged."""
    await _row(connection, call_id)
    await connection.execute(
        text(
            "INSERT INTO tool_invocations (org_id, call_id, provider_tool_call_id, name,"
            " arguments, result, duration_ms) VALUES (:org, :call, :tool, :name,"
            " CAST(:arguments AS jsonb), CAST(:result AS jsonb), :duration)"
            " ON CONFLICT (call_id, provider_tool_call_id) DO NOTHING"
        ),
        {
            "org": org_id,
            "call": call_id,
            "tool": provider_tool_call_id,
            "name": name,
            # A JSON null is a value here; the columns are NOT NULL.
            "arguments": _dump(arguments) or "null",
            "result": _dump(result) or "null",
            "duration": duration_ms,
        },
    )
    return await get_tool_invocation(connection, org_id, call_id, provider_tool_call_id)


async def list_calls(
    connection: AsyncConnection,
    org_id: UUID,
    limit: int = 50,
    cursor: str | None = None,
    lead_id: UUID | None = None,
) -> CallPage:
    """Newest first. Pass next_cursor back to get the following page."""
    before_at = before_id = None
    if cursor is not None:
        try:
            moment, _, ident = cursor.partition("_")
            before_at, before_id = datetime.fromisoformat(moment), UUID(ident)
            require_aware(before_at)
        except (ValueError, DomainError):
            raise DomainError("invalid_cursor", "That page marker is not valid.") from None
    limit = max(1, min(limit, MAX_PAGE))
    zone = await org_timezone(connection, org_id)
    after = "" if cursor is None else " AND (started_at, id) < (:at, :id)"
    only = "" if lead_id is None else " AND lead_id = :lead"
    result = await connection.execute(
        text(
            f"{_CALLS} WHERE org_id = :org{only}{after}"
            " ORDER BY started_at DESC, id DESC LIMIT :limit"
        ),
        {"org": org_id, "lead": lead_id, "at": before_at, "id": before_id, "limit": limit + 1},
    )
    rows = result.all()
    more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if more:
        # "Z" and "_" need no escaping in a URL, unlike "+00:00".
        at = rows[-1].started_at.astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z")
        next_cursor = f"{at}_{rows[-1].id}"
    return CallPage([_call(row, zone) for row in rows], next_cursor)
