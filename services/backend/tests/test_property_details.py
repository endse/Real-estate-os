"""Adding a property and changing its details."""

import pytest
from sqlalchemy import text

from tests.test_api_crm import (  # noqa: F401 (fixtures)
    app,
    make_client,
    make_side,
    side,
)

NEW = {
    "external_ref": "B-1",
    "name": "  Blue   Court ",
    "city": "Pune",
    "locality": "Wakad",
    "property_type": "builder floor",
    "price_inr": 8500000,
}


async def create(client, **changes):
    return await client.post("/api/properties", json={**NEW, **changes})


async def test_create(side, owner):  # noqa: F811
    response = await create(side.admin, amenities=["gym", " gym", "park"], bhk=2)
    assert response.status_code == 201, response.text
    item = response.json()
    assert item["name"] == "Blue Court" and item["property_type"] == "builder_floor"
    assert item["amenities"] == ["gym", "park"]
    assert item["purposes"] == ["live_in", "investment"]
    assert (item["published"], item["available"], item["is_demo"]) == (False, True, False)
    assert item["price_verified_at"] is None and item["images"] == [] and item["bhk"] == 2

    again = await create(side.admin)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "conflict")
    assert (await create(side.sales, external_ref="B-2")).status_code == 403
    async with owner.connect() as connection:
        actions = await connection.scalars(
            text("SELECT action FROM audit_logs WHERE target_id = :id"), {"id": item["id"]}
        )
        assert list(actions) == ["property.created"]


@pytest.mark.parametrize(
    "change",
    [
        {"external_ref": "x" * 41},
        {"name": " "},
        {"city": "x" * 61},
        {"property_type": "castle"},
        {"price_inr": 85},
        {"price_inr": 10**13},
        {"price_inr": "8500000"},
        {"bhk": 11},
        {"carpet_area_sqft": 0},
        {"possession": "x" * 61},
        {"amenities": ["x" * 61]},
        {"purposes": ["holiday"]},
        {"name": "a\u0000b"},
        {"is_demo": True},
        {"published": True},
    ],
)
async def test_limits(side, change):  # noqa: F811
    response = await create(side.admin, **change)
    assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid")


async def test_update(side, make_side):  # noqa: F811
    item = (await create(side.admin, bhk=2, possession="Ready", amenities=["gym"])).json()
    path = f"/api/properties/{item['id']}/details"
    assert (await side.admin.post(f"/api/properties/{item['id']}/verify-price")).status_code == 200

    same = (await side.admin.patch(path, json={"price_inr": 8500000, "name": "Green"})).json()
    assert same["price_verified_at"] is not None
    assert (same["name"], same["bhk"], same["amenities"]) == ("Green", 2, ["gym"])

    changed = (await side.admin.patch(path, json={"price_inr": 9000000})).json()
    assert changed["price_verified_at"] is None

    cleared = await side.admin.patch(
        path, json={"bhk": None, "possession": None, "amenities": None, "purposes": None}
    )
    cleared = cleared.json()
    assert (cleared["bhk"], cleared["possession"], cleared["amenities"]) == (None, None, [])
    assert cleared["purposes"] == ["live_in", "investment"]

    for bad in ({"name": None}, {"price_inr": None}, {"external_ref": "Z"}):
        assert (await side.admin.patch(path, json=bad)).status_code == 422, bad
    assert (await side.sales.patch(path, json={"name": "No"})).status_code == 403
    other = await make_side()
    assert (await other.admin.patch(path, json={"name": "No"})).status_code == 404
