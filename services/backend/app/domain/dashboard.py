"""The counts and short lists on the CRM's first page."""

from datetime import datetime, time, timedelta
from typing import Any, get_args
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain import leads
from app.domain.visits import org_timezone, require_aware

# A visit counts on the day it was booked. Cancelled ones, left behind by moves too, do not.
_COUNTS = text(
    "SELECT"
    " (SELECT count(*) FROM calls WHERE org_id = :org"
    "  AND started_at >= :since AND started_at < :until) AS calls,"
    " (SELECT count(*) FROM leads WHERE org_id = :org"
    "  AND created_at >= :since AND created_at < :until) AS new_leads,"
    " (SELECT count(*) FROM visits WHERE org_id = :org AND status <> 'cancelled'"
    "  AND created_at >= :since AND created_at < :until) AS visits_booked"
)


async def counts(connection: AsyncConnection, org_id: UUID, now: datetime) -> dict[str, Any]:
    """Days are the organisation's. The last 7 days are today and the six before it."""
    now = require_aware(now)
    zone = await org_timezone(connection, org_id)
    today = now.astimezone(zone).date()
    until = datetime.combine(today + timedelta(days=1), time.min, zone)
    result: dict[str, Any] = {}
    for name, days in (("today", 1), ("last_7_days", 7)):
        since = datetime.combine(today - timedelta(days=days - 1), time.min, zone)
        row = await connection.execute(_COUNTS, {"org": org_id, "since": since, "until": until})
        result[name] = dict(row.one()._mapping)

    row = await connection.execute(
        text(
            "SELECT count(*) AS open_followups,"
            " count(*) FILTER (WHERE due_at < :now) AS overdue_followups"
            " FROM followups WHERE org_id = :org AND status = 'open'"
        ),
        {"org": org_id, "now": now},
    )
    result |= dict(row.one()._mapping)

    rows = await connection.execute(
        text("SELECT status, count(*) AS n FROM leads WHERE org_id = :org GROUP BY status"),
        {"org": org_id},
    )
    by_status = dict.fromkeys(get_args(leads.Status), 0)
    by_status.update({r.status: r.n for r in rows})
    result["leads_by_status"] = by_status
    return result
