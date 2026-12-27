"""Listing routes. Everything that changes a listing is for admins."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import StrictBool, model_validator
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.api.deps import Admin, Db, SignedIn
from app.api.leads import Body, Now, PageSize, actor, in_org_time
from app.domain import properties, visits
from app.domain.common import DomainError

router = APIRouter(prefix="/api/properties")

# Room for the multipart headers and boundaries around a file of the largest size.
_MAX_UPLOAD = properties.MAX_BYTES + 16 * 1024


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


async def _read_upload(request: Request) -> bytes:
    """The "file" part of a multipart body. Stops receiving once the body is too large."""
    missing = DomainError("invalid", 'Send the CSV as a multipart upload in the field "file".')
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise missing

    async def capped() -> AsyncIterator[bytes]:
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > _MAX_UPLOAD:
                raise DomainError("too_large", "The file is larger than 2 MB.")
            yield chunk

    try:
        form = await MultiPartParser(request.headers, capped(), max_files=1, max_fields=0).parse()
    except (MultiPartException, ValueError):
        raise missing from None
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise missing
        data = await upload.read(properties.MAX_BYTES + 1)
    finally:
        await form.close()
    if len(data) > properties.MAX_BYTES:
        raise DomainError("too_large", "The file is larger than 2 MB.")
    return data


@router.post("/import", response_model=None)
async def import_properties(
    request: Request,
    admin: Admin,
    db: Db,
    now: Now,
    publish: bool = False,
    dry_run: bool = False,
) -> dict | JSONResponse:
    data = await _read_upload(request)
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
