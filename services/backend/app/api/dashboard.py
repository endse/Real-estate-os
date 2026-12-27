"""The CRM's first page."""

from fastapi import APIRouter

from app.api.calls import list_items
from app.api.deps import Db, SignedIn
from app.api.leads import Now
from app.domain import calls, dashboard, visits

router = APIRouter(prefix="/api/dashboard")

_SHOWN = 5


@router.get("")
async def get_dashboard(user: SignedIn, db: Db, now: Now) -> dict:
    async with db.tenant(user.org_id) as connection:
        page = await calls.list_calls(connection, user.org_id, limit=_SHOWN)
        return {
            **await dashboard.counts(connection, user.org_id, now),
            "upcoming_visits": await visits.upcoming_visits(connection, user.org_id, now, _SHOWN),
            "recent_calls": await list_items(connection, user.org_id, page.items),
        }
