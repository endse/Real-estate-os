import asyncio
import base64
import json
import logging

import numpy as np
import pytest

from app.voice.providers.base import (
    AudioOut,
    Closed,
    Interrupted,
    ProviderError,
    ToolCall,
    Transcript,
)
from app.voice.providers.gemini_live import GeminiLiveProvider
from tests.fake_vendor import CONFIG, FakeVendor, next_event, rest

KEY = "gm-SECRET456"
READY = {"setupComplete": {}}


def make(url: str, temperature: float | None = None) -> GeminiLiveProvider:
    return GeminiLiveProvider(
        KEY,
        model="gemini-live-1",
        voice="Kore",
        language="hi-IN",
        silence_ms=600,
        temperature=temperature,
        url=url,
    )


async def session(vendor: FakeVendor):
    provider = make(vendor.url)
    await provider.connect(CONFIG)
    await vendor.next()  # setup
    await vendor.next()  # greeting
    return provider, provider.events()


def audio(samples: np.ndarray) -> dict:
    data = base64.b64encode(samples.astype("<i2").tobytes()).decode()
    return {"modelTurn": {"parts": [{"inlineData": {"data": data}}]}}


async def test_setup_then_greeting(caplog):
    caplog.set_level(logging.DEBUG)
    async with FakeVendor(READY) as vendor:
        provider = make(vendor.url)
        await provider.connect(CONFIG)
        assert await vendor.next() == {
            "setup": {
                "model": "models/gemini-live-1",
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Kore"}},
                        "languageCode": "hi-IN",
                    },
                },
                "systemInstruction": {"parts": [{"text": "talk nicely\n\nuse the tools"}]},
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
                "realtimeInputConfig": {
                    "automaticActivityDetection": {
                        "startOfSpeechSensitivity": "START_SENSITIVITY_LOW",
                        "endOfSpeechSensitivity": "END_SENSITIVITY_LOW",
                        "silenceDurationMs": 600,
                        "prefixPaddingMs": 300,
                    }
                },
                "contextWindowCompression": {"slidingWindow": {}},
                "tools": [
                    {
                        "functionDeclarations": [
                            {
                                "name": "find_units",
                                "description": "Find units",
                                "parameters": {"type": "object", "properties": {}},
                            }
                        ]
                    }
                ],
            }
        }
        assert await vendor.next() == {"realtimeInput": {"text": "greet the caller"}}
        assert vendor.path == f"/live?key={KEY}"
        await provider.close()
        assert await rest(provider.events()) == [Closed("client_close")]
        assert KEY not in caplog.text


async def test_audio_is_resampled_both_ways_and_transcribed():
    async with FakeVendor(READY) as vendor:
        provider, events = await session(vendor)
        await provider.send_audio(bytes(320))
        sent = (await vendor.next())["realtimeInput"]["audio"]
        assert sent["mimeType"] == "audio/pcm;rate=16000"
        # Twice the input, less the few samples the resampler holds at start-up.
        assert 620 <= len(base64.b64decode(sent["data"])) <= 640

        content = {
            **audio(np.full(2400, 1000)),
            "inputTranscription": {"text": "hi"},
            "outputTranscription": {"text": "hello"},
            "turnComplete": True,
        }
        await vendor.send(json_bytes({"serverContent": content}))
        out = await next_event(events)
        assert isinstance(out, AudioOut) and len(out.pcm) == 1600  # 100 ms at 8 kHz
        assert await next_event(events) == Transcript("caller", "hi")
        assert await next_event(events) == Transcript("agent", "hello")
        await provider.close()


def json_bytes(message: dict) -> bytes:
    """Gemini may send JSON in binary frames."""
    return json.dumps(message).encode()


async def test_interruption_comes_first_and_drops_the_stale_tail():
    async with FakeVendor(READY) as vendor:
        provider, events = await session(vendor)
        await vendor.send({"serverContent": audio(np.full(480, 20000))})
        await next_event(events)
        await vendor.send({"serverContent": {**audio(np.zeros(480)), "interrupted": True}})
        assert await next_event(events) == Interrupted()
        assert await next_event(events) == AudioOut(bytes(320))  # nothing left over
        await provider.close()


async def test_tool_round_trip_and_cancellation():
    async with FakeVendor(READY) as vendor:
        provider, events = await session(vendor)
        calls = [{"id": i, "name": "find_units", "args": {"bhk": 3}} for i in ("a", "b")]
        await vendor.send({"toolCall": {"functionCalls": calls}})
        assert await next_event(events) == ToolCall("a", "find_units", {"bhk": 3})
        assert (await next_event(events)).call_id == "b"

        await vendor.send(
            {"toolCallCancellation": {"ids": ["a"]}},
            {"serverContent": {"outputTranscription": {"text": "|"}}},
        )
        await next_event(events)
        await provider.send_tool_result("a", {})  # cancelled: no-op
        await provider.send_tool_result("b", {"units": 2})
        await provider.send_tool_result("b", {"units": 2})  # duplicate: no-op
        assert await vendor.next() == {
            "toolResponse": {
                "functionResponses": [
                    {"id": "b", "name": "find_units", "response": {"result": {"units": 2}}}
                ]
            }
        }
        await provider.send_audio(bytes(320))
        assert "realtimeInput" in await vendor.next()
        await provider.close()


async def test_single_model_instructions_temperature_and_batched_tool_responses():
    from app.voice.providers.base import SessionConfig

    config = SessionConfig(
        live_instructions="dual live",
        backend_instructions="dual backend",
        greeting_instruction="greet",
        single_model_instructions="cohesive single prompt",
    )
    async with FakeVendor(READY) as vendor:
        provider = make(vendor.url, temperature=0.4)
        await provider.connect(config)
        setup = (await vendor.next())["setup"]
        assert setup["systemInstruction"] == {"parts": [{"text": "cohesive single prompt"}]}
        assert setup["generationConfig"]["temperature"] == 0.4
        await vendor.next()  # greeting

        events = provider.events()
        calls = [
            {"id": "t1", "name": "save_caller_details", "args": {"city": "Noida"}},
            {"id": "t2", "name": "search_properties", "args": {"city": "Noida"}},
        ]
        await vendor.send({"toolCall": {"functionCalls": calls}})
        assert (await next_event(events)).call_id == "t1"
        assert (await next_event(events)).call_id == "t2"

        # Answering the second before the first still waits and preserves original call order.
        await provider.send_tool_result("t2", {"results": []})
        assert vendor.received.empty()
        await provider.send_tool_result("t1", {"saved": ["city"]})
        sent = await vendor.next()
        assert sent == {
            "toolResponse": {
                "functionResponses": [
                    {
                        "id": "t1",
                        "name": "save_caller_details",
                        "response": {"result": {"saved": ["city"]}},
                    },
                    {
                        "id": "t2",
                        "name": "search_properties",
                        "response": {"result": {"results": []}},
                    },
                ]
            }
        }
        await provider.close()


async def test_a_saved_detail_waits_for_the_search_that_follows_it():
    """Answered alone, the model starts talking about homes before the search has run."""

    def call(ident: str, name: str) -> dict:
        return {"toolCall": {"functionCalls": [{"id": ident, "name": name, "args": {}}]}}

    async with FakeVendor(READY) as vendor:
        provider = make(vendor.url)
        await provider.connect(CONFIG)
        for _ in range(2):  # setup, greeting
            await vendor.next()
        events = provider.events()
        await vendor.send(call("s", "save_caller_details"))
        await next_event(events)
        await provider.send_tool_result("s", {"saved": ["city"]})
        await vendor.send(call("q", "search_properties"))
        await next_event(events)
        await asyncio.sleep(0.3)
        assert vendor.received.empty()  # not even after the hold: the search is still running
        await provider.send_tool_result("q", {"results": []})
        sent = (await vendor.next())["toolResponse"]["functionResponses"]
        assert [r["id"] for r in sent] == ["s", "q"]

        # On its own it is still answered, and the next call starts afresh.
        await vendor.send(call("s2", "save_caller_details"))
        await next_event(events)
        await provider.send_tool_result("s2", {"saved": ["name"]})
        [alone] = (await vendor.next())["toolResponse"]["functionResponses"]
        assert alone["id"] == "s2"
        await provider.close()


async def test_ending_the_call_does_not_prompt_another_goodbye():
    async with FakeVendor(READY) as vendor:
        provider = make(vendor.url)
        await provider.connect(CONFIG)
        for _ in range(2):  # setup, greeting
            await vendor.next()
        await vendor.send(
            {"toolCall": {"functionCalls": [{"id": "e", "name": "end_call", "args": {}}]}}
        )
        assert (await next_event(provider.events())).name == "end_call"
        await provider.send_tool_result("e", {"ok": True})
        [sent] = (await vendor.next())["toolResponse"]["functionResponses"]
        assert sent["scheduling"] == "SILENT"
        await provider.close()


async def test_bad_messages_and_go_away_do_not_end_the_session(caplog):
    async with FakeVendor(READY) as vendor:
        provider, events = await session(vendor)
        await vendor.send(
            "{broken",
            {"toolCall": {}},
            {"serverContent": {"modelTurn": {"parts": [1]}}},
            {"goAway": {"timeLeft": "5s"}},
            {"mystery": 1},
            {"serverContent": {"outputTranscription": {"text": "still here"}}},
        )
        assert await next_event(events) == Transcript("agent", "still here")
        assert "goAway" in caplog.text
        await provider.close()


async def test_clean_vendor_close():
    async with FakeVendor(READY) as vendor:
        provider, events = await session(vendor)
        await vendor.close(1000)
        assert await rest(events) == [Closed("vendor_closed")]
        await provider.send_audio(bytes(320))
        await provider.close()
        await provider.close()


async def test_vendor_drop(caplog):
    caplog.set_level(logging.DEBUG)
    async with FakeVendor(READY) as vendor:
        provider, events = await session(vendor)
        vendor.drop()
        error, closed = await rest(events)
        assert isinstance(error, ProviderError) and error.fatal
        assert closed == Closed("connection_lost")
        await provider.send_audio(bytes(320))
        await provider.send_tool_result("x", {})
        await provider.close()
        assert KEY not in caplog.text


async def test_a_note_does_not_prompt_speech_and_a_turn_can_be_ended():
    async with FakeVendor(READY) as vendor:
        provider, _ = await session(vendor)
        assert provider.capabilities.supports_notes and provider.capabilities.accepts_turn_end
        await provider.send_note("be brief")
        # realtimeInput text would be answered aloud.
        assert await vendor.next() == {
            "clientContent": {
                "turns": [{"role": "user", "parts": [{"text": "be brief"}]}],
                "turnComplete": False,
            }
        }
        await provider.end_turn()
        assert await vendor.next() == {"realtimeInput": {"audioStreamEnd": True}}
        await provider.close()


def tool_call(ident: str, name: str) -> dict:
    return {"toolCall": {"functionCalls": [{"id": ident, "name": name, "args": {}}]}}


async def test_a_ready_result_does_not_wait_for_an_earlier_slow_search():
    async with FakeVendor(READY) as vendor:
        provider = make(vendor.url)
        await provider.connect(CONFIG)
        for _ in range(2):  # setup, greeting
            await vendor.next()
        events = provider.events()
        for ident, name in (("q", "search_properties"), ("h", "request_human")):
            await vendor.send(tool_call(ident, name))
            await next_event(events)
        await provider.send_tool_result("h", {"ok": True})
        [sent] = (await vendor.next())["toolResponse"]["functionResponses"]
        assert sent["id"] == "h"
        await provider.close()


@pytest.mark.parametrize("closed", [False, True])
async def test_a_held_result_that_fails_ends_the_session_and_close_drops_it(monkeypatch, closed):
    async with FakeVendor(READY) as vendor:
        provider = make(vendor.url)
        await provider.connect(CONFIG)
        events = provider.events()
        await vendor.send(tool_call("s", "save_caller_details"))
        await next_event(events)
        sends = []

        async def broken(message, ws=None):
            sends.append(message)
            raise RuntimeError("secret detail")

        monkeypatch.setattr(provider, "_send", broken)
        await provider.send_tool_result("s", {"saved": ["name"]})
        if closed:
            await provider.close()
            await asyncio.sleep(0.3)
            assert sends == [] and not provider._held
        else:
            error = await next_event(events)
            assert (error.code, error.message, error.fatal) == (
                "tool_result_failed",
                "RuntimeError",
                True,
            )
            await provider.close()
