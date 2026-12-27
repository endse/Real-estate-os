import asyncio
import base64
import json
import logging

import pytest
from fakes import CALLER, FakeProvider, settings, start_in

from app.gateway import create_app

CREDS = {"exotel_ws_user": "exo", "exotel_ws_password": "s3cret"}
PATH = "/ws/telephony/exotel"


def basic(user="exo", password="s3cret"):
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"authorization": f"Basic {token}"}


def scope(kind, path, headers=None, query=""):
    return {
        "type": kind,
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "ws" if kind == "websocket" else "http",
        "method": "GET",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": query.encode(),
        "headers": [(k.encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": ("127.0.0.1", 1),
        "server": ("localhost", 8080),
        "subprotocols": [],
    }


async def get(app, path, headers=None, query=""):
    sent, inbox = [], asyncio.Queue()
    inbox.put_nowait({"type": "http.request", "body": b"", "more_body": False})

    async def send(message):
        sent.append(message)

    await asyncio.wait_for(app(scope("http", path, headers, query), inbox.get, send), 2)
    return sent[0]["status"], b"".join(m.get("body", b"") for m in sent[1:])


async def websocket(app, path, headers=None, query="", messages=()):
    """Connect, send the messages, and return everything the app sent back."""
    inbox, sent = asyncio.Queue(), []
    inbox.put_nowait({"type": "websocket.connect"})
    for message in messages:
        inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(message)})

    async def send(message):
        sent.append(message)

    await asyncio.wait_for(app(scope("websocket", path, headers, query), inbox.get, send), 2)
    return sent


def refused(sent):
    return [m["type"] for m in sent] == ["websocket.close"]


def make(tmp_path, provider=None, **overrides):
    provider = provider or FakeProvider(connect_error=OSError("no"))
    return create_app(settings(tmp_path, **overrides), lambda _: provider, start_timeout_s=0.1)


async def test_healthz(tmp_path):
    assert await get(make(tmp_path), "/healthz") == (200, b'{"status":"ok"}')


@pytest.mark.parametrize(
    "headers",
    [{}, basic(password="wrong"), basic(user="other"), {"authorization": "Basic ***"}],
)
async def test_wrong_or_missing_credentials_are_refused_before_accept(tmp_path, headers):
    assert refused(await websocket(make(tmp_path, **CREDS), PATH, headers))


@pytest.mark.parametrize("creds", [{}, {"exotel_ws_user": "exo", "exotel_ws_password": ""}])
async def test_unset_credentials_refuse_everyone(tmp_path, creds):
    assert refused(await websocket(make(tmp_path, **creds), PATH, basic(password="")))


async def test_good_call_runs_a_session_and_never_logs_the_number(tmp_path, caplog):
    caplog.set_level("DEBUG")
    sent = await websocket(
        make(tmp_path, **CREDS), PATH, basic(), messages=[{"event": "connected"}, start_in()]
    )
    assert sent[0]["type"] == "websocket.accept"
    assert sent[-1] == {"type": "websocket.close", "code": 1000, "reason": "connect_failed"}
    (path,) = (tmp_path / "calls").glob("*.json")
    assert CALLER[3:] not in path.read_text("utf-8") + caplog.text


@pytest.mark.parametrize("messages,code", [([], 1008), ([start_in(sample_rate="16000")], 1003)])
async def test_missing_start_or_wrong_sample_rate_is_rejected(tmp_path, messages, code):
    sent = await websocket(make(tmp_path, **CREDS), PATH, basic(), messages=messages)
    assert sent[-1]["code"] == code
    assert not (tmp_path / "calls").exists()


async def test_provider_that_cannot_be_built_closes_the_call(tmp_path, caplog):
    def broken(_):
        raise ValueError("key=SECRET")

    app = create_app(settings(tmp_path, **CREDS), broken)
    sent = await websocket(app, PATH, basic(), messages=[start_in()])
    assert sent[-1]["code"] == 1011 and "SECRET" not in caplog.text


async def test_dev_routes_are_404_when_off(tmp_path):
    app = make(tmp_path)
    assert (await get(app, "/dev/talk"))[0] == 404
    assert refused(await websocket(app, "/dev/ws"))


async def test_dev_routes_need_the_token_and_no_proxy_headers(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    app = make(tmp_path, dev_client=True)
    token = app.state.dev_token
    assert f"http://localhost:8080/dev/talk?token={token}" in caplog.text
    status, body = await get(app, "/dev/talk", query=f"token={token}")
    assert status == 200 and b"AudioWorklet" in body and b"echoCancellation: true" in body
    sent = await websocket(app, "/dev/ws", query=f"token={token}", messages=[start_in()])
    assert sent[0]["type"] == "websocket.accept"
    for query, headers in [
        ("", None),
        ("token=wrong", None),
        (f"token={token}", {"x-forwarded-for": "1.2.3.4"}),
        (f"token={token}", {"cf-connecting-ip": "1.2.3.4"}),
    ]:
        assert (await get(app, "/dev/talk", headers, query))[0] == 403
        assert refused(await websocket(app, "/dev/ws", headers, query))
