from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text

from app.domain.common import Actor, DomainError, NotFound
from app.domain.properties import (
    get_property,
    import_properties,
    list_properties,
    parse_csv,
    parse_price,
    set_available,
    set_published,
    verify_price,
)

TODAY = date(2026, 12, 27)
HEADER = (
    "external_ref,name,city,locality,property_type,bhk,carpet_area_sqft,price,"
    "price_verified_on,possession,amenities,purposes,available"
)
ROW = "A1,Meadows,Pune,Wakad,apartment,2,720,85 lakh,2026-12-20,Ready,gym|park,live_in,yes"


def csv_bytes(*rows: str, header: str = HEADER) -> bytes:
    return "\r\n".join([header, *rows]).encode()


def parse(*rows: str, header: str = HEADER):
    return parse_csv(csv_bytes(*rows, header=header), today=TODAY)


@pytest.mark.parametrize(
    ("raw", "rupees"),
    [
        ("8500000", 8_500_000),
        ("85,00,000", 8_500_000),
        ("8,500,000", 8_500_000),
        ("85 lakh", 8_500_000),
        ("85L", 8_500_000),
        ("72.5 Lac", 7_250_000),
        ("1.2 crore", 12_000_000),
        ("1.2 Cr", 12_000_000),
    ],
)
def test_prices(raw, rupees):
    assert parse_price(raw) == rupees


@pytest.mark.parametrize(
    "raw", ["", "85", "1.2", "8500000.5", "85,000,00", "about 85 lakh", "-8500000", "0.5 L"]
)
def test_unclear_prices_are_refused(raw):
    with pytest.raises(ValueError):
        parse_price(raw)


def test_good_file_with_bom_crlf_and_loose_header():
    header = HEADER.replace("external_ref", "External Ref").replace(
        "price_verified_on", " Price-Verified On "
    )
    parsed = parse_csv(b"\xef\xbb\xbf" + csv_bytes(ROW, "", header=header), today=TODAY)
    assert parsed.errors == []
    (row,) = parsed.rows
    assert (row.external_ref, row.price_inr, row.bhk) == ("A1", 8_500_000, 2)
    assert (row.amenities, row.purposes, row.available) == (("gym", "park"), ("live_in",), True)
    assert row.price_verified_on == date(2026, 12, 20)


def test_row_errors_carry_row_number_and_field():
    parsed = parse(
        ROW,
        "A2,,Pune,Wakad,castle,11,x,85,2027-01-01,,,rent,maybe",
        ROW,
        "A3,N,Pune,Wakad,plot,,,35L,2026-02-30,,,,",
        "A4,N,Pune,Wakad,plot,,,35L,,,,,,extra",
    )
    assert {(e.row, e.field) for e in parsed.errors} == {
        (3, "name"),
        (3, "property_type"),
        (3, "bhk"),
        (3, "carpet_area_sqft"),
        (3, "price"),
        (3, "price_verified_on"),
        (3, "purposes"),
        (3, "available"),
        (4, "external_ref"),
        (5, "price_verified_on"),
        (6, "row"),
    }
    assert [r.external_ref for r in parsed.rows] == ["A1"]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "empty"),
        (HEADER.encode(), "no property rows"),
        (csv_bytes(ROW, header=HEADER + ",colour"), "Unknown columns: colour"),
        (csv_bytes("A1,N", header="external_ref,name"), "Missing columns: city"),
        (csv_bytes(ROW, header=HEADER.replace("bhk", "city")), "twice"),
        (csv_bytes(ROW) + b"\n\xff\xfe", "not UTF-8"),
        (b"x" * (2 * 1024 * 1024 + 1), "2 MB"),
        (csv_bytes(*[ROW] * 5001), "more than 5000"),
        (csv_bytes('A1,"unterminated'), "not a valid CSV"),
    ],
)
def test_whole_file_is_refused(data, message):
    with pytest.raises(DomainError, match=message) as caught:
        parse_csv(data, today=TODAY)
    assert caught.value.code == "invalid_csv"


async def load(db, org, parsed, publish=False):
    async with db.tenant(org.id) as c:
        return await import_properties(
            c, org.id, Actor("user", user_id=org.admin_id), parsed, publish
        )


async def stored(db, org):
    async with db.tenant(org.id) as c:
        return {p.external_ref: p for p in (await list_properties(c, org.id)).items}


async def test_import_upserts_and_audits(db, make_org):
    org = await make_org()
    result = await load(db, org, parse(ROW), publish=True)
    assert (result.created, result.updated) == (1, 0)
    first = (await stored(db, org))["A1"]
    # Midnight in the organisation's timezone.
    assert first.price_verified_at == datetime(2026, 12, 19, 18, 30, tzinfo=UTC)
    assert first.published and first.available and first.purposes == ["live_in"]

    second = await load(db, org, parse(ROW.replace("Meadows", "Gardens"), ROW.replace("A1", "A2")))
    assert (second.created, second.updated) == (1, 1)
    items = await stored(db, org)
    assert items["A1"].id == first.id and items["A1"].name == "Gardens"
    assert items["A1"].published and not items["A2"].published
    async with db.tenant(org.id) as c:
        rows = (await c.execute(text("SELECT action, data FROM audit_logs ORDER BY id"))).all()
    assert [r.action for r in rows] == ["properties.imported"] * 2
    assert rows[1].data == {"created": 1, "updated": 1, "publish": False}


async def test_absent_columns_keep_values_and_new_price_is_unverified(db, make_org):
    org = await make_org()
    await load(db, org, parse(ROW.replace("yes", "no")))
    short = "external_ref,name,city,locality,property_type,price"
    await load(db, org, parse("A1,Meadows,Pune,Wakad,apartment,85L", header=short))
    same = (await stored(db, org))["A1"]
    assert same.price_verified_at and not same.available
    assert (same.bhk, same.amenities, same.purposes) == (2, ["gym", "park"], ["live_in"])
    await load(db, org, parse("A1,Meadows,Pune,Wakad,apartment,90L", header=short))
    changed = (await stored(db, org))["A1"]
    assert (changed.price_inr, changed.price_verified_at) == (9_000_000, None)


async def test_any_row_error_imports_nothing(db, make_org):
    org = await make_org()
    with pytest.raises(DomainError, match="Nothing was imported"):
        await load(db, org, parse(ROW, ROW.replace("A1", "A2").replace("85 lakh", "85")))
    assert await stored(db, org) == {}


async def test_flags_price_verification_and_paging(db, make_org):
    org = await make_org()
    await load(db, org, parse(ROW, ROW.replace("A1", "A2")))
    ids = {ref: p.id for ref, p in (await stored(db, org)).items()}
    admin = Actor("user", user_id=org.admin_id)
    now = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
    async with db.tenant(org.id) as c:
        assert (await set_published(c, org.id, admin, ids["A1"], True)).published
        assert not (await set_available(c, org.id, admin, ids["A1"], False)).available
        verified = await verify_price(c, org.id, admin, ids["A1"], now=now)
        assert verified.price_verified_at == now
        assert [
            p.external_ref for p in (await list_properties(c, org.id, published=True)).items
        ] == ["A1"]
        page = await list_properties(c, org.id, limit=1)
        rest = await list_properties(c, org.id, limit=1, cursor=page.next_cursor)
    assert [p.external_ref for p in page.items + rest.items] == ["A1", "A2"]
    assert rest.next_cursor is None


async def test_another_organisation_cannot_see_or_change_a_property(db, make_org):
    org, other = await make_org(), await make_org()
    await load(db, org, parse(ROW))
    property_id = (await stored(db, org))["A1"].id
    actor = Actor("system")
    attempts = [
        lambda c: get_property(c, other.id, property_id),
        lambda c: set_published(c, other.id, actor, property_id, True),
        lambda c: set_available(c, other.id, actor, property_id, False),
        lambda c: verify_price(c, other.id, actor, property_id),
    ]
    for attempt in attempts:
        with pytest.raises(NotFound):
            async with db.tenant(other.id) as c:
                await attempt(c)
    # The same reference in another organisation is a separate listing.
    assert (await load(db, other, parse(ROW.replace("Meadows", "Theirs")))).created == 1
    assert (await stored(db, org))["A1"].name == "Meadows"
