"""Callbacks of a lead, and the admin's callback settings and enquiry forms."""

from dataclasses import asdict
from datetime import datetime, time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field, StrictBool, StringConstraints, field_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api.deps import Admin, Db, SignedIn
from app.api.leads import Body, Now, actor
from app.domain import callback_settings, callbacks

router = APIRouter(prefix="/api")

Clock = Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
Weekday = Annotated[int, Field(ge=0, le=6, strict=True)]


class SettingsPatch(Body):
    """A field left out is unchanged."""

    enabled: StrictBool | None = None
    opens: Clock | None = None
    closes: Clock | None = None
    weekdays: list[Weekday] | None = Field(None, min_length=1, max_length=7)
    max_attempts: int | None = Field(None, ge=1, le=3, strict=True)

    @field_validator("*", mode="before")
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Leave this out instead of sending null.")
        return value


class NewForm(Body):
    name: str = Field(min_length=1, max_length=callback_settings.MAX_FORM_NAME)
    consent_text: str = Field(min_length=1, max_length=callback_settings.MAX_CONSENT_TEXT)


class FormPatch(Body):
    active: StrictBool


@router.get("/leads/{lead_id}/callbacks")
async def list_for_lead(lead_id: UUID, user: SignedIn, db: Db) -> dict:
    async with db.tenant(user.org_id) as connection:
        return {"items": await callbacks.list_for_lead(connection, user.org_id, lead_id)}


@router.post("/callbacks/{callback_id}/cancel")
async def cancel(callback_id: UUID, user: SignedIn, db: Db, now: Now) -> callbacks.Callback:
    async with db.tenant(user.org_id) as connection:
        return await callbacks.cancel(connection, user.org_id, actor(user), callback_id, now)


async def _view(connection: AsyncConnection, org_id: UUID, request: Request, now: datetime) -> dict:
    mode = request.app.state.settings.outbound_mode
    stored = await callback_settings.read(connection, org_id)
    approval = await callback_settings.valid_approval(
        connection, org_id, stored.caller_id, mode, now
    )
    data = asdict(stored)
    data["opens"], data["closes"] = f"{stored.opens:%H:%M}", f"{stored.closes:%H:%M}"
    if approval:
        approval = asdict(approval)
        del approval["id"]
    forms = await callback_settings.list_forms(connection, org_id)
    return {"mode": mode, **data, "approval": approval, "forms": [asdict(f) for f in forms]}


@router.get("/callback-settings")
async def read_settings(admin: Admin, db: Db, request: Request, now: Now) -> dict:
    async with db.tenant(admin.org_id) as connection:
        return await _view(connection, admin.org_id, request, now)


@router.patch("/callback-settings")
async def change_settings(
    body: SettingsPatch, admin: Admin, db: Db, request: Request, now: Now
) -> dict:
    changes = body.model_dump(exclude_unset=True)
    for name in ("opens", "closes"):
        if name in changes:
            changes[name] = time.fromisoformat(changes[name])
    async with db.tenant(admin.org_id) as connection:
        if changes:
            await callback_settings.update(connection, admin.org_id, actor(admin), changes)
        return await _view(connection, admin.org_id, request, now)


@router.post("/enquiry-forms", status_code=201)
async def create_form(body: NewForm, admin: Admin, db: Db) -> callback_settings.Form:
    async with db.tenant(admin.org_id) as connection:
        return await callback_settings.create_form(
            connection, admin.org_id, actor(admin), body.name, body.consent_text
        )


@router.patch("/enquiry-forms/{key}")
async def update_form(key: str, body: FormPatch, admin: Admin, db: Db) -> callback_settings.Form:
    async with db.tenant(admin.org_id) as connection:
        return await callback_settings.set_form_active(
            connection, admin.org_id, actor(admin), key, body.active
        )
