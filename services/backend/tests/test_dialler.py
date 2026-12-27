"""The Exotel dialler against a fake transport: nothing leaves this machine."""

import base64
import logging
from urllib.parse import parse_qs

import httpx
import pytest
from fakes import settings
from pydantic import ValidationError

from app import worker
from app.settings import Settings
from app.voice.dialler import REQUIRED, DevDialler, ExotelDialler, config_problem

NUMBER = "+919812345678"
TOKEN = "T0ken-secret_value"
SECRETS = (TOKEN, "api-key-1", "api-token-2", "ws-p@ss", "ws-p%40ss", NUMBER, "9812345678")


def configured(tmp_path, **overrides) -> Settings:
    return settings(
        tmp_path,
        exotel_account_sid="acct1",
        exotel_api_key="api-key-1",
        exotel_api_token="api-token-2",
        exotel_stream_url="wss://voice.example.test/ws/telephony/exotel",
        exotel_ws_user="exo",
        exotel_ws_password="ws-p@ss",
        **overrides,
    )


async def use(tmp_path, handler, work):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        return await work(ExotelDialler(http, configured(tmp_path)))


async def place(tmp_path, handler):
    return await use(tmp_path, handler, lambda d: d.place(NUMBER, "+918047111222", TOKEN))


def reply(status=200, **body):
    return lambda request: httpx.Response(status, **body)


async def test_the_request_exotel_gets(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"Call": {"Sid": "abc123", "Status": "queued"}})

    result = await place(tmp_path, handler)
    assert (result.outcome, result.provider_call_id) == ("placed", "abc123")
    (request,) = seen
    assert str(request.url) == ("https://api.in.exotel.com/v1/Accounts/acct1/Calls/connect.json")
    basic = base64.b64encode(b"api-key-1:api-token-2").decode()
    assert request.headers["authorization"] == f"Basic {basic}"
    form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
    assert form == {
        "From": NUMBER,
        "CallerId": "+918047111222",
        "StreamUrl": f"wss://exo:ws-p%40ss@voice.example.test/ws/telephony/exotel?cb={TOKEN}",
        "StreamType": "bidirectional",
        "TimeLimit": "900",
    }
    assert len(form["StreamUrl"]) <= 600
    assert not [s for s in SECRETS if s in caplog.text]


def broken(error):
    def handler(request):
        raise error(f"{request.url} {TOKEN}", request=request)

    return handler


@pytest.mark.parametrize(
    "handler,outcome",
    [
        (reply(400, json={"message": NUMBER}), "refused"),
        (reply(401), "refused"),
        (reply(429), "refused"),
        (reply(408), "unknown"),
        (reply(500), "unknown"),
        (reply(302), "unknown"),
        (reply(200, text="<html>"), "unknown"),
        (reply(200, json={"Call": {}}), "unknown"),
        (reply(200, json=[1]), "unknown"),
        (reply(200, json={"Call": {"Sid": "../x"}}), "unknown"),
        (broken(httpx.ReadTimeout), "unknown"),
        (broken(httpx.ConnectError), "unknown"),
    ],
)
async def test_only_a_clear_refusal_is_a_failure(tmp_path, caplog, handler, outcome):
    caplog.set_level(logging.DEBUG)
    assert (await place(tmp_path, handler)).outcome == outcome
    assert not [s for s in SECRETS if s in caplog.text]


@pytest.mark.parametrize(
    "theirs,ours",
    [
        ("busy", "busy"),
        ("no-answer", "no_answer"),
        ("failed", "failed"),
        ("completed", "completed"),
        ("in-progress", None),
        ("queued", None),
        (7, None),
    ],
)
async def test_call_status(tmp_path, theirs, ours):
    def handler(request):
        assert request.method == "GET"
        assert request.url.path == "/v1/Accounts/acct1/Calls/abc.json"
        return httpx.Response(200, json={"Call": {"Status": theirs}})

    assert await use(tmp_path, handler, lambda d: d.status("abc")) == ours


async def test_a_failed_lookup_says_nothing(tmp_path):
    for handler in (reply(500), broken(httpx.ReadTimeout)):
        assert await use(tmp_path, handler, lambda d: d.status("abc")) is None


async def test_the_dev_dialler_needs_no_network():
    result = await DevDialler().place(NUMBER, "+918047111222", TOKEN)
    assert result.outcome == "placed" and result.provider_call_id.startswith("dev-")
    assert await DevDialler().status(result.provider_call_id) is None


@pytest.mark.parametrize("name", [n for n in REQUIRED if n != "EXOTEL_API_HOST"])
def test_a_missing_setting_is_named(tmp_path, name):
    assert config_problem(configured(tmp_path)) is None
    config = configured(tmp_path).model_copy(update={name.lower(): None})
    assert config_problem(config) == f"{name} is not set."


@pytest.mark.parametrize(
    "url",
    [
        "https://voice.example.test/ws",
        "wss://user:pass@voice.example.test/ws",
        "wss://voice.example.test/ws?x=1",
        "wss://voice.example.test/" + "a" * 600,
    ],
)
def test_a_bad_stream_url_is_refused(tmp_path, url):
    config = configured(tmp_path).model_copy(update={"exotel_stream_url": url})
    assert "EXOTEL_STREAM_URL" in config_problem(config)


@pytest.mark.parametrize("mode", ["test", "live"])
def test_the_worker_does_not_start_without_exotel(tmp_path, monkeypatch, mode):
    config = settings(
        tmp_path, outbound_mode=mode, database_url="postgresql://x", openai_api_key="k"
    )
    monkeypatch.setattr(worker, "get_settings", lambda: config)
    with pytest.raises(SystemExit, match="EXOTEL_ACCOUNT_SID is not set"):
        worker.main()


def test_test_numbers_are_normalised_and_a_bad_one_stops_startup(tmp_path):
    config = settings(tmp_path, outbound_test_numbers=" 098123 45678, +91 98765 43210,")
    assert config.test_numbers == {NUMBER, "+919876543210"}
    assert settings(tmp_path).test_numbers == frozenset()
    with pytest.raises(ValidationError) as failure:
        settings(tmp_path, outbound_test_numbers=f"{NUMBER},12345999")
    assert "number 2" in str(failure.value)
    assert "12345999" not in str(failure.value) and NUMBER not in str(failure.value)
