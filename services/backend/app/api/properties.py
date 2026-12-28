"""Listing routes. Everything that changes a listing is for admins."""

import asyncio
from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field, StrictBool, StrictInt, model_validator

from app.api.deps import Admin, Db, SignedIn
from app.api.leads import Body, Now, PageSize, actor, in_org_time
from app.api.uploads import read_upload
from app.domain import properties, visits
from app.domain.common import DomainError

router = APIRouter(prefix="/api/properties")


class PropertyPatch(Body):
    published: StrictBool | None = None
    available: StrictBool | None = None

    @model_validator(mode="after")
    def _something(self) -> "PropertyPatch":
        if self.published is None and self.available is None:
            raise ValueError("Give published or available as true or false.")
        return self


@router.get("")
async def list_properties(
    user: SignedIn,
    db: Db,
    published: bool | None = None,
    available: bool | None = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: PageSize = 50,
) -> dict:
    async with db.tenant(user.org_id) as connection:
        page = await properties.list_properties(
            connection,
            user.org_id,
            published=published,
            available=available,
            cursor=cursor,
            limit=limit,
        )
        return await in_org_time(connection, user.org_id, page)


@router.get("/{property_id}")
async def get_property(property_id: UUID, user: SignedIn, db: Db) -> dict:
    async with db.tenant(user.org_id) as connection:
        item = await properties.get_property(connection, user.org_id, property_id)
        return await in_org_time(connection, user.org_id, item)


class _Details(Body):
    """The limits are those of the CSV import, applied by the domain."""

    name: str | None = None
    city: str | None = None
    locality: str | None = None
    property_type: str | None = None
    price_inr: StrictInt | None = None
    bhk: StrictInt | None = None
    carpet_area_sqft: StrictInt | None = None
    possession: str | None = None
    amenities: list[str] | None = Field(None, max_length=200)
    purposes: list[str] | None = Field(None, max_length=200)


class NewProperty(_Details):
    external_ref: str
    name: str
    city: str
    locality: str
    property_type: str
    price_inr: StrictInt


@router.post("", status_code=201)
async def create_property(body: NewProperty, admin: Admin, db: Db) -> dict:
    async with db.tenant(admin.org_id) as connection:
        item = await properties.create_property(
            connection, admin.org_id, actor(admin), body.model_dump(exclude_unset=True)
        )
        return await in_org_time(connection, admin.org_id, item)


@router.patch("/{property_id}/details")
async def update_details(property_id: UUID, body: _Details, admin: Admin, db: Db) -> dict:
    async with db.tenant(admin.org_id) as connection:
        item = await properties.update_details(
            connection, admin.org_id, actor(admin), property_id, body.model_dump(exclude_unset=True)
        )
        return await in_org_time(connection, admin.org_id, item)


@router.post("/import", response_model=None)
async def import_properties(
    request: Request,
    admin: Admin,
    db: Db,
    now: Now,
    publish: bool = False,
    dry_run: bool = False,
) -> dict | JSONResponse:
    data, _ = await read_upload(
        request,
        max_bytes=properties.MAX_BYTES,
        too_large=DomainError("too_large", "The file is larger than 2 MB."),
        missing=DomainError("invalid", 'Send the CSV as a multipart upload in the field "file".'),
    )
    async with db.tenant(admin.org_id) as connection:
        zone = await visits.org_timezone(connection, admin.org_id)
        parsed = await asyncio.to_thread(
            properties.parse_csv, data, today=now.astimezone(zone).date()
        )
        if parsed.errors:
            error = {
                "code": "invalid_rows",
                "message": "Fix the errors in the file. Nothing was imported.",
                "rows": [asdict(row) for row in parsed.errors],
            }
            return JSONResponse({"error": error}, status_code=422)
        result = None
        if not dry_run:
            result = await properties.import_properties(
                connection, admin.org_id, actor(admin), parsed, publish
            )
    return {
        "dry_run": dry_run,
        "rows": len(parsed.rows),
        "created": result.created if result else 0,
        "updated": result.updated if result else 0,
    }


@router.patch("/{property_id}")
async def update_property(property_id: UUID, body: PropertyPatch, admin: Admin, db: Db) -> dict:
    who = actor(admin)
    async with db.tenant(admin.org_id) as connection:
        if body.published is not None:
            item = await properties.set_published(
                connection, admin.org_id, who, property_id, body.published
            )
        if body.available is not None:
            item = await properties.set_available(
                connection, admin.org_id, who, property_id, body.available
            )
        return await in_org_time(connection, admin.org_id, item)


@router.post("/{property_id}/verify-price")
async def verify_price(property_id: UUID, admin: Admin, db: Db, now: Now) -> dict:
    async with db.tenant(admin.org_id) as connection:
        item = await properties.verify_price(
            connection, admin.org_id, actor(admin), property_id, now=now
        )
        return await in_org_time(connection, admin.org_id, item)
