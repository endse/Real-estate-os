"""Property pictures: what is stored, who may see and change them."""

import asyncio
import io
import struct
import uuid
import zlib

import pytest
from PIL import Image
from sqlalchemy import text

from app.domain import images, property_images
from app.domain.common import Actor, DomainError
from app.settings import Settings
from tests.test_api_crm import (  # noqa: F401 (fixtures)
    app,
    make_client,
    make_property,
    make_side,
    side,
    upload,
)


@pytest.fixture(autouse=True)
def data_dir(app, tmp_path):  # noqa: F811
    app.state.settings = Settings(_env_file=None, database_url=None, data_dir=str(tmp_path))
    return tmp_path


def picture(fmt="JPEG", size=(2000, 1000), colour="red", mode="RGB", **options) -> bytes:
    buffer = io.BytesIO()
    Image.new(mode, size, colour).save(buffer, fmt, **options)
    return buffer.getvalue()


def huge_png(width: int, height: int) -> bytes:
    """Only a header is needed to claim a size."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"\0"))


async def add(client, property_id, data=None, kind="photo", **fields):
    return await client.post(
        f"/api/properties/{property_id}/images",
        files={"file": ("house.jpg", data or picture(size=(64, 48)), "image/jpeg")},
        data={"kind": kind, **fields},
    )


def stored(folder) -> list:
    return sorted(path for path in folder.rglob("*") if path.is_file())


async def test_stored_upright_without_metadata(side, data_dir):  # noqa: F811
    listing = await make_property(side)
    exif = Image.Exif()
    exif[0x0112] = 6  # Turn a quarter clockwise to view.
    exif[0x010F] = "SecretCamera"
    exif[0x8825] = {1: "N", 2: (28.0, 27.0, 0.0)}
    data = picture(exif=exif.tobytes(), comment=b"private note")
    assert b"SecretCamera" in data

    response = await add(side.admin, listing["id"], data, caption="  Front   view ")
    assert response.status_code == 201, response.text
    image = response.json()
    assert image == {
        "id": image["id"],
        "kind": "photo",
        "caption": "Front view",
        "is_drawing": False,
        "width": 800,
        "height": 1600,
    }
    assert len(stored(data_dir)) == 2
    for path in stored(data_dir):
        content = path.read_bytes()
        assert b"SecretCamera" not in content and b"private note" not in content
        with Image.open(path) as made:
            assert made.format == "WEBP" and not dict(made.getexif())
            assert not {"exif", "icc_profile", "xmp"} & made.info.keys()

    for size, expected in (("full", (800, 1600)), ("thumb", (240, 480))):
        got = await side.sales.get(f"/api/property-images/{image['id']}?size={size}")
        assert got.status_code == 200
        assert got.headers["content-type"] == "image/webp"
        assert got.headers["cache-control"] == "private, max-age=86400"
        assert got.headers["x-content-type-options"] == "nosniff"
        assert got.headers["content-disposition"] == "inline"
        with Image.open(io.BytesIO(got.content)) as made:
            assert made.size == expected

    one = (await side.sales.get(f"/api/properties/{listing['id']}")).json()
    assert one["images"] == [image] and one["is_demo"] is False
    every = (await side.sales.get("/api/properties")).json()["items"]
    assert [item["images"] for item in every] == [[image], []]


def test_transparency_goes_on_white_and_small_is_not_enlarged():
    made = images.render(picture("PNG", (30, 20), (0, 0, 0, 0), "RGBA"))
    assert (made.width, made.height) == (30, 20)
    assert Image.open(io.BytesIO(made.full)).convert("RGB").getpixel((5, 5)) == (255, 255, 255)
    grey = images.render(picture("PNG", (8, 8), 25700, "I;16"))
    assert abs(Image.open(io.BytesIO(grey.full)).convert("L").getpixel((1, 1)) - 100) < 4


def test_only_the_first_frame():
    buffer = io.BytesIO()
    first, second = Image.new("RGB", (40, 40), "red"), Image.new("RGB", (40, 40), "blue")
    first.save(buffer, "WEBP", save_all=True, append_images=[second], duration=100)
    made = Image.open(io.BytesIO(images.render(buffer.getvalue()).full))
    assert getattr(made, "n_frames", 1) == 1
    assert made.convert("RGB").getpixel((5, 5))[0] > 200


@pytest.mark.parametrize(
    ("data", "status", "code"),
    [
        (b"<html>not a picture</html>", 422, "invalid_image"),
        (b'<svg xmlns="http://www.w3.org/2000/svg"/>', 422, "invalid_image"),
        (picture("GIF", (10, 10)), 422, "invalid_image"),
        (picture("JPEG")[:400], 422, "invalid_image"),
        (picture("PNG")[:200], 422, "invalid_image"),
        (picture("WEBP")[:100], 422, "invalid_image"),
        (huge_png(8000, 5001), 422, "invalid_image"),
        (huge_png(60_000, 60_000), 422, "invalid_image"),
        (b"x" * (images.MAX_BYTES + 1), 413, "too_large"),
        (b"x" * (images.MAX_BYTES + 100_000), 413, "too_large"),
    ],
)
async def test_refused_files(side, data_dir, data, status, code):  # noqa: F811
    listing = await make_property(side)
    response = await add(side.admin, listing["id"], data)
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert not stored(data_dir)


async def test_endless_body_is_cut_off(side):  # noqa: F811
    listing = await make_property(side)
    sent = 0

    async def body():
        nonlocal sent
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n\r\n'
        for _ in range(1000):
            sent += 1
            yield b"x" * 1024 * 1024

    response = await side.admin.post(
        f"/api/properties/{listing['id']}/images",
        content=body(),
        headers={"content-type": "multipart/form-data; boundary=b"},
    )
    assert response.status_code == 413
    assert sent < 20


async def test_bad_fields(side):  # noqa: F811
    listing = await make_property(side)
    for extra in ({"kind": "video"}, {"caption": "x" * 121}, {"other": "1"}):
        fields = {"kind": "photo", **extra}
        response = await add(side.admin, listing["id"], **fields)
        assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid")


async def test_who_may_do_what(side, make_side, make_client):  # noqa: F811
    listing = await make_property(side)
    image = (await add(side.admin, listing["id"])).json()
    other = await make_side()
    stranger = make_client()
    one = f"/api/property-images/{image['id']}"
    many = f"/api/properties/{listing['id']}/images"
    order = {"order": [image["id"]]}

    for client, status in ((other.admin, 404), (stranger, 401)):
        assert (await client.get(one)).status_code == status
        assert (await add(client, listing["id"])).status_code == status
        assert (await client.patch(many, json=order)).status_code == status
        assert (await client.delete(one)).status_code == status

    assert (await side.sales.get(one)).status_code == 200
    assert (await add(side.sales, listing["id"])).status_code == 403
    assert (await side.sales.patch(many, json=order)).status_code == 403
    assert (await side.sales.delete(one)).status_code == 403
    assert (await side.admin.get(f"/api/property-images/{uuid.uuid4()}")).status_code == 404


async def test_order_and_delete(side, data_dir):  # noqa: F811
    listing = await make_property(side)
    first = (await add(side.admin, listing["id"])).json()
    second = (await add(side.admin, listing["id"], kind="floor_plan")).json()
    path = f"/api/properties/{listing['id']}/images"
    a, b = first["id"], second["id"]
    for wrong in ([a], [a, b, str(uuid.uuid4())], [a, a], [a, b, b], []):
        response = await side.admin.patch(path, json={"order": wrong})
        assert response.status_code == 422, wrong

    response = await side.admin.patch(path, json={"order": [b, a]})
    assert response.status_code == 200
    assert response.json() == [second, first]
    one = (await side.admin.get(f"/api/properties/{listing['id']}")).json()
    assert [image["id"] for image in one["images"]] == [b, a]

    assert (await side.admin.delete(f"/api/property-images/{a}")).status_code == 204
    assert [path.name for path in stored(data_dir)] == [f"{b}-full.webp", f"{b}-thumb.webp"]
    assert (await side.admin.delete(f"/api/property-images/{a}")).status_code == 404


async def test_the_limit_holds_for_simultaneous_uploads(side, data_dir, owner):  # noqa: F811
    listing = await make_property(side)
    for _ in range(9):
        assert (await add(side.admin, listing["id"])).status_code == 201
    both = await asyncio.gather(*(add(side.admin, listing["id"]) for _ in range(2)))
    assert sorted(response.status_code for response in both) == [201, 409]
    refused = next(response for response in both if response.status_code == 409)
    assert refused.json()["error"]["code"] == "too_many_images"
    async with owner.connect() as connection:
        positions = await connection.scalars(
            text("SELECT position FROM property_images WHERE property_id = :id"),
            {"id": uuid.UUID(listing["id"])},
        )
        assert sorted(positions) == list(range(10))
    assert len(stored(data_dir)) == 20


async def test_no_files_left_when_the_commit_fails(side, db, data_dir):  # noqa: F811
    listing = await make_property(side)
    rendered = images.render(picture(size=(20, 20)))
    with pytest.raises(RuntimeError):
        async with property_images.removed_on_failure() as written:
            async with db.tenant(side.org.id) as connection:
                await property_images.add_image(
                    connection,
                    side.org.id,
                    Actor("system"),
                    uuid.UUID(listing["id"]),
                    rendered,
                    kind="photo",
                    data_dir=str(data_dir),
                    written=written,
                )
                assert len(stored(data_dir)) == 2
                raise RuntimeError("the commit fails")
    assert not stored(data_dir)
    one = (await side.admin.get(f"/api/properties/{listing['id']}")).json()
    assert one["images"] == []


async def test_a_failed_insert_removes_the_files(side, data_dir, monkeypatch):  # noqa: F811
    listing = await make_property(side)

    async def broken(*args, **kwargs):
        assert len(stored(data_dir)) == 2
        raise DomainError("conflict", "no")

    monkeypatch.setattr(property_images, "record_audit", broken)
    assert (await add(side.admin, listing["id"])).status_code == 409
    assert not stored(data_dir)


async def test_matches_and_import_keep_images(side):  # noqa: F811
    listing = await make_property(side)
    image = (await add(side.admin, listing["id"])).json()
    again = (
        "external_ref,name,city,locality,property_type,price\nA1,New,Pune,Wakad,apartment,9000000\n"
    )
    assert (await upload(side.admin, again)).status_code == 200
    one = (await side.admin.get(f"/api/properties/{listing['id']}")).json()
    assert one["name"] == "New" and one["images"] == [image]

    lead = await side.admin.post("/api/leads", json={"phone": "+919812345678"})
    lead_id = lead.json()["lead"]["id"]
    found = (await side.admin.get(f"/api/leads/{lead_id}/matches")).json()
    by_ref = {m["property"]["external_ref"]: m["property"] for m in found["results"]}
    assert by_ref["A1"]["images"] == [image] and by_ref["A2"]["images"] == []
    assert by_ref["A1"]["is_demo"] is False
