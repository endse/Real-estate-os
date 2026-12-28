"""The pictures of a listing: rows in the database, files under DATA_DIR/property_images.

Files are written before their row commits and removed if it does not: wrap the transaction in
removed_on_failure(). Files of deleted rows are removed by the caller after the commit.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.common import Actor, DomainError, NotFound, record_audit
from app.domain.images import Rendered

logger = logging.getLogger(__name__)

MAX_IMAGES = 10
MAX_CAPTION = 120
Kind = Literal["photo", "floor_plan"]
Size = Literal["thumb", "full"]
_SIZES: tuple[Size, ...] = ("full", "thumb")
_COLUMNS = "id, kind, caption, is_drawing, width, height"


@dataclass(frozen=True)
class PropertyImage:
    id: UUID
    kind: Kind
    caption: str | None
    is_drawing: bool
    width: int
    height: int


def file_path(data_dir: str, org_id: UUID, property_id: UUID, image_id: UUID, size: Size) -> Path:
    folder = Path(data_dir) / "property_images" / str(org_id) / str(property_id)
    return folder / f"{image_id}-{size}.webp"


def _files(data_dir: str, org_id: UUID, property_id: UUID, image_id: UUID) -> list[Path]:
    return [file_path(data_dir, org_id, property_id, image_id, size) for size in _SIZES]


def remove_files(paths: Iterable[Path]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            # A file being sent cannot be removed on Windows. No row points at it any more.
            logger.warning("Could not remove %s: %s", path.name, type(error).__name__)


@asynccontextmanager
async def removed_on_failure() -> AsyncIterator[list[Path]]:
    """Collects the files written inside, and removes them if the block or its commit fails."""
    written: list[Path] = []
    try:
        yield written
    except BaseException:
        remove_files(written)
        raise


def clean_caption(caption: str | None) -> str | None:
    cleaned = " ".join((caption or "").replace("\x00", "").split())
    if len(cleaned) > MAX_CAPTION:
        raise DomainError("invalid", f"The caption is longer than {MAX_CAPTION} characters.")
    return cleaned or None


async def lock_property(connection: AsyncConnection, org_id: UUID, property_id: UUID) -> None:
    """One change at a time to a listing's pictures, so the limit and the order hold."""
    found = await connection.scalar(
        text("SELECT 1 FROM properties WHERE org_id = :org AND id = :id FOR NO KEY UPDATE"),
        {"org": org_id, "id": property_id},
    )
    if found is None:
        raise NotFound("Property")


async def for_properties(
    connection: AsyncConnection, org_id: UUID, property_ids: Sequence[UUID]
) -> dict[UUID, list[PropertyImage]]:
    """In display order. One query however many listings."""
    found: dict[UUID, list[PropertyImage]] = {property_id: [] for property_id in property_ids}
    if not found:
        return found
    rows = await connection.execute(
        text(
            f"SELECT property_id, {_COLUMNS} FROM property_images"
            " WHERE org_id = :org AND property_id = ANY(:ids) ORDER BY position, created_at, id"
        ),
        {"org": org_id, "ids": list(found)},
    )
    for row in rows:
        data = dict(row._mapping)
        found[data.pop("property_id")].append(PropertyImage(**data))
    return found


def _write(files: list[tuple[Path, bytes]]) -> None:
    for path, data in files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


async def add_image(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    property_id: UUID,
    rendered: Rendered,
    *,
    kind: str,
    caption: str | None = None,
    is_drawing: bool = False,
    position: int | None = None,
    data_dir: str,
    written: list[Path],
) -> PropertyImage:
    """Writes the files, listing them in `written`, and adds the row. Last unless told where."""
    if kind not in ("photo", "floor_plan"):
        raise DomainError("invalid", "Kind must be photo or floor_plan.")
    caption = clean_caption(caption)
    await lock_property(connection, org_id, property_id)
    count, after_last = (
        await connection.execute(
            text(
                "SELECT count(*), COALESCE(max(position) + 1, 0) FROM property_images"
                " WHERE org_id = :org AND property_id = :property"
            ),
            {"org": org_id, "property": property_id},
        )
    ).one()
    if count >= MAX_IMAGES:
        raise DomainError("too_many_images", f"A property can have {MAX_IMAGES} images.")
    image_id = uuid4()
    paths = _files(data_dir, org_id, property_id, image_id)
    written.extend(paths)
    await asyncio.to_thread(_write, list(zip(paths, (rendered.full, rendered.thumb), strict=True)))
    row = (
        await connection.execute(
            text(
                "INSERT INTO property_images (id, org_id, property_id, kind, caption, is_drawing,"
                " width, height, position) VALUES (:id, :org, :property, :kind, :caption,"
                f" :drawing, :width, :height, :position) RETURNING {_COLUMNS}"
            ),
            {
                "id": image_id,
                "org": org_id,
                "property": property_id,
                "kind": kind,
                "caption": caption,
                "drawing": is_drawing,
                "width": rendered.width,
                "height": rendered.height,
                "position": after_last if position is None else position,
            },
        )
    ).one()
    await record_audit(
        connection,
        org_id,
        actor,
        "property.image_added",
        "property",
        property_id,
        {"image_id": image_id},
    )
    return PropertyImage(**row._mapping)


async def property_of(connection: AsyncConnection, org_id: UUID, image_id: UUID) -> UUID:
    property_id = await connection.scalar(
        text("SELECT property_id FROM property_images WHERE org_id = :org AND id = :id"),
        {"org": org_id, "id": image_id},
    )
    if property_id is None:
        raise NotFound("Image")
    return property_id


async def delete_image(
    connection: AsyncConnection, org_id: UUID, actor: Actor, image_id: UUID, *, data_dir: str
) -> list[Path]:
    """Returns the files to remove once this has committed."""
    property_id = await property_of(connection, org_id, image_id)
    await lock_property(connection, org_id, property_id)
    result = await connection.execute(
        text("DELETE FROM property_images WHERE org_id = :org AND id = :id"),
        {"org": org_id, "id": image_id},
    )
    if result.rowcount == 0:
        raise NotFound("Image")
    await record_audit(
        connection,
        org_id,
        actor,
        "property.image_deleted",
        "property",
        property_id,
        {"image_id": image_id},
    )
    return _files(data_dir, org_id, property_id, image_id)


async def reorder(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    property_id: UUID,
    order: Sequence[UUID],
) -> list[PropertyImage]:
    await lock_property(connection, org_id, property_id)
    current = (await for_properties(connection, org_id, [property_id]))[property_id]
    by_id = {image.id: image for image in current}
    if len(order) != len(by_id) or set(order) != set(by_id):
        raise DomainError("invalid", "Give every image of this property exactly once.")
    for position, image_id in enumerate(order):
        await connection.execute(
            text(
                "UPDATE property_images SET position = :position WHERE org_id = :org AND id = :id"
            ),
            {"position": position, "org": org_id, "id": image_id},
        )
    await record_audit(
        connection, org_id, actor, "property.images_reordered", "property", property_id
    )
    return [by_id[image_id] for image_id in order]
