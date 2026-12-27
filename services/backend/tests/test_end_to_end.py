"""The whole path over real sockets: Exotel client -> gateway -> GPT-Live adapter -> fake vendor."""

import asyncio
import base64
import json

import uvicorn
from websockets.asyncio.client import connect

from app.gateway import create_app
from app.voice.audio import pcm16_to_mulaw
from app.voice.providers.gpt_live import GptLiveProvider
from tests.fake_vendor import FakeVendor
from tests.fakes import CALLER, frames, media_in, settings, start_in, voice


def audio(ms: int) -> dict:
    data = base64.b64encode(pcm16_to_mulaw(voice(ms))).decode()
    return {"type": "session.output_audio.delta", "delta": data}


def nested(kind: str, **body) -> dict:
    event = {"type": f"response.{kind}", **body}
    return {"type": "response.event", "delegation_id": "d1", "event": event}


async def until(receive, wanted) -> dict:
    async with asyncio.timeout(3):
        while True:
            message = await receive()
            if wanted(message):
                return message


async def test_a_whole_call(tmp_path):
    config = settings(tmp_path, exotel_ws_user="u", exotel_ws_password="p")
    async with FakeVendor({"type": "session.started"}) as vendor:

        def provider(_):
            return GptLiveProvider(
                "sk-test",
                model="gpt-live-1.2",
                voice="nira",
                speech_eagerness="low",
                backend_model="gpt-6-luna",
                url=vendor.url,
            )

        app = create_app(config, provider)
        server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
        serving = asyncio.create_task(server.serve())
        while not server.started:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        auth = {"Authorization": "Basic " + base64.b64encode(b"u:p").decode()}
        url = f"ws://127.0.0.1:{port}/ws/telephony/exotel"
        try:
            async with connect(url, additional_headers=auth) as phone:

                async def heard():
                    return json.loads(await phone.recv())

                async def say(ms: int):
                    for frame in frames(voice(ms)):
                        await phone.send(json.dumps(media_in(frame)))

                await phone.send(json.dumps({"event": "connected"}))
                await phone.send(json.dumps(start_in()))
                setup = (await vendor.next())["session"]
                assert "AI assistant" in setup["input"][0]["content"][0]["text"]

                # A long reply arrives in one burst, and the caller talks over it.
                await vendor.send(
                    audio(5000), {"type": "session.output_transcript.delta", "delta": "Namaste"}
                )
                await until(heard, lambda m: m["event"] == "media")
                await say(500)
                await until(heard, lambda m: m["event"] == "clear")
                got = await vendor.next()
                assert got["type"] == "session.input_audio.append"
                assert len(base64.b64decode(got["audio"])) == 160

                # The model looks up a property and gets real data back.
                call = {
                    "type": "function_call",
                    "call_id": "c1",
                    "name": "search_properties",
                    "arguments": '{"city": "Pune"}',
                }
                await vendor.send(
                    {"type": "session.input_transcript.delta", "delta": "Pune mein flat"},
                    nested("created", response={"id": "r1"}),
                    nested("output_item.done", item=call),
                    nested("completed", response={"id": "r1"}),
                )
                got = await until(vendor.next, lambda m: m["type"] == "response.item.create")
                assert json.loads(got["item"]["output"])["results"][0]["city"] == "Pune"
                assert (await vendor.next())["type"] == "response.create"

                await phone.send(json.dumps({"event": "stop", "stop": {"reason": "ended"}}))
                await until(vendor.next, lambda m: m["type"] == "session.close")
                await vendor.send(
                    {"type": "session.closed", "reason": "client", "usage": {"seconds": 9}}
                )
                async with asyncio.timeout(3):
                    while not (files := list(tmp_path.glob("calls/*.json"))):  # noqa: ASYNC110
                        await asyncio.sleep(0.01)
        finally:
            server.should_exit = True
            await serving

    text = files[0].read_text(encoding="utf-8")
    log = json.loads(text)
    assert CALLER not in text
    assert log["end_reason"] == "caller_hangup"
    assert log["usage"] == {"seconds": 9}
    assert [turn["text"] for turn in log["transcript"]] == ["Namaste", "Pune mein flat"]
    assert log["metrics"]["barge_in_stop_ms"]["count"] == 1
    assert 0 <= log["metrics"]["first_audio_ms"] < 2000
    assert (tmp_path / "recordings" / log["recording"]).exists()
