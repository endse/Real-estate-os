import asyncio
import base64
import logging
import traceback

import pytest

from app.settings import Settings
from app.voice.audio import mulaw_to_pcm16, pcm16_to_mulaw
from app.voice.providers.base import AudioOut, Closed, ProviderError, ToolCall, Transcript
from app.voice.providers.errors import ProviderConnectError
from app.voice.providers.factory import create_provider
from app.voice.providers.gemini_live import GeminiLiveProvider
from app.voice.providers.gpt_live import GptLiveProvider
from tests.fake_vendor import CONFIG, FakeVendor, next_event, rest

KEY = "sk-test-SECRET123"
STARTED = {"type": "session.started"}


def make(url: str, **kwargs) -> GptLiveProvider:
    return GptLiveProvider(
        KEY,
        model="gpt-live-1.2",
        voice="nira",
        speech_eagerness="low",
        backend_model="gpt-6-luna",
        url=url,
        **kwargs,
    )


async def session(vendor: FakeVendor, **kwargs):
    provider = make(vendor.url, **kwargs)
    await provider.connect(CONFIG)
    await vendor.next()  # session.start
    return provider, provider.events()


def response(delegation: str, kind: str, **body):
    event = {"type": f"response.{kind}", **body}
    return {"type": "response.event", "delegation_id": delegation, "event": event}


def created(delegation: str, rid: str):
    return response(delegation, "created", response={"id": rid, "output": []})


def ended(delegation: str, rid: str, kind: str = "completed"):
    return response(delegation, kind, response={"id": rid, "output": []})


def call(delegation: str, call_id: str, arguments: str = '{"bhk": 2}'):
    item = {"type": "function_call", "call_id": call_id, "name": "find_units"}
    return response(delegation, "output_item.done", item={**item, "arguments": arguments})


async def marker(vendor, events):
    """Wait until the provider has processed everything the vendor sent so far."""
    await vendor.send({"type": "session.output_transcript.delta", "delta": "|"})
    assert (await next_event(events)).text == "|"


async def assert_output(vendor, call_id):
    message = await vendor.next()
    assert message["type"] == "response.item.create"
    assert message["item"]["type"] == "function_call_output"
    assert message["item"]["call_id"] == call_id
    return message["item"]["output"]


async def assert_nothing_more(vendor, provider):
    await provider.send_audio(bytes(320))
    assert (await vendor.next())["type"] == "session.input_audio.append"


async def test_setup_message_and_auth():
    async with FakeVendor(STARTED) as vendor:
        provider = make(vendor.url, close_timeout=0.05)
        await provider.connect(CONFIG)
        assert await vendor.next() == {
            "type": "session.start",
            "event_id": "evt_1",
            "session": {
                "model": "gpt-live-1.2",
                "instructions": "talk nicely",
                "speech_eagerness": "low",
                "store": False,
                "audio": {
                    "format": {"type": "audio/pcmu", "rate": 8000},
                    "output": {"voice": "nira"},
                },
                "input": [
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [{"type": "input_text", "text": "greet the caller"}],
                    }
                ],
                "delegation": {
                    "type": "responses",
                    "responses": {
                        "model": "gpt-6-luna",
                        "instructions": "use the tools",
                        "tools": [
                            {
                                "type": "function",
                                "name": "find_units",
                                "description": "Find units",
                                "parameters": {"type": "object", "properties": {}},
                                "strict": False,
                            }
                        ],
                        "tool_choice": "auto",
                        "reasoning": {"effort": "low"},
                    },
                },
            },
        }
        assert vendor.headers["Authorization"] == f"Bearer {KEY}"
        await provider.close()


async def test_audio_and_transcripts_both_ways():
    async with FakeVendor(STARTED) as vendor:
        provider, events = await session(vendor, close_timeout=0.05)
        pcm = (1000).to_bytes(2, "little") * 160
        await provider.send_audio(pcm)
        sent = await vendor.next()
        assert base64.b64decode(sent["audio"]) == pcm16_to_mulaw(pcm)

        ulaw = bytes(range(160))
        # Sent before events() is first iterated: must not be lost.
        await vendor.send(
            {"type": "session.output_audio.delta", "delta": base64.b64encode(ulaw).decode()},
            {"type": "session.input_transcript.delta", "delta": "hel", "start_ms": 1, "end_ms": 2},
            "not json",
            "[1]",
            {"type": "session.output_audio.delta"},
            {"type": "something.new"},
            {"type": "session.output_transcript.delta", "delta": " lo"},
        )
        assert await next_event(events) == AudioOut(mulaw_to_pcm16(ulaw))
        assert await next_event(events) == Transcript("caller", "hel", 1, 2)
        assert await next_event(events) == Transcript("agent", " lo")
        await provider.close()


async def test_two_calls_get_one_response_create():
    async with FakeVendor(STARTED) as vendor:
        provider, events = await session(vendor, close_timeout=0.05)
        await vendor.send(created("d1", "r1"), call("d1", "c1"), call("d1", "c2"))
        assert await next_event(events) == ToolCall("c1", "find_units", {"bhk": 2})
        assert (await next_event(events)).call_id == "c2"

        await provider.send_tool_result("c1", {"units": 1})  # before completed
        assert await assert_output(vendor, "c1") == '{"units": 1}'
        await vendor.send(ended("d1", "r1"))
        await marker(vendor, events)
        await assert_nothing_more(vendor, provider)

        await provider.send_tool_result("c1", {"units": 9})  # duplicate: ignored
        await provider.send_tool_result("c2", {"units": 2})  # after completed
        await assert_output(vendor, "c2")
        assert (await vendor.next())["type"] == "response.create"
        await provider.send_tool_result("c2", {})
        await assert_nothing_more(vendor, provider)
        await provider.close()


async def test_results_before_completed_wait_for_it():
    async with FakeVendor(STARTED) as vendor:
        provider, events = await session(vendor, close_timeout=0.05)
        await vendor.send(created("d1", "r1"), call("d1", "c1"))
        await next_event(events)
        await provider.send_tool_result("c1", {})
        await assert_output(vendor, "c1")
        await assert_nothing_more(vendor, provider)
        await vendor.send(ended("d1", "r1"))
        assert (await vendor.next())["type"] == "response.create"
        await provider.close()


async def test_overlapping_delegations():
    async with FakeVendor(STARTED) as vendor:
        provider, events = await session(vendor, close_timeout=0.05)
        await vendor.send(
            created("d1", "r1"), created("d2", "r2"), call("d1", "c1"), call("d2", "c2")
        )
        await next_event(events)
        await next_event(events)
        await vendor.send(ended("d2", "r2"), ended("d1", "r1"))
        await marker(vendor, events)
        for call_id in ("c1", "c2"):
            await provider.send_tool_result(call_id, {})
            await assert_output(vendor, call_id)
            assert (await vendor.next())["type"] == "response.create"
        await assert_nothing_more(vendor, provider)
        await provider.close()


@pytest.mark.parametrize("kind", ["failed", "incomplete"])
async def test_abandoned_response_is_not_continued(kind):
    async with FakeVendor(STARTED) as vendor:
        provider, events = await session(vendor, close_timeout=0.05)
        await vendor.send(created("d1", "r1"), call("d1", "c1"), ended("d1", "r1", kind))
        await next_event(events)
        await marker(vendor, events)
        await provider.send_tool_result("c1", {})
        await assert_nothing_more(vendor, provider)
        await provider.close()


@pytest.mark.parametrize("arguments", ["{oops", "[1]"])
async def test_bad_arguments_are_answered_by_the_provider(arguments):
    async with FakeVendor(STARTED) as vendor:
        provider, events = await session(vendor, close_timeout=0.05)
        await vendor.send(created("d1", "r1"), call("d1", "c1", arguments), ended("d1", "r1"))
        assert "error" in await assert_output(vendor, "c1")
        assert (await vendor.next())["type"] == "response.create"
        await marker(vendor, events)  # no ToolCall was queued before the marker
        await provider.close()


async def test_close_collects_usage_and_is_idempotent():
    async with FakeVendor(STARTED) as vendor:
        provider, events = await session(vendor)
        collected = asyncio.create_task(rest(events))
        closing = asyncio.gather(provider.close(), provider.close())
        assert (await vendor.next())["type"] == "session.close"
        await vendor.send(
            {"type": "session.output_transcript.delta", "delta": "bye"},
            {"type": "session.closed", "usage": {"seconds": 3}, "reason": "client"},
        )
        await closing
        await provider.close()
        assert await collected == [
            Transcript("agent", "bye"),
            Closed("client", {"seconds": 3}),
        ]
        await provider.send_audio(bytes(320))
        await provider.send_tool_result("c1", {})
        assert await rest(provider.events()) == []


async def test_close_gives_up_after_timeout():
    async with FakeVendor(STARTED) as vendor:
        provider, events = await session(vendor, close_timeout=0.05)
        await provider.close()
        assert await rest(events) == [Closed("close_timeout")]


@pytest.mark.parametrize("how", ["abort", "close_frame"])
async def test_vendor_drop(how):
    async with FakeVendor(STARTED) as vendor:
        provider, events = await session(vendor)
        if how == "abort":
            vendor.drop()
        else:
            await vendor.close(1000)
        error, closed = await rest(events)
        assert isinstance(error, ProviderError) and error.fatal
        assert closed == Closed("connection_lost")
        await provider.send_audio(bytes(320))
        await provider.close()


async def test_errors_are_fatal_only_if_the_connection_then_closes():
    async with FakeVendor(STARTED) as vendor:
        provider, events = await session(vendor)
        error = {"code": "bad_thing", "message": f"nope {KEY}"}
        await vendor.send({"type": "error", "error": error})
        assert await next_event(events) == ProviderError("bad_thing", "nope ***", False)
        await assert_nothing_more(vendor, provider)
        await vendor.close(1011)
        assert await rest(events) == [
            ProviderError("bad_thing", "nope ***", True),
            Closed("connection_lost"),
        ]


async def test_close_without_connect():
    provider = make("ws://127.0.0.1:1")
    await provider.close()
    assert await rest(provider.events()) == [Closed("client_close")]


def assert_no_key(error: BaseException, caplog):
    assert error.__context__ is None and error.__cause__ is None
    assert KEY not in "".join(traceback.format_exception(error))
    assert KEY not in caplog.text


@pytest.mark.parametrize("vendor_name", ["gpt", "gemini"])
@pytest.mark.parametrize("failure", ["timeout", "error", "close", "refused", "bad_url"])
async def test_connect_failures_never_leak_the_key(vendor_name, failure, caplog):
    caplog.set_level(logging.DEBUG)
    reply = {"type": "error", "error": {"code": "denied", "message": f"bad key {KEY}"}}
    async with FakeVendor(reply if failure == "error" else None) as vendor:
        url = {"refused": "ws://127.0.0.1:1", "bad_url": "http://[bad"}.get(failure, vendor.url)
        timeout = 0.2 if failure == "timeout" else 5
        if vendor_name == "gpt":
            provider = make(url, connect_timeout=timeout)
        else:
            provider = GeminiLiveProvider(
                KEY,
                model="m",
                voice="v",
                language="hi-IN",
                silence_ms=600,
                url=url,
                connect_timeout=timeout,
            )
        connecting = asyncio.create_task(provider.connect(CONFIG))
        if failure == "close":
            await vendor.next()
            await vendor.close(1008, f"invalid {KEY}")
        with pytest.raises(ProviderConnectError) as caught:
            await asyncio.wait_for(connecting, 8)
        assert_no_key(caught.value, caplog)
        if failure == "timeout":
            assert "timed out" in str(caught.value)
        assert await rest(provider.events()) == [Closed("connect_failed")]
        await provider.close()


def test_factory():
    settings = Settings(_env_file=None, voice_provider="gpt_live", openai_api_key=KEY)
    assert isinstance(create_provider(settings), GptLiveProvider)
    settings = Settings(_env_file=None, voice_provider="gemini_live", gemini_api_key=KEY)
    assert isinstance(create_provider(settings), GeminiLiveProvider)


@pytest.mark.parametrize(
    "provider,env_var", [("gpt_live", "OPENAI_API_KEY"), ("gemini_live", "GEMINI_API_KEY")]
)
def test_factory_names_the_missing_key(provider, env_var):
    settings = Settings(
        _env_file=None, voice_provider=provider, openai_api_key=None, gemini_api_key=""
    )
    with pytest.raises(ValueError, match=env_var):
        create_provider(settings)
