"""Login, sessions and user management through the API."""

import asyncio
import hashlib
import logging
import secrets

import httpx
import pytest
from argon2 import PasswordHasher
from pydantic import SecretStr
from sqlalchemy import text

from app.api.auth import LoginThrottle
from app.api.main import create_app
from app.domain import auth
from app.domain.common import Actor, DomainError
from app.settings import Settings

PASSWORD = "correct-horse-battery"
CSRF = {"X-Requested-With": "realestate-os"}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, session_hours=12, cookie_secure=True, database_url=None)


@pytest.fixture
def app(settings, db):
    return create_app(settings, db)


@pytest.fixture
async def make_client(app):
    clients = []

    def make(headers=CSRF, ip="127.0.0.1") -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=app, client=(ip, 5000))
        client = httpx.AsyncClient(transport=transport, base_url="https://test", headers=headers)
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.aclose()


@pytest.fixture
def add_user(db):
    async def add(org, role="admin") -> auth.User:
        async with db.tenant(org.id) as connection:
            return await auth.create_user(
                connection,
                org.id,
                Actor("system"),
                email=f"{secrets.token_hex(8)}@example.test",
                full_name="Test Person",
                password=PASSWORD,
                role=role,
            )

    return add


async def sign_in(client, email, password=PASSWORD) -> httpx.Response:
    return await client.post("/api/auth/login", json={"email": email, "password": password})


async def audit_actions(owner, user_id) -> list[str]:
    async with owner.connect() as connection:
        rows = await connection.execute(
            text("SELECT action FROM audit_logs WHERE target_id = :id ORDER BY id"),
            {"id": str(user_id)},
        )
        return rows.scalars().all()


async def test_good_login_then_me_then_logout(make_client, make_org, add_user, owner):
    org = await make_org()
    user = await add_user(org)
    client = make_client()
    response = await sign_in(client, f"  {user.email.upper()} ")
    assert response.status_code == 200
    expected = {
        "user": {"id": str(user.id), "email": user.email, "full_name": "Test Person"},
        "role": "admin",
        "org_name": f"Org {org.slug.removeprefix('org-')}",
        "ai_calls": False,
        "demo": False,
        "timezone": "Asia/Kolkata",
    }
    assert response.json() == expected
    assert (await client.get("/api/auth/me")).json() == expected
    token = client.cookies["session"]

    assert (await client.post("/api/auth/logout")).status_code == 204
    assert "session" not in client.cookies
    client.cookies.set("session", token)
    assert (await client.get("/api/auth/me")).status_code == 401
    assert await audit_actions(owner, user.id) == ["user.created", "login", "logout"]


async def test_cookie_flags(make_client, make_org, add_user):
    user = await add_user(await make_org())
    response = await sign_in(make_client(), user.email)
    parts = {part.strip().lower() for part in response.headers["set-cookie"].split(";")}
    assert {"httponly", "secure", "samesite=lax", "path=/", "max-age=43200"} <= parts


async def test_cookie_secure_can_be_turned_off(app, make_client, make_org, add_user):
    app.state.settings.cookie_secure = False
    user = await add_user(await make_org())
    response = await sign_in(make_client(), user.email)
    assert "secure" not in response.headers["set-cookie"].lower()


async def test_wrong_password_looks_like_unknown_email(make_client, make_org, add_user, owner):
    user = await add_user(await make_org())
    wrong = await sign_in(make_client(), user.email, "not-the-password")
    unknown = await sign_in(make_client(), "nobody-" + user.email)
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert "set-cookie" not in wrong.headers and "set-cookie" not in unknown.headers
    assert await audit_actions(owner, user.id) == ["user.created", "login_failed"]


async def test_unknown_email_still_costs_a_password_check(db, monkeypatch):
    checked = []
    monkeypatch.setattr(auth, "_verify", lambda stored, password: checked.append(stored))
    with pytest.raises(DomainError):
        await auth.login(db, f"{secrets.token_hex(8)}@example.test", PASSWORD, 1)
    assert checked == [auth._DUMMY_HASH]


async def test_unusable_hash_is_just_a_wrong_password(make_client, make_org):
    org = await make_org()
    tag = org.slug.removeprefix("org-")
    assert (await sign_in(make_client(), f"admin-{tag}@example.test")).status_code == 401


async def test_inactive_user_cannot_log_in(make_client, make_org, add_user, owner):
    user = await add_user(await make_org())
    async with owner.begin() as connection:
        await connection.execute(
            text("UPDATE users SET active = false WHERE id = :id"), {"id": user.id}
        )
    response = await sign_in(make_client(), user.email)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "bad_credentials"


@pytest.mark.parametrize("column", ["expires_at", "revoked_at"])
async def test_expired_and_revoked_sessions(make_client, make_org, add_user, owner, column):
    user = await add_user(await make_org())
    client = make_client()
    await sign_in(client, user.email)
    async with owner.begin() as connection:
        await connection.execute(
            text(f"UPDATE sessions SET {column} = now() - interval '1 second' WHERE user_id = :id"),
            {"id": user.id},
        )
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_only_the_token_hash_is_stored(make_client, make_org, add_user, owner):
    user = await add_user(await make_org())
    client = make_client()
    await sign_in(client, user.email)
    token = client.cookies["session"]
    async with owner.connect() as connection:
        stored = await connection.scalar(
            text("SELECT token_hash FROM sessions WHERE user_id = :id"), {"id": user.id}
        )
        everything = await connection.scalar(
            text(
                "SELECT string_agg(row, ' ') FROM (SELECT s::text AS row FROM sessions s"
                " WHERE user_id = :id UNION ALL SELECT a::text FROM audit_logs a"
                " WHERE actor_user_id = :id) t"
            ),
            {"id": user.id},
        )
    assert stored == hashlib.sha256(token.encode()).digest()
    assert token not in everything


async def test_outdated_hash_is_replaced_at_login(db, make_org, add_user, owner):
    user = await add_user(await make_org())
    weak = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
    async with owner.begin() as connection:
        await connection.execute(
            text("UPDATE users SET password_hash = :h WHERE id = :id"), {"h": weak, "id": user.id}
        )
    await auth.login(db, user.email, PASSWORD, 1)
    async with owner.connect() as connection:
        stored = await connection.scalar(
            text("SELECT password_hash FROM users WHERE id = :id"), {"id": user.id}
        )
    assert stored != weak and stored.startswith("$argon2id$")
    await auth.login(db, user.email, PASSWORD, 1)


@pytest.mark.parametrize("headers", [{}, {"X-Requested-With": "XMLHttpRequest"}])
async def test_writes_need_the_csrf_header(make_client, make_org, add_user, headers):
    user = await add_user(await make_org())
    client = make_client(headers=headers)
    response = await sign_in(client, user.email)
    assert response.status_code == 403
    assert "set-cookie" not in response.headers
    assert (await client.post("/api/auth/logout")).status_code == 403
    assert (await client.patch(f"/api/users/{user.id}", json={"active": False})).status_code == 403
    assert (await client.get("/healthz")).status_code == 200


async def test_email_is_throttled_until_the_window_passes(app, make_client, make_org, add_user):
    clock = Clock()
    app.state.login_throttle = LoginThrottle(clock=clock)
    user = await add_user(await make_org())
    client = make_client()
    # Successful logins do not count.
    for _ in range(6):
        assert (await sign_in(client, user.email)).status_code == 200
    for _ in range(5):
        assert (await sign_in(client, user.email, "wrong-password")).status_code == 401
    blocked = await sign_in(make_client(ip="10.0.0.2"), user.email.upper())
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "rate_limited"
    clock.now += 899
    assert (await sign_in(client, user.email)).status_code == 429
    clock.now += 1
    assert (await sign_in(client, user.email)).status_code == 200


async def test_ip_is_throttled_and_forwarded_header_is_ignored(make_client):
    client = make_client(ip="10.1.1.1")
    for number in range(20):
        response = await client.post(
            "/api/auth/login",
            json={"email": f"{number}-{secrets.token_hex(4)}@example.test", "password": "x"},
            headers={"X-Forwarded-For": f"192.0.2.{number}"},
        )
        assert response.status_code == 401
    assert (await sign_in(client, "another@example.test")).status_code == 429
    assert (await sign_in(make_client(ip="10.1.1.2"), "another@example.test")).status_code == 401


async def test_parallel_guesses_cannot_pass_the_limit(make_client, make_org, add_user):
    user = await add_user(await make_org())
    client = make_client()
    responses = await asyncio.gather(*(sign_in(client, user.email, "wrong") for _ in range(9)))
    assert sorted(r.status_code for r in responses) == [401] * 5 + [429] * 4


def test_throttle_memory_is_bounded():
    throttle = LoginThrottle(max_keys=10)
    for number in range(100):
        throttle.start(f"{number}@example.test", f"ip-{number}")
    assert len(throttle) == 10


async def test_sales_cannot_use_admin_routes(make_client, make_org, add_user):
    org = await make_org()
    sales = await add_user(org, "sales")
    client = make_client()
    await sign_in(client, sales.email)
    new = {"email": "x@example.test", "full_name": "X", "password": PASSWORD, "role": "admin"}
    for response in (
        await client.get("/api/users"),
        await client.post("/api/users", json=new),
        await client.patch(f"/api/users/{org.admin_id}", json={"active": False}),
    ):
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"
    assert (await client.get("/api/auth/me")).json()["role"] == "sales"


async def test_admin_routes_need_a_session(make_client):
    client = make_client()
    assert (await client.get("/api/users")).status_code == 401
    client.cookies.set("session", "made-up")
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_admin_creates_and_lists_users(make_client, make_org, add_user):
    org = await make_org()
    admin = await add_user(org)
    client = make_client()
    await sign_in(client, admin.email)
    email = f"New-{secrets.token_hex(6)}@Example.test"
    new = {"email": email, "full_name": "New Person", "password": PASSWORD, "role": "sales"}
    created = await client.post("/api/users", json=new)
    assert created.status_code == 201
    assert created.json()["email"] == email.lower()
    assert "password" not in created.text and "argon2" not in created.text
    listed = await client.get("/api/users")
    assert created.json() in listed.json()
    assert "password" not in listed.text and "argon2" not in listed.text
    assert (await sign_in(make_client(), email)).status_code == 200

    duplicate = await client.post("/api/users", json=new)
    assert duplicate.status_code == 409
    for change in ({"password": "short-pass1"}, {"role": "owner"}, {"email": "nonsense"}):
        response = await client.post("/api/users", json=new | change)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid"
    extra = await client.post("/api/users", json=new | {"org_id": str(org.id)})
    assert extra.status_code == 422
    assert PASSWORD not in extra.text


async def test_admin_of_one_org_cannot_see_or_change_another(make_client, make_org, add_user):
    a, b = await make_org(), await make_org()
    admin_a, sales_b = await add_user(a), await add_user(b, "sales")
    client, victim = make_client(), make_client()
    await sign_in(client, admin_a.email)
    await sign_in(victim, sales_b.email)
    listed = {row["id"] for row in (await client.get("/api/users")).json()}
    assert listed == {str(a.admin_id), str(a.sales_id), str(admin_a.id)}
    response = await client.patch(f"/api/users/{sales_b.id}", json={"active": False})
    assert response.status_code == 404
    assert (await victim.get("/api/auth/me")).status_code == 200


async def test_deactivation_ends_sessions_for_good(make_client, make_org, add_user, owner):
    org = await make_org()
    admin, sales = await add_user(org), await add_user(org, "sales")
    boss, worker = make_client(), make_client()
    await sign_in(boss, admin.email)
    await sign_in(worker, sales.email)

    response = await boss.patch(f"/api/users/{sales.id}", json={"active": False})
    assert response.status_code == 200 and response.json()["active"] is False
    assert (await worker.get("/api/auth/me")).status_code == 401
    assert (await boss.patch(f"/api/users/{sales.id}", json={"active": True})).status_code == 200
    assert (await worker.get("/api/auth/me")).status_code == 401
    assert (await sign_in(worker, sales.email)).status_code == 200
    assert "user.deactivated" in await audit_actions(owner, sales.id)


async def test_admin_cannot_deactivate_themself(make_client, make_org, add_user):
    admin = await add_user(await make_org())
    client = make_client()
    await sign_in(client, admin.email)
    response = await client.patch(f"/api/users/{admin.id}", json={"active": False})
    assert response.status_code == 403
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_domain_refuses_a_non_admin_actor(db, make_org):
    org = await make_org()
    with pytest.raises(DomainError) as refused:
        async with db.tenant(org.id) as connection:
            await auth.set_user_active(
                connection, org.id, Actor("user", user_id=org.sales_id), org.admin_id, False
            )
    assert refused.value.code == "forbidden"


@pytest.mark.parametrize(
    ("code", "status"),
    [("not_found", 404), ("slot_taken", 409), ("conflict", 409), ("anything_else", 422)],
)
async def test_domain_errors_map_to_statuses(app, make_client, code, status):
    @app.get("/boom")
    async def boom() -> None:
        raise DomainError(code, "No.")

    response = await make_client().get("/boom")
    assert response.status_code == status
    assert response.json() == {"error": {"code": code, "message": "No."}}


async def test_unhandled_errors_leak_nothing(app, make_client, caplog):
    @app.get("/boom")
    async def boom() -> None:
        raise ValueError("secret detail " + str(4242))

    with caplog.at_level(logging.ERROR):
        response = await make_client().get("/boom")
    assert response.status_code == 500
    assert response.json() == {"error": {"code": "internal", "message": "Something went wrong."}}
    assert "ValueError" in caplog.text
    assert "secret detail 4242" not in caplog.text


async def test_startup_without_a_database_url_fails_clearly(settings):
    app = create_app(settings)
    with pytest.raises(RuntimeError, match="DATABASE_URL is not set"):
        async with app.router.lifespan_context(app):
            pass


async def test_lifespan_disposes_only_its_own_database(settings, db, monkeypatch):
    disposed = []

    async def dispose(self) -> None:
        disposed.append(self)

    monkeypatch.setattr("app.db.Database.dispose", dispose)
    given = create_app(settings, db)
    async with given.router.lifespan_context(given):
        pass
    assert disposed == []

    settings.database_url = SecretStr("postgresql+asyncpg://u:p@127.0.0.1:1/x")
    own = create_app(settings)
    async with own.router.lifespan_context(own):
        pass
    assert disposed == [own.state.database]
    monkeypatch.undo()
