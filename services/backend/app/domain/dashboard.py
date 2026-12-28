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
    """Days are the organisation's. `daily` is the last 7 days, today last."""
    now = require_aware(now)
    zone = await org_timezone(connection, org_id)
    today = now.astimezone(zone).date()
    daily: list[dict[str, Any]] = []
    for back in range(6, -1, -1):
        day = today - timedelta(days=back)
        window = {
            "since": datetime.combine(day, time.min, zone),
            "until": datetime.combine(day + timedelta(days=1), time.min, zone),
        }
        row = await connection.execute(_COUNTS, {"org": org_id, **window})
        daily.append({"date": day.isoformat(), **row.one()._mapping})
    names = ("calls", "new_leads", "visits_booked")
    result: dict[str, Any] = {
        "today": {name: daily[-1][name] for name in names},
        "last_7_days": {name: sum(day[name] for day in daily) for name in names},
        "daily": daily,
    }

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
