"""Call summaries: the queue of calls to summarise, saving results and reading them back."""

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain import leads
from app.domain.calls import Turn
from app.domain.common import Actor, DomainError, NotFound, record_activity
from app.domain.visits import org_timezone

# What the voice session puts in calls.metrics when the model "heard" a silent line.
IMAGINED_SPEECH = "caller words without any sound"
_BUDGETS = ("budget_min_inr", "budget_max_inr")
# Only the latest claim of a job that is still pending may change it.
_HELD = " WHERE org_id = :org AND call_id = :call AND status = 'pending' AND attempts = :attempts"


async def queue(
    connection: AsyncConnection, org_id: UUID, call_id: UUID, status: str, turns: Sequence[Turn]
) -> None:
    """Adds the job for a call that has just ended. Nothing to read means nothing to summarise."""
    spoken = any(t.speaker == "caller" and t.text.replace("\x00", "").strip() for t in turns)
    await connection.execute(
        text(
            "INSERT INTO call_summaries (org_id, call_id, status) VALUES (:org, :call, :status)"
            " ON CONFLICT (call_id) DO NOTHING"
        ),
        {
            "org": org_id,
            "call": call_id,
            "status": "pending" if status == "completed" and spoken else "skipped",
        },
    )


async def claim(
    connection: AsyncConnection, lease_seconds: int, max_attempts: int
) -> tuple[UUID, UUID, int] | None:
    """(org_id, call_id, attempts) of one due job, across organisations."""
    result = await connection.execute(
        text("SELECT org_id, call_id, attempts FROM claim_summary_job(:lease, :max)"),
        {"lease": lease_seconds, "max": max_attempts},
    )
    row = result.one_or_none()
    return None if row is None else (row.org_id, row.call_id, row.attempts)


async def recorded(connection: AsyncConnection, org_id: UUID, call_id: UUID) -> list[str]:
    """What the call left in the CRM, in plain words: visits first, then follow-ups."""
    zone = await org_timezone(connection, org_id)
    key = {"org": org_id, "call": call_id}

    def when(moment: datetime) -> str:
        local = moment.astimezone(zone)
        half = "AM" if local.hour < 12 else "PM"
        return f"{local:%A} {local.day} {local:%B}, {local.hour % 12 or 12}:{local:%M} {half}"

    visits = await connection.execute(
        text(
            "SELECT p.name, v.starts_at, v.reference, v.status FROM visits v"
            " JOIN properties p ON p.org_id = v.org_id AND p.id = v.property_id"
            " WHERE v.org_id = :org AND v.call_id = :call ORDER BY v.starts_at"
        ),
        key,
    )
    followups = await connection.execute(
        text(
            "SELECT reason, due_at FROM followups"
            " WHERE org_id = :org AND call_id = :call AND status = 'open' ORDER BY due_at"
        ),
        key,
    )
    return [
        f"Site visit {row.status}: {row.name}, {when(row.starts_at)}, reference {row.reference}"
        for row in visits
    ] + [f"Follow-up for the team, due {when(row.due_at)}: {row.reason}" for row in followups]


async def fail(
    connection: AsyncConnection,
    org_id: UUID,
    call_id: UUID,
    attempts: int,
    code: str,
    retry_in: float | None,
) -> None:
    """Tries again after retry_in seconds, or gives up if that is None."""
    await connection.execute(
        text(
            "UPDATE call_summaries SET status = :status, error_code = :code, lease_until = NULL,"
            " run_after = now() + make_interval(secs => :delay), updated_at = now()" + _HELD
        ),
        {
            "status": "failed" if retry_in is None else "pending",
            "code": code,
            "delay": float(retry_in or 0),
            "org": org_id,
            "call": call_id,
            "attempts": attempts,
        },
    )


async def release(connection: AsyncConnection, org_id: UUID, call_id: UUID, attempts: int) -> None:
    """Hands back a job the worker is stopping in the middle of. The attempt does not count."""
    await connection.execute(
        text(
            "UPDATE call_summaries SET lease_until = NULL, attempts = attempts - 1,"
            " updated_at = now()" + _HELD
        ),
        {"org": org_id, "call": call_id, "attempts": attempts},
    )


async def save(
    connection: AsyncConnection,
    org_id: UUID,
    call_id: UUID,
    attempts: int,
    *,
    model: str,
    summary: str,
    interest: str,
    requirements: list[dict[str, Any]],
    objections: list[dict[str, Any]],
    next_step: str | None,
) -> bool:
    """Stores a verified summary and fills the lead's blanks. False if the job is no longer ours.

    requirements and objections must already have been checked against the transcript.
    """
    saved = await connection.execute(
        text(
            "UPDATE call_summaries SET status = 'done', summary = :summary, interest = :interest,"
            " requirements = CAST(:requirements AS jsonb),"
            " objections = CAST(:objections AS jsonb), next_step = :next_step, model = :model,"
            " error_code = NULL, lease_until = NULL, updated_at = now()" + _HELD
        ),
        {
            "summary": summary,
            "interest": interest,
            "requirements": json.dumps(requirements),
            "objections": json.dumps(objections),
            "next_step": next_step,
            "model": model,
            "org": org_id,
            "call": call_id,
            "attempts": attempts,
        },
    )
    if saved.rowcount == 0:
        return False
    result = await connection.execute(
        text("SELECT lead_id, metrics FROM calls WHERE org_id = :org AND id = :id"),
        {"org": org_id, "id": call_id},
    )
    call = result.one()
    if call.lead_id is None:
        return True
    metrics = json.loads(call.metrics) if isinstance(call.metrics, str) else call.metrics
    actor = Actor("ai", call_id=call_id)
    if IMAGINED_SPEECH not in ((metrics or {}).get("errors") or []):
        wanted = {item["field"]: item["value"] for item in requirements}
        await _fill_blanks(connection, org_id, call.lead_id, actor, wanted)
    await record_activity(
        connection,
        org_id,
        call.lead_id,
        actor,
        "call_summary",
        f"Call summary: {summary}",
        {"call_id": call_id, "interest": interest},
    )
    return True


async def _fill_blanks(
    connection: AsyncConnection, org_id: UUID, lead_id: UUID, actor: Actor, wanted: dict[str, Any]
) -> None:
    lead = await leads.get_lead(connection, org_id, lead_id, for_update=True)
    if lead.status == "do_not_contact" or lead.do_not_contact_at is not None:
        return
    blanks = {name: value for name, value in wanted.items() if getattr(lead, name) is None}
    # The two ends are one budget: a stored end is never paired with one from another source.
    if any(getattr(lead, name) is not None for name in _BUDGETS):
        for name in _BUDGETS:
            blanks.pop(name, None)
    if not blanks:
        return
    try:
        async with connection.begin_nested():
            await leads.update_requirements(
                connection, org_id, lead_id, actor, leads.Requirements(**blanks)
            )
    except DomainError:
        pass  # the lead keeps what it had; the summary is still saved


async def for_calls(
    connection: AsyncConnection, org_id: UUID, call_ids: list[UUID]
) -> dict[UUID, dict[str, Any]]:
    """What the CRM shows for each call that has a summary row. No error codes."""
    rows = await connection.execute(
        text(
            "SELECT call_id, status, summary, interest, next_step, requirements, objections,"
            " updated_at FROM call_summaries WHERE org_id = :org AND call_id = ANY(:ids)"
        ),
        {"org": org_id, "ids": call_ids},
    )

    def stored(value: Any) -> Any:
        return json.loads(value) if isinstance(value, str) else value

    return {
        row.call_id: {
            "status": row.status,
            "text": row.summary,
            "interest": row.interest,
            "next_step": row.next_step,
            "requirements": stored(row.requirements),
            "objections": stored(row.objections),
            "updated_at": row.updated_at,
        }
        for row in rows
    }


async def retry(connection: AsyncConnection, org_id: UUID, call_id: UUID) -> None:
    """Queues a failed summary again, with a fresh set of attempts."""
    key = {"org": org_id, "call": call_id}
    found = await connection.scalar(
        text("SELECT 1 FROM calls WHERE org_id = :org AND id = :call"), key
    )
    if found is None:
        raise NotFound("Call")
    changed = await connection.execute(
        text(
            "UPDATE call_summaries SET status = 'pending', attempts = 0, run_after = now(),"
            " lease_until = NULL, error_code = NULL, updated_at = now()"
            " WHERE org_id = :org AND call_id = :call AND status = 'failed'"
        ),
        key,
    )
    if changed.rowcount == 0:
        raise DomainError("conflict", "Only a failed summary can be tried again.")
