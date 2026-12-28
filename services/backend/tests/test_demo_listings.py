"""The drawn demo listings, from a folder of the test's own."""

import io
import json
import uuid

import pytest
from PIL import Image
from sqlalchemy import text

from app import cli
from app.domain import demo_listings
from app.domain.common import Actor, DomainError
from app.settings import get_settings
from tests.conftest import OWNER_URL

SYSTEM = Actor("system")


def listing(ref, name, **extra) -> dict:
    return {
        "external_ref": ref,
        "name": name,
        "city": "Gurugram",
        "locality": "Sector 82",
        "property_type": "apartment",
        "price_inr": 8500000,
        "bhk": 2,
        "amenities": ["park"],
        "purposes": ["live_in"],
        **extra,
    }


@pytest.fixture
def folder(tmp_path):
    source = tmp_path / "demo"
    (source / "images").mkdir(parents=True)
    listings = [
        listing("GGN-001", "Imaginary Meadows"),  # an original sample
        listing("GGN-002", "Fabled Heights"),  # taken by a real listing in the tests
        listing("NEW-001", "Drawn House", available=False),
    ]
    (source / "properties.json").write_text(json.dumps(listings), encoding="utf-8")
    buffer = io.BytesIO()
    Image.new("RGB", (200, 100), "green").save(buffer, "WEBP")
    for item in listings:
        for view in ("front", "plan"):
            (source / "images" / f"{item['external_ref']}-{view}.webp").write_bytes(
                buffer.getvalue()
            )
    return source


async def rows(owner, org, query):
    async with owner.connect() as connection:
        return (await connection.execute(text(query), {"org": org.id})).all()


LISTINGS = (
    "SELECT external_ref, name, published, available, is_demo, price_verified_at, price_inr"
    " FROM properties WHERE org_id = :org ORDER BY external_ref"
)
PICTURES = (
    "SELECT p.external_ref, i.kind, i.is_drawing, i.id FROM property_images i"
    " JOIN properties p ON p.id = i.property_id WHERE i.org_id = :org"
    " ORDER BY p.external_ref, i.position"
)


async def test_add_refresh_and_unpublish(db, owner, make_org, folder, tmp_path):
    org = await make_org()
    async with owner.begin() as connection:
        for ref, name in (("GGN-001", "Imaginary Meadows"), ("GGN-002", "A Real Home")):
            await connection.execute(
                text(
                    "INSERT INTO properties (org_id, external_ref, name, city, locality,"
                    " property_type, price_inr) VALUES (:org, :ref, :name, 'Pune', 'Baner',"
                    " 'villa', 123456789)"
                ),
                {"org": org.id, "ref": ref, "name": name},
            )
    before = (await rows(owner, org, LISTINGS))[1]
    data = tmp_path / "data"

    async def run():
        return await demo_listings.add_demo_properties(
            db, org.id, SYSTEM, folder, data_dir=str(data)
        )

    first = await run()
    assert (first.created, first.refreshed, first.left_alone) == (1, 1, ["GGN-002"])
    found = await rows(owner, org, LISTINGS)
    assert [(r.external_ref, r.published, r.available, r.is_demo) for r in found] == [
        ("GGN-001", True, True, True),
        ("GGN-002", False, True, False),
        ("NEW-001", True, False, True),
    ]
    assert found[1] == before
    assert found[0].price_verified_at is not None and found[0].price_inr == 8500000
    pictures = await rows(owner, org, PICTURES)
    assert [(p.external_ref, p.kind, p.is_drawing) for p in pictures] == [
        ("GGN-001", "photo", True),
        ("GGN-001", "floor_plan", True),
        ("NEW-001", "photo", True),
        ("NEW-001", "floor_plan", True),
    ]

    second = await run()
    assert (second.created, second.refreshed, second.left_alone) == (0, 2, ["GGN-002"])
    assert len(await rows(owner, org, LISTINGS)) == 3
    again = await rows(owner, org, PICTURES)
    assert [(p.external_ref, p.kind) for p in again] == [(p.external_ref, p.kind) for p in pictures]
    files = [path for path in data.rglob("*") if path.is_file()]
    assert sorted(p.name for p in files) == sorted(
        f"{p.id}-{size}.webp" for p in again for size in ("full", "thumb")
    )

    assert await demo_listings.unpublish_demo_properties(db, org.id, SYSTEM) == 2
    assert not any(r.published for r in await rows(owner, org, LISTINGS))


async def test_csv_import_keeps_demo_mark_and_images(db, owner, make_org, folder, tmp_path):
    org = await make_org()
    await demo_listings.add_demo_properties(db, org.id, SYSTEM, folder, data_dir=str(tmp_path))
    csv = (
        "external_ref,name,city,locality,property_type,price\n"
        "NEW-001,Renamed,Pune,Wakad,villa,9000000\n"
    )
    from app.domain import properties

    async with db.tenant(org.id) as connection:
        await properties.import_properties(
            connection, org.id, SYSTEM, properties.parse_csv(csv.encode()), False
        )
    found = {r.external_ref: r for r in await rows(owner, org, LISTINGS)}
    assert found["NEW-001"].name == "Renamed" and found["NEW-001"].is_demo
    assert sum(p.external_ref == "NEW-001" for p in await rows(owner, org, PICTURES)) == 2


@pytest.mark.parametrize("damage", ["missing", "broken"])
async def test_a_bad_image_stops_before_anything(db, owner, make_org, folder, tmp_path, damage):
    org = await make_org()
    image = folder / "images" / "NEW-001-plan.webp"
    image.unlink()
    if damage == "broken":
        image.write_bytes(b"nonsense")
    with pytest.raises(DomainError, match="NEW-001-plan.webp"):
        await demo_listings.add_demo_properties(
            db, org.id, SYSTEM, folder, data_dir=str(tmp_path / "data")
        )
    assert await rows(owner, org, LISTINGS) == []
    assert not (tmp_path / "data").exists()


async def test_command(owner, make_org, folder, tmp_path, monkeypatch, capsys):
    org = await make_org()
    monkeypatch.setattr(cli, "DEMO_FOLDER", folder)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    try:
        command = ["add-demo-properties", "--org", org.slug]
        assert await cli.run(command, owner_url=OWNER_URL) == 0
        assert "3 created" in capsys.readouterr().out
        assert await cli.run([*command, "--unpublish"], owner_url=OWNER_URL) == 0
        assert "Unpublished 3" in capsys.readouterr().out
        unknown = ["add-demo-properties", "--org", f"no-{uuid.uuid4().hex[:8]}"]
        assert await cli.run(unknown, owner_url=OWNER_URL) == 1
    finally:
        get_settings.cache_clear()


def test_the_shipped_demo_folder_is_complete_and_valid():
    if not (cli.DEMO_FOLDER / "properties.json").is_file():
        pytest.skip("The demo data is not there yet.")
    assert demo_listings._load(cli.DEMO_FOLDER)
