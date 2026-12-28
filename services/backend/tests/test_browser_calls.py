# ruff: noqa: F811 (imported fixtures are named again as arguments)
"""Calls from the CRM: the token, the websocket and the call it makes."""

import asyncio
import json
import logging
import secrets
from datetime import UTC, datetime, timedelta

import pytest
from fakes import FakeProvider, frames, media_in, rows, settings, start_in, voice
from test_gateway import CREDS, basic, refused, scope

from app import gateway
from app.api.main import create_app as create_api
from app.domain import browser_calls, leads
from app.domain.common import Actor, DomainError
from app.settings import Settings
from app.voice import call_store
from app.voice.providers import base
from tests.test_api_crm import (  # noqa: F401 (fixtures)
    make_client,
    make_side,
    side,
)

# Far ahead, so that no test of lost calls, which works across organisations, closes these.
NOW = datetime(2040, 3, 5, 5, 30, tzinfo=UTC)  # 11:00 in India
URL = "ws://localhost:8090/ws/browser"
PATH = "/ws/browser"
ORIGIN = {"origin": "http://localhost:3100"}
REFUSED = {"type": "websocket.close", "code": 1008, "reason": "call refused"}


@pytest.fixture
def app(db):
    """The CRM API with calls from the browser switched on."""
    config = Settings(_env_file=None, database_url=None, browser_call_url=URL)
    application = create_api(config, db)
    application.state.clock = lambda: NOW
    return application


def number() -> str:
    return "+9198" + "".join(secrets.choice("0123456789") for _ in range(8))


def gateway_app(tmp_path, db, provider=None, now=NOW, **overrides):
    provider = provider or FakeProvider()
    overrides.setdefault("browser_call_url", URL)
    return gateway.create_app(
        settings(tmp_path, **overrides),
        lambda _: provider,
        database=db,
        now=lambda: now,
        start_timeout_s=0.1,
    )


async def token_for(db, org, phone=None, now=NOW) -> str:
    async with db.tenant(org.id) as connection:
        made = await browser_calls.create_token(connection, org.id, org.admin_id, phone, now)
    return made.token


def start_with(token=None, **extra) -> dict:
    message = start_in(caller="+919999999999", call_sid="CAclient")
    params = {**extra, **({} if token is None else {"bc": token})}
    message["start"]["custom_parameters"] = params
    return message


class Line:
    """A websocket held open against the app."""

    def __init__(self, application, path=PATH, headers=ORIGIN, query="") -> None:
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []
        self.inbox.put_nowait({"type": "websocket.connect"})
        self.task = asyncio.create_task(
            application(scope("websocket", path, headers, query), self.inbox.get, self._collect)
        )

    async def _collect(self, message: dict) -> None:
        self.sent.append(message)

    def say(self, message: dict) -> None:
        self.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(message)})

    async def until(self, wanted) -> None:
        async with asyncio.timeout(5):
            while not wanted():  # noqa: ASYNC110
                await asyncio.sleep(0.01)

    async def done(self) -> list[dict]:
        await asyncio.wait_for(self.task, 10)
        return self.sent

    def events(self) -> list[dict]:
        return [json.loads(m["text"]) for m in self.sent if "text" in m]


async def refusal(application, message, **connection) -> list[dict]:
    line = Line(application, **connection)
    line.say(message)
    return await line.done()


async def talk(application, provider, message, **connection) -> Line:
    """A whole call in which each side says something, then the caller hangs up."""
    provider.emit(base.Transcript("agent", "Namaste, main AI assistant hoon."))
    provider.emit(base.Transcript("caller", "Mujhe Baner mein flat chahiye."))
    line = Line(application, **connection)
    line.say(message)
    await line.until(lambda: provider.config is not None and provider.queue.empty())
    for frame in frames(voice(200)):
        line.say(media_in(frame))
    await line.until(lambda: len(provider.audio) == 10)
    line.say({"event": "stop"})
    await line.done()
    return line


async def calls_of(owner, org) -> list:
    return await rows(owner, "SELECT * FROM calls WHERE org_id = :o", o=org.id)


# The API.


async def test_a_token_is_made_and_only_its_hash_is_stored(side, owner):
    phone = number()
    response = await side.admin.post("/api/browser-calls", json={"phone": phone[3:]})
    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"url", "token", "expires_at"} and body["url"] == URL
    assert datetime.fromisoformat(body["expires_at"]) == NOW + timedelta(seconds=60)
    ((row,),) = await rows(
        owner,
        "SELECT to_jsonb(t) FROM browser_call_tokens t WHERE org_id = :o",
        o=side.org.id,
    )
    stored = json.loads(row) if isinstance(row, str) else row
    assert stored["phone_e164"] == phone and str(stored["user_id"]) == side.admin_id
    assert body["token"] not in json.dumps(stored)


async def test_a_bad_phone_and_a_salesperson_are_refused(side):
    bad = await side.admin.post("/api/browser-calls", json={"phone": "12345"})
    assert (bad.status_code, bad.json()["error"]["code"]) == (422, "invalid_phone")
    sales = await side.sales.post("/api/browser-calls", json={})
    assert sales.status_code == 403


async def test_unset_url_is_unavailable(app, side):
    app.state.settings = Settings(_env_file=None, database_url=None)
    response = await side.admin.post("/api/browser-calls", json={})
    assert (response.status_code, response.json()["error"]["code"]) == (409, "unavailable")
    assert (await side.admin.get("/api/org-settings")).json()["browser_calls"] is False


async def test_daily_limit_counts_the_organisations_own_day(db, owner, make_org):
    org = await make_org()
    late = datetime(2040, 3, 5, 18, 29, tzinfo=UTC)  # 23:59 in India
    midnight = late + timedelta(minutes=1)
    add = (
        "INSERT INTO browser_call_tokens (org_id, user_id, token_hash, created_at, expires_at)"
        " SELECT :o, :u, sha256(gen_random_uuid()::text::bytea), :at, :at"
        " FROM generate_series(1, :n)"
    )
    # 00:00 in India that day, and the minute before it, which was the day before.
    day = datetime(2040, 3, 4, 18, 30, tzinfo=UTC)
    await rows(owner, add, o=org.id, u=org.admin_id, at=day, n=49)
    await rows(owner, add, o=org.id, u=org.admin_id, at=day - timedelta(minutes=1), n=5)
    results = await asyncio.gather(
        *(token_for(db, org, now=late) for _ in range(5)), return_exceptions=True
    )
    refused_ones = [r for r in results if isinstance(r, DomainError)]
    assert len(refused_ones) == 4 and {r.code for r in refused_ones} == {"rate_limited"}
    assert await token_for(db, org, now=midnight)


async def test_the_limit_is_a_429(side, owner):
    await rows(
        owner,
        "INSERT INTO browser_call_tokens (org_id, user_id, token_hash, created_at, expires_at)"
        " SELECT :o, :u, sha256(gen_random_uuid()::text::bytea), :at, :at"
        " FROM generate_series(1, 50)",
        o=side.org.id,
        u=side.org.admin_id,
        at=NOW,
    )
    response = await side.admin.post("/api/browser-calls", json={})
    assert (response.status_code, response.json()["error"]["code"]) == (429, "rate_limited")


# The websocket.


@pytest.mark.parametrize("headers", [{}, {"origin": "http://evil.example"}, {"origin": "null"}])
async def test_wrong_or_missing_origin_is_refused_before_accept(tmp_path, db, make_org, headers):
    org = await make_org()
    token = await token_for(db, org)
    application = gateway_app(tmp_path, db)
    assert refused(await refusal(application, start_with(token), headers=headers))
    # The token was not spent.
    assert await call_store.open_browser_call(
        db, token=token, voice_provider="fake", voice_model="m", now=NOW
    )


async def test_web_origins_can_be_changed(tmp_path, db):
    application = gateway_app(tmp_path, db, web_origins="https://crm.example/, http://x.test")
    sent = await refusal(application, start_with(), headers={"origin": "https://crm.example"})
    assert sent[0]["type"] == "websocket.accept" and sent[-1] == REFUSED


@pytest.mark.parametrize("url", [None, ""])
async def test_route_is_absent_when_the_url_is_unset(tmp_path, db, url):
    application = gateway_app(tmp_path, db, browser_call_url=url)
    assert refused(await refusal(application, start_with("x")))


async def test_route_is_absent_without_a_database(tmp_path):
    application = gateway_app(tmp_path, None, database_url=None)
    assert refused(await refusal(application, start_with("x")))


async def test_bad_used_and_expired_tokens_are_refused_alike(tmp_path, db, make_org, owner):
    org = await make_org()
    used, expired, good = [await token_for(db, org) for _ in range(3)]
    await call_store.open_browser_call(
        db, token=used, voice_provider="fake", voice_model="m", now=NOW
    )
    later = gateway_app(tmp_path, db, now=NOW + timedelta(seconds=60))
    application = gateway_app(tmp_path, db)
    cases = [
        (application, start_with(used), {}),
        (later, start_with(expired), {}),
        (application, start_with(good[:-1] + ("A" if good[-1] != "A" else "B")), {}),
        (application, start_with("\ud800"), {}),
        (application, start_with(), {}),
        (application, start_with(""), {}),
        (application, start_with(good, cb="anything"), {}),
        (application, start_with(good), {"query": "cb=anything"}),
        (application, start_with(), {"query": f"bc={good}"}),
    ]
    for target, message, connection in cases:
        sent = await refusal(target, message, **connection)
        assert sent[1:] == [REFUSED]
    assert len(await calls_of(owner, org)) == 1


@pytest.mark.parametrize("change", ["active = false", "role = 'sales'"])
async def test_an_admin_who_no_longer_is_one_cannot_redeem(tmp_path, db, make_org, owner, change):
    org = await make_org()
    token = await token_for(db, org)
    await rows(owner, f"UPDATE users SET {change} WHERE id = :u", u=org.admin_id)
    sent = await refusal(gateway_app(tmp_path, db), start_with(token))
    assert sent[-1] == REFUSED
    assert await calls_of(owner, org) == []


async def test_two_connections_with_one_token_make_one_call(db, make_org, owner):
    org = await make_org()
    token = await token_for(db, org, number())
    results = await asyncio.gather(
        *(
            call_store.open_browser_call(
                db, token=token, voice_provider="fake", voice_model="m", now=NOW
            )
            for _ in range(2)
        ),
        return_exceptions=True,
    )
    assert sorted(type(r).__name__ for r in results) == ["BrowserCallRefused", "OpenedCall"]
    assert len(await calls_of(owner, org)) == 1


async def test_a_call_with_a_phone_is_stored_on_that_persons_lead(tmp_path, db, make_org, owner):
    org, other = await make_org(), await make_org()
    phone = number()
    async with db.tenant(org.id) as connection:
        lead, _ = await leads.open_lead(
            connection, org.id, Actor("system"), phone, "manual", name="Meera"
        )
    token = await token_for(db, org, "0" + phone[3:])
    provider = FakeProvider()
    message = start_with(token)
    message["start"]["to"] = other.phone_line  # the dialled number does not count
    line = await talk(gateway_app(tmp_path, db, provider), provider, message)

    (call,) = await calls_of(owner, org)
    assert await calls_of(owner, other) == []
    assert line.events()[0] == {"event": "call", "call_id": str(call.id)}
    assert (call.telephony_provider, call.direction, call.status, call.lead_id) == (
        "browser",
        "inbound",
        "completed",
        lead.id,
    )
    assert call.provider_call_id.startswith("browser-")
    assert "Meera" in provider.config.live_instructions
    assert call.recording_path == f"recordings/{org.id}/{call.id}.wav"
    assert (tmp_path / call.recording_path).is_file()
    turns = await rows(
        owner, "SELECT speaker FROM transcript_turns WHERE call_id = :c ORDER BY seq", c=call.id
    )
    assert [t.speaker for t in turns] == ["agent", "caller"]
    ((status,),) = await rows(
        owner, "SELECT status FROM call_summaries WHERE call_id = :c", c=call.id
    )
    assert status == "pending"
    ((linked,),) = await rows(
        owner, "SELECT call_id FROM browser_call_tokens WHERE org_id = :o", o=org.id
    )
    assert linked == call.id


async def test_a_call_without_a_phone_has_no_lead_and_no_number(tmp_path, db, make_org, owner):
    org = await make_org()
    token = await token_for(db, org)
    provider = FakeProvider()
    await talk(gateway_app(tmp_path, db, provider), provider, start_with(token))
    (call,) = await calls_of(owner, org)
    assert (call.lead_id, call.customer_id, call.status) == (None, None, "completed")
    assert await rows(owner, "SELECT 1 FROM customers WHERE org_id = :o", o=org.id) == []


@pytest.mark.parametrize("configured,limit", [(900, 300), (100, 100)])
async def test_a_browser_call_lasts_five_minutes_at_most(
    tmp_path, db, make_org, monkeypatch, configured, limit
):
    seen = []

    class Session(gateway.CallSession):
        def __init__(self, ws, start, provider, tools, config, **kwargs):
            seen.append(config.max_call_seconds)
            super().__init__(ws, start, provider, tools, config, **kwargs)

    monkeypatch.setattr(gateway, "CallSession", Session)
    org = await make_org()
    application = gateway_app(
        tmp_path, db, FakeProvider(connect_error=OSError("no")), max_call_seconds=configured
    )
    await refusal(application, start_with(await token_for(db, org)))
    assert seen == [limit]


async def test_the_exotel_route_ignores_a_browser_token(tmp_path, db, make_org, owner):
    org = await make_org()
    token = await token_for(db, org)
    application = gateway_app(tmp_path, db, FakeProvider(connect_error=OSError("no")), **CREDS)
    message = start_in(called=org.phone_line, call_sid=f"CA{secrets.token_hex(8)}")
    message["start"]["custom_parameters"] = {"bc": token}
    sent = await refusal(application, message, path="/ws/telephony/exotel", headers=basic())
    assert not any("text" in m and '"call"' in m["text"] for m in sent)
    (call,) = await calls_of(owner, org)
    assert call.telephony_provider == "exotel"
    ((used,),) = await rows(
        owner, "SELECT used_at FROM browser_call_tokens WHERE org_id = :o", o=org.id
    )
    assert used is None


async def test_the_token_is_in_no_log_or_file(tmp_path, side, db, caplog):
    caplog.set_level(logging.DEBUG)
    response = await side.admin.post("/api/browser-calls", json={"phone": number()})
    token = response.json()["token"]
    provider = FakeProvider()
    application = gateway_app(tmp_path, db, provider)
    await talk(application, provider, start_with(token))
    await refusal(application, start_with(token), query=f"bc={token}")
    logging.getLogger("uvicorn.access").info('"WebSocket %s"', f"/ws/browser?bc={token}")
    assert "bc=***" in caplog.text and token not in caplog.text
    assert all(token.encode() not in f.read_bytes() for f in tmp_path.rglob("*") if f.is_file())


@pytest.mark.parametrize("url", ["http://localhost:8090/ws/browser", "ws://", "ws://a@b/x"])
def test_browser_call_url_must_be_a_websocket_address(url):
    with pytest.raises(ValueError, match="BROWSER_CALL_URL"):
        Settings(_env_file=None, browser_call_url=url)
