"""Follow-up routes."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import Field, StrictBool

from app.api.deps import Db, SignedIn
from app.api.leads import Body, Now, actor
from app.domain import followups

router = APIRouter(prefix="/api/followups")


class NewFollowup(Body):
    lead_id: UUID
    kind: str = Field(max_length=40)
    reason: str = Field(max_length=followups.MAX_REASON)
    due_at: datetime
    handler: Literal["person", "ai"] = "person"
    customer_agreed: StrictBool = False


class FollowupPatch(Body):
    """A field left out, or null, is unchanged."""

    handler: Literal["person", "ai"] | None = None
    customer_agreed: StrictBool = False
    reason: str | None = Field(None, max_length=followups.MAX_REASON)
    due_at: datetime | None = None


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
async def create(
    body: NewFollowup, request: Request, user: SignedIn, db: Db, now: Now
) -> followups.Followup:
    """An open follow-up of the same kind for the lead is updated, not duplicated."""
    mode = request.app.state.settings.outbound_mode
    async with db.tenant(user.org_id) as connection:
        return await followups.create_followup(
            connection, user.org_id, actor(user), **body.model_dump(), mode=mode, now=now
        )


@router.patch("/{followup_id}")
async def update(
    followup_id: UUID, body: FollowupPatch, request: Request, user: SignedIn, db: Db, now: Now
) -> followups.Followup:
    mode = request.app.state.settings.outbound_mode
    async with db.tenant(user.org_id) as connection:
        return await followups.update_followup(
            connection,
            user.org_id,
            actor(user),
            followup_id,
            **body.model_dump(),
            mode=mode,
            now=now,
        )


@router.post("/{followup_id}/complete")
async def complete(followup_id: UUID, user: SignedIn, db: Db, now: Now) -> followups.Followup:
    async with db.tenant(user.org_id) as connection:
        return await followups.complete_followup(
            connection, user.org_id, actor(user), followup_id, now=now
        )
