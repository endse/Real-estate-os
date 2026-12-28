"""Invented listings with drawn pictures, for showing the product. All are marked is_demo."""

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db import Database
from app.domain import images, properties, property_images
from app.domain.common import Actor, DomainError, record_audit

# The listings seed-demo made. One still under its first name is one of ours to take over.
SAMPLE_PROPERTIES = Path(__file__).parents[1] / "tools" / "sample_properties.json"
_IMAGES = (("front", "photo"), ("plan", "floor_plan"))
_SAFE_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


@dataclass(frozen=True)
class DemoResult:
    created: int = 0
    refreshed: int = 0
    left_alone: list[str] = field(default_factory=list)
    """References used by listings that are not ours to change."""


@dataclass(frozen=True)
class _Listing:
    details: dict
    available: bool
    pictures: list[tuple[str, images.Rendered]]


def _load(folder: Path) -> list[_Listing]:
    """Reads and checks everything, so a bad file stops the run before anything is written."""
    source = folder / "properties.json"
    try:
        items = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise DomainError("invalid", f"Could not read {source}.") from None
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise DomainError("invalid", f"{source} must hold a list of listings.")
    listings, files = [], []
    for item in items:
        item = dict(item)
        available = item.pop("available", True)
        try:
            details = properties.check_details(item, require=True)
        except DomainError as error:
            ref = item.get("external_ref")
            raise DomainError("invalid", f"Listing {ref}: {error.message}") from None
        ref = details["external_ref"]
        if not _SAFE_REF.fullmatch(ref) or not isinstance(available, bool):
            raise DomainError("invalid", f"Listing {ref}: bad reference or availability.")
        paths = [(kind, folder / "images" / f"{ref}-{name}.webp") for name, kind in _IMAGES]
        for _, path in paths:
            if not path.is_file():
                raise DomainError("invalid", f"Missing image file: {path}")
        listings.append((details, available))
        files.append(paths)
    if len({details["external_ref"] for details, _ in listings}) != len(listings):
        raise DomainError("invalid", "A reference appears twice in the demo listings.")
    loaded = []
    for (details, available), paths in zip(listings, files, strict=True):
        pictures = []
        for kind, path in paths:
            try:
                pictures.append((kind, images.render(path.read_bytes())))
            except DomainError as error:
                raise DomainError("invalid", f"{path}: {error.message}") from None
        loaded.append(_Listing(details, available, pictures))
    return loaded


def load_listings(folder: Path) -> list[_Listing]:
    """The checked listings and their pictures, for add_listings."""
    return _load(folder)


async def add_demo_properties(
    db: Database,
    org_id: UUID,
    actor: Actor,
    folder: Path,
    *,
    data_dir: str,
    now: datetime | None = None,
) -> DemoResult:
    """Adds or refreshes the demo listings. Never deletes a listing."""
    listings = _load(folder)
    async with property_images.removed_on_failure() as written:
        async with db.tenant(org_id) as connection:
            result, replaced = await add_listings(
                connection,
                org_id,
                actor,
                listings,
                data_dir=data_dir,
                now=now or datetime.now(UTC),
                written=written,
            )
    property_images.remove_files(replaced)
    return result


async def add_listings(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    listings: list[_Listing],
    *,
    data_dir: str,
    now: datetime,
    written: list[Path],
) -> tuple[DemoResult, list[Path]]:
    """The same inside the caller's transaction, for listings from load_listings().

    Wrap that transaction in property_images.removed_on_failure(), giving its list as `written`,
    and remove the returned files of replaced pictures once it has committed.
    """
    samples = {
        item["property_id"]: item["name"]
        for item in json.loads(SAMPLE_PROPERTIES.read_text(encoding="utf-8"))
    }
    created, refreshed, left_alone, replaced = 0, 0, [], []
    for listing in listings:
        details = listing.details
        ref = details["external_ref"]
        found = (
            await connection.execute(
                text(
                    "SELECT id, name, is_demo FROM properties"
                    " WHERE org_id = :org AND external_ref = :ref FOR NO KEY UPDATE"
                ),
                {"org": org_id, "ref": ref},
            )
        ).one_or_none()
        if found and not (found.is_demo or samples.get(ref) == found.name):
            left_alone.append(ref)
            continue
        values = {
            **details,
            "org": org_id,
            "amenities": list(details["amenities"]),
            "purposes": list(details["purposes"]),
            "available": listing.available,
            "now": now,
        }
        property_id = await connection.scalar(
            text(
                "INSERT INTO properties (org_id, external_ref, name, city, locality,"
                " property_type, bhk, carpet_area_sqft, price_inr, price_verified_at,"
                " possession, amenities, purposes, published, available, is_demo)"
                " VALUES (:org, :external_ref, :name, :city, :locality, :property_type,"
                " :bhk, :carpet_area_sqft, :price_inr, :now, :possession,"
                " CAST(:amenities AS text[]), CAST(:purposes AS text[]), true,"
                " :available, true)"
                " ON CONFLICT (org_id, external_ref) DO UPDATE SET name = excluded.name,"
                " city = excluded.city, locality = excluded.locality,"
                " property_type = excluded.property_type, bhk = excluded.bhk,"
                " carpet_area_sqft = excluded.carpet_area_sqft,"
                " price_inr = excluded.price_inr,"
                " price_verified_at = excluded.price_verified_at,"
                " possession = excluded.possession, amenities = excluded.amenities,"
                " purposes = excluded.purposes, published = true,"
                " available = excluded.available, is_demo = true, updated_at = now()"
                " RETURNING id"
            ),
            values,
        )
        created += found is None
        refreshed += found is not None
        # Our earlier drawings make way for the new ones, in the same places. Pictures
        # that someone uploaded stay.
        old = (
            await connection.execute(
                text(
                    "SELECT id, kind, position FROM property_images WHERE org_id = :org"
                    " AND property_id = :property AND is_drawing ORDER BY position"
                ),
                {"org": org_id, "property": property_id},
            )
        ).all()
        places: dict[str, int] = {}
        for image in old:
            places.setdefault(image.kind, image.position)
            replaced += await property_images.delete_image(
                connection, org_id, actor, image.id, data_dir=data_dir
            )
        for kind, rendered in listing.pictures:
            await property_images.add_image(
                connection,
                org_id,
                actor,
                property_id,
                rendered,
                kind=kind,
                is_drawing=True,
                position=places.get(kind),
                data_dir=data_dir,
                written=written,
            )
    await record_audit(
        connection,
        org_id,
        actor,
        "properties.demo_added",
        "property",
        data={"created": created, "refreshed": refreshed, "left_alone": left_alone},
    )
    return DemoResult(created, refreshed, left_alone), replaced


async def unpublish_demo_properties(db: Database, org_id: UUID, actor: Actor) -> int:
    async with db.tenant(org_id) as connection:
        result = await connection.execute(
            text(
                "UPDATE properties SET published = false, updated_at = now()"
                " WHERE org_id = :org AND is_demo AND published"
            ),
            {"org": org_id},
        )
        await record_audit(
            connection,
            org_id,
            actor,
            "properties.demo_unpublished",
            "property",
            data={"count": result.rowcount},
        )
    return result.rowcount
