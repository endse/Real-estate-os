"""Resetting a colleague's password and changing one's own."""

import asyncio

from sqlalchemy import text

from tests.test_api_crm import (  # noqa: F401 (fixtures)
    PASSWORD,
    app,
    make_client,
    make_side,
    side,
)

NEW = "another-long-password"


async def email_of(client) -> str:
    return (await client.get("/api/auth/me")).json()["user"]["email"]


async def sign_in(client, email, password) -> int:
    response = await client.post("/api/auth/login", json={"email": email, "password": password})
    return response.status_code


async def audit(owner, org) -> list:
    async with owner.connect() as connection:
        found = await connection.execute(
            text("SELECT action, data::text AS data FROM audit_logs WHERE org_id = :org"),
            {"org": org.id},
        )
        return found.all()


async def test_reset_ends_the_users_sessions(side, make_side, make_client, owner):  # noqa: F811
    email = await email_of(side.sales)
    second = make_client()
    assert await sign_in(second, email, PASSWORD) == 200
    path = f"/api/users/{side.sales_id}/password"

    assert (await side.sales.post(path, json={"password": NEW})).status_code == 403
    other = await make_side()
    assert (await other.admin.post(path, json={"password": NEW})).status_code == 404
    short = await side.admin.post(path, json={"password": "short"})
    assert (short.status_code, short.json()["error"]["code"]) == (422, "invalid")
    mine = await side.admin.post(f"/api/users/{side.admin_id}/password", json={"password": NEW})
    assert (mine.status_code, mine.json()["error"]["code"]) == (422, "invalid")

    assert (await side.admin.post(path, json={"password": NEW})).status_code == 204
    for client in (side.sales, second):
        assert (await client.get("/api/auth/me")).status_code == 401
    assert (await side.admin.get("/api/auth/me")).status_code == 200
    assert await sign_in(make_client(), email, PASSWORD) == 401
    assert await sign_in(make_client(), email, NEW) == 200

    rows = await audit(owner, side.org)
    assert "user.password_reset" in {row.action for row in rows}
    assert not any(NEW in row.data or PASSWORD in row.data for row in rows)


async def test_own_change_keeps_this_session(side, make_client, owner):  # noqa: F811
    email = await email_of(side.sales)
    second = make_client()
    assert await sign_in(second, email, PASSWORD) == 200

    async def change(current, new):
        return await side.sales.post(
            "/api/auth/password", json={"current_password": current, "new_password": new}
        )

    wrong = await change("not-the-password", NEW)
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (422, "wrong_password")
    assert (await change(PASSWORD, "short")).json()["error"]["code"] == "invalid"
    assert (await second.get("/api/auth/me")).status_code == 200

    assert (await change(PASSWORD, NEW)).status_code == 204
    assert (await side.sales.get("/api/auth/me")).status_code == 200
    assert (await second.get("/api/auth/me")).status_code == 401
    assert await sign_in(make_client(), email, NEW) == 200
    assert await sign_in(make_client(), email, PASSWORD) == 401

    rows = await audit(owner, side.org)
    actions = {row.action for row in rows}
    assert {"user.password_changed", "password_change_failed"} <= actions
    assert not any(NEW in row.data or PASSWORD in row.data for row in rows)


async def test_wrong_current_password_is_throttled(side):  # noqa: F811
    async def change(current):
        return await side.sales.post(
            "/api/auth/password", json={"current_password": current, "new_password": NEW}
        )

    results = await asyncio.gather(*(change("guess-guess-guess") for _ in range(8)))
    assert sorted(r.status_code for r in results) == [422] * 5 + [429] * 3
    assert (await change(PASSWORD)).status_code == 429


async def test_signed_out(make_client):  # noqa: F811
    response = await make_client().post(
        "/api/auth/password", json={"current_password": PASSWORD, "new_password": NEW}
    )
    assert response.status_code == 401
