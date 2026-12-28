"""The pictures of listings. Anyone signed in may look; only admins change them."""

import asyncio
from dataclasses import asdict
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from pydantic import Field

from app.api.deps import Admin, Db, SignedIn
from app.api.leads import Body, actor
from app.api.uploads import read_upload
from app.domain import images, property_images
from app.domain.common import DomainError, NotFound

router = APIRouter(prefix="/api")


class ImageOrder(Body):
    order: list[UUID] = Field(max_length=100)


@router.get("/property-images/{image_id}")
async def get_image(
    image_id: UUID,
    request: Request,
    user: SignedIn,
    db: Db,
    size: property_images.Size = "full",
) -> FileResponse:
    async with db.tenant(user.org_id) as connection:
        property_id = await property_images.property_of(connection, user.org_id, image_id)
    path = property_images.file_path(
        request.app.state.settings.data_dir, user.org_id, property_id, image_id, size
    )
    if not path.is_file():
        raise NotFound("Image")
    return FileResponse(
        path,
        media_type="image/webp",
        headers={
            "Cache-Control": "private, max-age=86400",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )


@router.post("/properties/{property_id}/images", status_code=201)
async def add_image(property_id: UUID, request: Request, admin: Admin, db: Db) -> dict:
    missing = DomainError(
        "invalid", 'Send a multipart upload with the fields "file", "kind" and, if any, "caption".'
    )
    data, fields = await read_upload(
        request,
        max_bytes=images.MAX_BYTES,
        too_large=images.too_large(),
        missing=missing,
        max_fields=2,
    )
    if "kind" not in fields or fields.keys() - {"kind", "caption"}:
        raise missing
    # Before the costly decoding.
    async with db.tenant(admin.org_id) as connection:
        await property_images.lock_property(connection, admin.org_id, property_id)
    rendered = await images.render_off_loop(data)
    async with property_images.removed_on_failure() as written:
        async with db.tenant(admin.org_id) as connection:
            image = await property_images.add_image(
                connection,
                admin.org_id,
                actor(admin),
                property_id,
                rendered,
                kind=fields["kind"],
                caption=fields.get("caption"),
                data_dir=request.app.state.settings.data_dir,
                written=written,
            )
    return asdict(image)


@router.patch("/properties/{property_id}/images")
async def reorder_images(property_id: UUID, body: ImageOrder, admin: Admin, db: Db) -> list[dict]:
    async with db.tenant(admin.org_id) as connection:
        found = await property_images.reorder(
            connection, admin.org_id, actor(admin), property_id, body.order
        )
    return [asdict(image) for image in found]


@router.delete("/property-images/{image_id}", status_code=204)
async def delete_image(image_id: UUID, request: Request, admin: Admin, db: Db) -> None:
    async with db.tenant(admin.org_id) as connection:
        files = await property_images.delete_image(
            connection,
            admin.org_id,
            actor(admin),
            image_id,
            data_dir=request.app.state.settings.data_dir,
        )
    await asyncio.to_thread(property_images.remove_files, files)
