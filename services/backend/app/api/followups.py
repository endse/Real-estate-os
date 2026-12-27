"""Follow-up routes."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import Field

from app.api.deps import Db, SignedIn
from app.api.leads import Body, Now, actor
from app.domain import followups

router = APIRouter(prefix="/api/followups")


class NewFollowup(Body):
    lead_id: UUID
    kind: str = Field(max_length=40)
    reason: str = Field(max_length=followups.MAX_REASON)
    due_at: datetime


@router.get("")
async def list_open(
    user: SignedIn,
    db: Db,
    now: Now,
    limit: Annotated[int, Query(ge=1, le=followups.MAX_LIST)] = 100,
) -> dict:
    async with db.tenant(user.org_id) as connection:
        return {"items": await followups.list_open(connection, user.org_id, now, limit)}


@router.post("", status_code=201)
async def create(body: NewFollowup, user: SignedIn, db: Db) -> followups.Followup:
    """An open follow-up of the same kind for the lead is updated, not duplicated."""
    async with db.tenant(user.org_id) as connection:
        return await followups.create_followup(
            connection, user.org_id, actor(user), **body.model_dump()
        )


@router.post("/{followup_id}/complete")
async def complete(followup_id: UUID, user: SignedIn, db: Db) -> followups.Followup:
    async with db.tenant(user.org_id) as connection:
        return await followups.complete_followup(connection, user.org_id, actor(user), followup_id)
