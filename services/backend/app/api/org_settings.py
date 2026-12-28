"""The admin's agent settings."""

from dataclasses import asdict
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import StrictInt, StrictStr, field_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api.deps import Admin, Db
from app.api.leads import Body, actor
from app.domain import org_settings

router = APIRouter(prefix="/api/org-settings")


class OrgSettingsPatch(Body):
    """A field left out is unchanged."""

    agent_name: StrictStr | None = None
    visit_minutes: StrictInt | None = None
    price_fresh_days: StrictInt | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Leave this out instead of sending null.")
        return value


async def _view(connection: AsyncConnection, org_id: UUID, request: Request) -> dict:
    stored = await org_settings.read(connection, org_id)
    browser_calls = request.app.state.settings.browser_call_url is not None
    return {**asdict(stored), "browser_calls": browser_calls}


@router.get("")
async def read_settings(admin: Admin, db: Db, request: Request) -> dict:
    async with db.tenant(admin.org_id) as connection:
        return await _view(connection, admin.org_id, request)


@router.patch("")
async def change_settings(body: OrgSettingsPatch, admin: Admin, db: Db, request: Request) -> dict:
    async with db.tenant(admin.org_id) as connection:
        changes = body.model_dump(exclude_unset=True)
        await org_settings.update(connection, admin.org_id, actor(admin), changes)
        return await _view(connection, admin.org_id, request)
