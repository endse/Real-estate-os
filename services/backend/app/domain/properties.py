"""Property listings: CSV import, publishing, availability and price verification."""

import base64
import csv
import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain import property_images
from app.domain.common import Actor, DomainError, NotFound, record_audit
from app.domain.property_images import PropertyImage

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 5000
MAX_PAGE = 100
MIN_PRICE = 100_000  # A smaller number is far more likely to mean lakh or crore than rupees.
MAX_PRICE = 10**12

REQUIRED_COLUMNS = ("external_ref", "name", "city", "locality", "property_type", "price")
OPTIONAL_COLUMNS = (
    "bhk",
    "carpet_area_sqft",
    "price_verified_on",
    "possession",
    "amenities",
    "purposes",
    "available",
)
_PROPERTY_TYPES = ("apartment", "builder_floor", "villa", "plot")
_PURPOSES = ("live_in", "investment")
_TEXT_LIMITS = {"external_ref": 40, "name": 120, "city": 60, "locality": 80, "possession": 60}
_GROUPED = re.compile(r"[0-9]{1,3}(,[0-9]{3})+|[0-9]{1,2}(,[0-9]{2})*,[0-9]{3}")
_WITH_UNIT = re.compile(r"([0-9]+(?:\.[0-9]+)?) ?(lakhs?|lacs?|l|crores?|cr)", re.IGNORECASE)


@dataclass(frozen=True)
class PropertyRow:
    """One checked CSV row. `columns` says which optional columns the file had at all."""

    external_ref: str
    name: str
    city: str
    locality: str
    property_type: str
    price_inr: int
    bhk: int | None = None
    carpet_area_sqft: int | None = None
    price_verified_on: date | None = None
    possession: str | None = None
    amenities: tuple[str, ...] = ()
    purposes: tuple[str, ...] | None = None
    available: bool | None = None
    columns: frozenset[str] = frozenset(OPTIONAL_COLUMNS)


@dataclass(frozen=True)
class RowError:
    row: int
    """As a spreadsheet numbers it: the header is row 1."""
    field: str
    message: str


@dataclass(frozen=True)
class ParsedCsv:
    rows: list[PropertyRow]
    errors: list[RowError]


@dataclass(frozen=True)
class ImportResult:
    created: int
    updated: int


@dataclass(frozen=True)
class Property:
    id: UUID
    external_ref: str
    name: str
    city: str
    locality: str
    property_type: str
    bhk: int | None
    carpet_area_sqft: int | None
    price_inr: int
    price_verified_at: datetime | None
    possession: str | None
    amenities: list[str]
    purposes: list[str]
    published: bool
    available: bool
    created_at: datetime
    updated_at: datetime
    is_demo: bool
    images: list[PropertyImage] = field(default_factory=list)
    """Loaded for screens only, by with_images(). The voice tools never ask for them."""


@dataclass(frozen=True)
class PropertyPage:
    items: list[Property]
    next_cursor: str | None


PROPERTY_COLUMNS = (
    "id, external_ref, name, city, locality, property_type, bhk, carpet_area_sqft, price_inr,"
    " price_verified_at, possession, amenities, purposes, published, available, created_at,"
    " updated_at, is_demo"
)


def parse_price(value: str) -> int:
    """Whole rupees from "8500000", "85,00,000", "85 lakh" or "1.2 Cr". Never guesses."""
    raw = value.strip()
    help_text = 'Use rupees such as 8500000, or "85 lakh", or "1.2 crore".'
    if match := _WITH_UNIT.fullmatch(raw):
        unit = 10_000_000 if match[2].lower().startswith("c") else 100_000
        amount = Decimal(match[1]) * unit
        if amount != amount.to_integral_value():
            raise ValueError("The price is not a whole number of rupees.")
        price = int(amount)
    elif re.fullmatch(r"[0-9]+", raw) or _GROUPED.fullmatch(raw):
        price = int(raw.replace(",", ""))
    else:
        raise ValueError(f"Price not understood. {help_text}")
    return _price_in_range(price)


def _price_in_range(price: int) -> int:
    help_text = 'Use rupees such as 8500000, or "85 lakh", or "1.2 crore".'
    if price < MIN_PRICE:
        raise ValueError(f"Price is below 1 lakh, so its unit is unclear. {help_text}")
    if price > MAX_PRICE:
        raise ValueError("Price is too large.")
    return price


def _text_value(value: str) -> str:
    return " ".join(value.split())


def _required_text(column: str):
    def parse(value: str) -> str:
        cleaned = _text_value(value)
        if not cleaned:
            raise ValueError("This value is required.")
        if len(cleaned) > _TEXT_LIMITS[column]:
            raise ValueError(f"Longer than {_TEXT_LIMITS[column]} characters.")
        return cleaned

    return parse


def _possession(value: str) -> str | None:
    return _required_text("possession")(value) if value else None


def _property_type(value: str) -> str:
    cleaned = re.sub(r"[ \-]+", "_", value.lower())
    if cleaned not in _PROPERTY_TYPES:
        raise ValueError(f"Must be one of: {', '.join(_PROPERTY_TYPES)}.")
    return cleaned


def _whole_number(low: int, high: int):
    def parse(value: str) -> int | None:
        if not value:
            return None
        if not re.fullmatch(r"[0-9]{1,9}", value) or not low <= int(value) <= high:
            raise ValueError(f"Must be a whole number from {low} to {high}.")
        return int(value)

    return parse


def _list(value: str) -> tuple[str, ...]:
    return _items(value.split("|"))


def _items(values: Sequence[str]) -> tuple[str, ...]:
    items = tuple(dict.fromkeys(_text_value(item) for item in values if item.strip()))
    if len(items) > 30 or any(len(item) > 60 for item in items):
        raise ValueError("At most 30 items of 60 characters each.")
    return items


def _purposes(value: str) -> tuple[str, ...] | None:
    return _purpose_items(_list(value))


def _purpose_items(values: Sequence[str]) -> tuple[str, ...] | None:
    items = tuple(dict.fromkeys(re.sub(r"[ \-]+", "_", item.lower()) for item in _items(values)))
    if any(item not in _PURPOSES for item in items):
        raise ValueError(f"Use {' or '.join(_PURPOSES)}, separated by |.")
    return items or None


def _available(value: str) -> bool | None:
    if not value:
        return None
    if value.lower() in ("yes", "true", "1", "y"):
        return True
    if value.lower() in ("no", "false", "0", "n"):
        return False
    raise ValueError("Use yes or no.")


def _verified_on(today: date):
    def parse(value: str) -> date | None:
        if not value:
            return None
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                raise ValueError
            day = date.fromisoformat(value)
        except ValueError:
            raise ValueError("Use a real date written as YYYY-MM-DD.") from None
        if day > today:
            raise ValueError("The verification date is in the future.")
        return day

    return parse


def _bad_file(message: str) -> DomainError:
    return DomainError("invalid_csv", message)


def _read_records(data: bytes) -> list[list[str]]:
    if len(data) > MAX_BYTES:
        raise _bad_file("The file is larger than 2 MB.")
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _bad_file("The file is not UTF-8. Save it as 'CSV UTF-8' and try again.") from None
    if "\x00" in content:
        raise _bad_file("The file is not a plain text CSV.")
    try:
        return list(csv.reader(io.StringIO(content, newline=""), strict=True))
    except csv.Error:
        raise _bad_file("The file is not a valid CSV. Check for unmatched quotes.") from None


def parse_csv(data: bytes, *, today: date | None = None) -> ParsedCsv:
    """Checks a file without touching the database.

    Problems with the whole file raise DomainError("invalid_csv"); problems with rows are
    returned. A result with any error must not be imported.
    """
    records = _read_records(data)
    if not records:
        raise _bad_file("The file is empty.")
    header = [re.sub(r"[\s\-]+", "_", cell.strip().lower()) for cell in records[0]]
    if unknown := [c for c in header if c not in REQUIRED_COLUMNS + OPTIONAL_COLUMNS]:
        names = ", ".join(c[:40] or "(no heading)" for c in unknown[:10])
        raise _bad_file(f"Unknown columns: {names}.")
    if len(set(header)) != len(header):
        raise _bad_file("A column appears twice.")
    if missing := [c for c in REQUIRED_COLUMNS if c not in header]:
        raise _bad_file(f"Missing columns: {', '.join(missing)}.")
    body = [(n, r) for n, r in enumerate(records[1:], start=2) if any(c.strip() for c in r)]
    if not body:
        raise _bad_file("The file has no property rows.")
    if len(body) > MAX_ROWS:
        raise _bad_file(f"The file has more than {MAX_ROWS} rows.")

    today = today or datetime.now(ZoneInfo("Asia/Kolkata")).date()
    parsers = {
        "external_ref": _required_text("external_ref"),
        "name": _required_text("name"),
        "city": _required_text("city"),
        "locality": _required_text("locality"),
        "property_type": _property_type,
        "price": parse_price,
        "bhk": _whole_number(1, 10),
        "carpet_area_sqft": _whole_number(1, 10_000_000),
        "price_verified_on": _verified_on(today),
        "possession": _possession,
        "amenities": _list,
        "purposes": _purposes,
        "available": _available,
    }
    present = frozenset(header) & frozenset(OPTIONAL_COLUMNS)
    rows: list[PropertyRow] = []
    errors: list[RowError] = []
    seen: dict[str, int] = {}
    for number, record in body:
        if any(cell.strip() for cell in record[len(header) :]):
            errors.append(RowError(number, "row", "More values than there are columns."))
            continue
        cells = dict(zip(header, record + [""] * len(header), strict=False))
        values: dict[str, object] = {}
        failed = False
        for column, raw in cells.items():
            try:
                values[column] = parsers[column](raw.strip())
            except ValueError as exc:
                errors.append(RowError(number, column, str(exc)))
                failed = True
        ref = values.get("external_ref")
        if ref is not None:
            if ref in seen:
                errors.append(
                    RowError(number, "external_ref", f"Same reference as row {seen[ref]}.")
                )
                failed = True
            seen.setdefault(ref, number)
        if not failed:
            price = values.pop("price")
            rows.append(PropertyRow(**values, price_inr=price, columns=present))
    return ParsedCsv(rows, errors)


# An absent column leaves the stored value alone. A new price without a new date is unverified.
_UPSERT = text(
    """
    INSERT INTO properties AS p (org_id, external_ref, name, city, locality, property_type, bhk,
        carpet_area_sqft, price_inr, price_verified_at, possession, amenities, purposes,
        published, available)
    VALUES (:org, :external_ref, :name, :city, :locality, :property_type, :bhk,
        :carpet_area_sqft, :price_inr,
        (SELECT CAST(CAST(:verified_on AS date) AS timestamp) AT TIME ZONE timezone
         FROM organizations WHERE id = :org),
        :possession, CAST(:amenities AS text[]),
        COALESCE(CAST(:purposes AS text[]), '{live_in,investment}'),
        :publish, COALESCE(CAST(:available AS boolean), true))
    ON CONFLICT (org_id, external_ref) DO UPDATE SET
        name = excluded.name, city = excluded.city, locality = excluded.locality,
        property_type = excluded.property_type, price_inr = excluded.price_inr,
        bhk = CASE WHEN :has_bhk THEN excluded.bhk ELSE p.bhk END,
        carpet_area_sqft = CASE WHEN :has_area THEN excluded.carpet_area_sqft
                                ELSE p.carpet_area_sqft END,
        possession = CASE WHEN :has_possession THEN excluded.possession ELSE p.possession END,
        amenities = CASE WHEN :has_amenities THEN excluded.amenities ELSE p.amenities END,
        purposes = COALESCE(CAST(:purposes AS text[]), p.purposes),
        available = COALESCE(CAST(:available AS boolean), p.available),
        published = p.published OR excluded.published,
        price_verified_at = CASE
            WHEN p.price_inr = excluded.price_inr
                THEN GREATEST(p.price_verified_at, excluded.price_verified_at)
            ELSE excluded.price_verified_at END,
        updated_at = now()
    RETURNING (xmax = 0) AS created
    """
)


async def import_properties(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    rows: ParsedCsv | Sequence[PropertyRow],
    publish: bool,
) -> ImportResult:
    """Adds or updates by external_ref. publish=False never unpublishes an existing listing.

    Passing the whole ParsedCsv refuses the import if any row had an error.
    """
    if isinstance(rows, ParsedCsv):
        if rows.errors:
            raise _bad_file("Fix the errors in the file first. Nothing was imported.")
        rows = rows.rows
    created = updated = 0
    for row in rows:
        was_created = await connection.scalar(
            _UPSERT,
            {
                "org": org_id,
                "external_ref": row.external_ref,
                "name": row.name,
                "city": row.city,
                "locality": row.locality,
                "property_type": row.property_type,
                "bhk": row.bhk,
                "carpet_area_sqft": row.carpet_area_sqft,
                "price_inr": row.price_inr,
                "verified_on": row.price_verified_on,
                "possession": row.possession,
                "amenities": list(row.amenities),
                "purposes": None if row.purposes is None else list(row.purposes),
                "available": row.available,
                "publish": publish,
                "has_bhk": "bhk" in row.columns,
                "has_area": "carpet_area_sqft" in row.columns,
                "has_possession": "possession" in row.columns,
                "has_amenities": "amenities" in row.columns,
            },
        )
        created += bool(was_created)
        updated += not was_created
    await record_audit(
        connection,
        org_id,
        actor,
        "properties.imported",
        "property",
        data={"created": created, "updated": updated, "publish": publish},
    )
    return ImportResult(created, updated)


_DETAIL_TEXT = ("external_ref", "name", "city", "locality")
_REQUIRED_DETAILS = (*_DETAIL_TEXT, "property_type", "price_inr")
_DETAILS = (*_REQUIRED_DETAILS, "bhk", "carpet_area_sqft", "possession", "amenities", "purposes")


def _detail(name: str, value: object) -> object:
    """One field given as a value, not as CSV text, checked by the CSV import's rules."""
    if name in ("amenities", "purposes"):
        value = [] if value is None else value
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError("Give a list of words.")
        if any("\x00" in item for item in value):
            raise ValueError("Not plain text.")
        if name == "amenities":
            return _items(value)
        return _purpose_items(value) or _PURPOSES
    if name in ("bhk", "carpet_area_sqft"):
        high = 10 if name == "bhk" else 10_000_000
        if value is not None and type(value) is not int:
            raise ValueError(f"Must be a whole number from 1 to {high}.")
        return None if value is None else _whole_number(1, high)(str(value))
    if name == "price_inr":
        if type(value) is not int:
            raise ValueError("Give the price in whole rupees.")
        return _price_in_range(value)
    if name == "possession" and value is None:
        return None
    if value is None:
        raise ValueError("This value is required.")
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("Not plain text.")
    if name == "property_type":
        return _property_type(value.strip())
    if name == "possession":
        return _possession(value.strip())
    return _required_text(name)(value)


def check_details(values: Mapping[str, object], *, require: bool) -> dict:
    """The fields of one listing, cleaned. With `require` it is a new listing, so all the
    required ones must be there and the others get their defaults."""
    if unknown := [name for name in values if name not in _DETAILS]:
        raise DomainError("invalid", f"Unknown field: {str(unknown[0])[:40]}.")
    if require:
        defaults = {"bhk": None, "carpet_area_sqft": None, "possession": None}
        values = {**defaults, "amenities": None, "purposes": None, **values}
        if missing := [name for name in _REQUIRED_DETAILS if name not in values]:
            raise DomainError("invalid", f"Missing: {', '.join(missing)}.")
    cleaned = {}
    for name, value in values.items():
        try:
            cleaned[name] = _detail(name, value)
        except ValueError as exc:
            raise DomainError("invalid", f"{name}: {exc}") from None
    return cleaned


async def create_property(
    connection: AsyncConnection, org_id: UUID, actor: Actor, values: Mapping[str, object]
) -> Property:
    """Starts unpublished, available and with an unverified price."""
    details = check_details(values, require=True)
    property_id = await connection.scalar(
        text(
            "INSERT INTO properties (org_id, external_ref, name, city, locality, property_type,"
            " bhk, carpet_area_sqft, price_inr, possession, amenities, purposes) VALUES (:org,"
            " :external_ref, :name, :city, :locality, :property_type, :bhk, :carpet_area_sqft,"
            " :price_inr, :possession, CAST(:amenities AS text[]), CAST(:purposes AS text[]))"
            " ON CONFLICT (org_id, external_ref) DO NOTHING RETURNING id"
        ),
        {
            **details,
            "org": org_id,
            "amenities": list(details["amenities"]),
            "purposes": list(details["purposes"]),
        },
    )
    if property_id is None:
        raise DomainError("conflict", "A property with this reference already exists.")
    await record_audit(connection, org_id, actor, "property.created", "property", property_id)
    return await get_property(connection, org_id, property_id)


async def update_details(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    property_id: UUID,
    changes: Mapping[str, object],
) -> Property:
    """Changes only the fields given. A different price is no longer a verified one."""
    if "external_ref" in changes:
        raise DomainError("invalid", "The reference cannot be changed.")
    cleaned = check_details(changes, require=False)
    current = (
        await connection.execute(
            text(
                f"SELECT {PROPERTY_COLUMNS} FROM properties WHERE org_id = :org AND id = :id"
                " FOR NO KEY UPDATE"
            ),
            {"org": org_id, "id": property_id},
        )
    ).one_or_none()
    if current is None:
        raise NotFound("Property")
    if cleaned:
        merged = {**current._mapping, **cleaned}
        await connection.execute(
            text(
                "UPDATE properties SET name = :name, city = :city, locality = :locality,"
                " property_type = :property_type, bhk = :bhk,"
                " carpet_area_sqft = :carpet_area_sqft, price_inr = :price_inr,"
                " price_verified_at = CASE WHEN price_inr = :price_inr THEN price_verified_at END,"
                " possession = :possession, amenities = CAST(:amenities AS text[]),"
                " purposes = CAST(:purposes AS text[]), updated_at = now()"
                " WHERE org_id = :org AND id = :id"
            ),
            {
                **{name: merged[name] for name in _DETAILS if name != "external_ref"},
                "amenities": list(merged["amenities"]),
                "purposes": list(merged["purposes"]),
                "org": org_id,
                "id": property_id,
            },
        )
        await record_audit(
            connection,
            org_id,
            actor,
            "property.updated",
            "property",
            property_id,
            {"fields": sorted(cleaned)},
        )
    return await get_property(connection, org_id, property_id)


async def with_images(
    connection: AsyncConnection, org_id: UUID, items: Sequence[Property]
) -> list[Property]:
    found = await property_images.for_properties(connection, org_id, [item.id for item in items])
    return [replace(item, images=found[item.id]) for item in items]


async def get_property(connection: AsyncConnection, org_id: UUID, property_id: UUID) -> Property:
    row = (
        await connection.execute(
            text(f"SELECT {PROPERTY_COLUMNS} FROM properties WHERE org_id = :org AND id = :id"),
            {"org": org_id, "id": property_id},
        )
    ).one_or_none()
    if row is None:
        raise NotFound("Property")
    return (await with_images(connection, org_id, [Property(**row._mapping)]))[0]


async def get_listing(
    connection: AsyncConnection, org_id: UUID, external_ref: str, *, available_only: bool = True
) -> Property:
    """A published listing by its reference, which is what callers hear. Others are not found."""
    row = (
        await connection.execute(
            text(
                f"SELECT {PROPERTY_COLUMNS} FROM properties WHERE org_id = :org"
                " AND external_ref = :ref AND published"
                " AND (available OR NOT CAST(:available_only AS boolean))"
            ),
            {
                "org": org_id,
                "ref": external_ref.replace("\x00", ""),
                "available_only": available_only,
            },
        )
    ).one_or_none()
    if row is None:
        raise NotFound("Property")
    return Property(**row._mapping)


async def price_is_fresh(
    connection: AsyncConnection, org_id: UUID, listing: Property, now: datetime
) -> bool:
    """True if a person confirmed the price recently enough to quote it as confirmed."""
    days = await connection.scalar(
        text("SELECT price_fresh_days FROM organizations WHERE id = :org"), {"org": org_id}
    )
    verified = listing.price_verified_at
    return verified is not None and now - verified <= timedelta(days=days)


async def list_properties(
    connection: AsyncConnection,
    org_id: UUID,
    *,
    published: bool | None = None,
    available: bool | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> PropertyPage:
    """Ordered by external_ref."""
    limit = max(1, min(limit, MAX_PAGE))
    after = None
    if cursor:
        try:
            after = base64.urlsafe_b64decode(cursor.encode()).decode()
        except ValueError:
            raise DomainError("invalid_cursor", "That page link is not valid.") from None
    rows = await connection.execute(
        text(
            f"SELECT {PROPERTY_COLUMNS} FROM properties WHERE org_id = :org"
            " AND (CAST(:published AS boolean) IS NULL OR published = CAST(:published AS boolean))"
            " AND (CAST(:available AS boolean) IS NULL OR available = CAST(:available AS boolean))"
            " AND (CAST(:after AS text) IS NULL OR external_ref > CAST(:after AS text))"
            " ORDER BY external_ref LIMIT :limit"
        ),
        {
            "org": org_id,
            "published": published,
            "available": available,
            "after": after,
            "limit": limit + 1,
        },
    )
    items = [Property(**row._mapping) for row in rows]
    next_cursor = None
    if len(items) > limit:
        items = items[:limit]
        next_cursor = base64.urlsafe_b64encode(items[-1].external_ref.encode()).decode()
    return PropertyPage(await with_images(connection, org_id, items), next_cursor)


async def _update(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    property_id: UUID,
    statement: str,
    value: object,
    action: str,
    data: dict,
) -> Property:
    result = await connection.execute(
        text(statement), {"org": org_id, "id": property_id, "value": value}
    )
    if result.rowcount == 0:
        raise NotFound("Property")
    await record_audit(connection, org_id, actor, action, "property", property_id, data)
    return await get_property(connection, org_id, property_id)


async def set_published(
    connection: AsyncConnection, org_id: UUID, actor: Actor, property_id: UUID, published: bool
) -> Property:
    return await _update(
        connection,
        org_id,
        actor,
        property_id,
        "UPDATE properties SET published = :value, updated_at = now()"
        " WHERE org_id = :org AND id = :id",
        published,
        "property.published_set",
        {"published": published},
    )


async def set_available(
    connection: AsyncConnection, org_id: UUID, actor: Actor, property_id: UUID, available: bool
) -> Property:
    return await _update(
        connection,
        org_id,
        actor,
        property_id,
        "UPDATE properties SET available = :value, updated_at = now()"
        " WHERE org_id = :org AND id = :id",
        available,
        "property.available_set",
        {"available": available},
    )


async def verify_price(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    property_id: UUID,
    *,
    now: datetime | None = None,
) -> Property:
    """Records that a person has just confirmed the stored price."""
    return await _update(
        connection,
        org_id,
        actor,
        property_id,
        "UPDATE properties SET price_verified_at = :value, updated_at = now()"
        " WHERE org_id = :org AND id = :id",
        now or datetime.now(UTC),
        "property.price_verified",
        {},
    )
