"""A whole call over real sockets: Exotel client -> gateway -> GPT-Live adapter -> fake vendor,
with a real database behind the tools."""

import asyncio
import base64
import json
import secrets
import wave
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import uvicorn
from fakes import add_property, frames, media_in, rows, settings, silence, start_in, voice
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from app.domain import calls
from app.gateway import create_app
from app.voice.providers.gpt_live import GptLiveProvider
from tests.fake_vendor import FakeVendor


def number() -> str:
    return "+9198" + "".join(secrets.choice("0123456789") for _ in range(8))


@asynccontextmanager
async def running(tmp_path, db, vendor):
    """The gateway on a real port. Yields the websocket URL and the auth header."""
    config = settings(tmp_path, exotel_ws_user="u", exotel_ws_password="p")

    def provider(_):
        return GptLiveProvider(
            "sk-test",
            model="gpt-live-1.2",
            voice="nira",
            speech_eagerness="low",
            backend_model="gpt-6-luna",
            url=vendor.url,
        )

    app = create_app(config, provider, database=db)
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
    serving = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    auth = {"Authorization": "Basic " + base64.b64encode(b"u:p").decode()}
    try:
        yield f"ws://127.0.0.1:{port}/ws/telephony/exotel", auth
    finally:
        server.should_exit = True
        await serving


class Model:
    """The fake vendor's side of one session."""

    def __init__(self, vendor: FakeVendor) -> None:
        self.vendor = vendor
        self.turn = 0

    async def tool(self, name: str, /, **arguments) -> dict:
        self.turn += 1
        response = {"id": f"r{self.turn}"}
        call = {
            "type": "function_call",
            "call_id": f"c{self.turn}",
            "name": name,
            "arguments": json.dumps(arguments),
        }
        await self.vendor.send(
            *(
                {"type": "response.event", "delegation_id": "d1", "event": event}
                for event in (
                    {"type": "response.created", "response": response},
                    {"type": "response.output_item.done", "item": call},
                    {"type": "response.completed", "response": response},
                )
            )
        )
        async with asyncio.timeout(5):
            while (got := await self.vendor.next())["type"] != "response.item.create":
                pass
            assert (await self.vendor.next())["type"] == "response.create"
        return json.loads(got["item"]["output"])

    async def say(self, speaker: str, text: str) -> None:
        direction = "input" if speaker == "caller" else "output"
        await self.vendor.send({"type": f"session.{direction}_transcript.delta", "delta": text})


@asynccontextmanager
async def phone_call(url, auth, vendor, line, caller):
    """Dial, and hang up on leaving, letting the vendor confirm the close."""
    async with connect(url, additional_headers=auth) as phone:
        start = start_in(caller=caller, called=line, call_sid=secrets.token_hex(12))
        await phone.send(json.dumps(start))
        setup = (await vendor.next())["session"]
        await phone.send(json.dumps(media_in(silence(20))))
        yield phone, setup
        await phone.send(json.dumps({"event": "stop", "stop": {"reason": "ended"}}))
        async with asyncio.timeout(5):
            while (await vendor.next())["type"] != "session.close":
                pass
        await vendor.send({"type": "session.closed", "reason": "client", "usage": {"seconds": 9}})


async def finished_call(owner, org):
    async with asyncio.timeout(5):
        while True:
            found = await rows(
                owner,
                "SELECT * FROM calls WHERE org_id = :o AND status <> 'in_progress'",
                o=org.id,
            )
            if found:
                [call] = found
                return call
            await asyncio.sleep(0.02)


def tomorrow() -> str:
    return (datetime.now(ZoneInfo("Asia/Kolkata")) + timedelta(days=1)).date().isoformat()


async def speak(line) -> None:
    for frame in frames(silence(400) + voice(300) + silence(400)):
        await line.send(json.dumps(media_in(frame)))
    await asyncio.sleep(0.1)


async def qualify_and_book(line, model: Model, **extra) -> dict:
    saved = await model.tool(
        "save_caller_details",
        name="Ravi",
        city="Pune",
        bhk=2,
        budget_max_inr=9_500_000,
        **extra,
    )
    assert saved["not_changed"] == []
    found = await model.tool("search_properties", city="Pune", bhk=2)
    ref = found["results"][0]["property_id"]
    slots = await model.tool("find_visit_slots", property_id=ref, day=tomorrow())
    visit = {"property_id": ref, "starts_at": slots["slots"][0]["starts_at"]}
    asked = await model.tool("book_visit", **visit, caller_confirmed=True)
    assert asked["booked"] is False and asked["read_back"]
    await speak(line)  # the caller says yes
    booked = await model.tool("book_visit", **visit, caller_confirmed=True)
    assert booked["booked"] is True
    return booked


async def test_a_call_that_books_a_visit_is_stored_whole(db, make_org, owner, tmp_path, caplog):
    caplog.set_level("INFO")
    org = await make_org()
    await add_property(owner, org)
    caller = number()
    async with FakeVendor({"type": "session.started"}) as vendor:
        async with running(tmp_path, db, vendor) as (url, auth):
            async with phone_call(url, auth, vendor, org.phone_line, caller) as (phone, setup):
                assert "book_visit" in json.dumps(setup)
                assert "this call is recorded" in json.dumps(setup)
                model = Model(vendor)
                await model.say("agent", "Namaste")
                await speak(phone)
                await model.say("caller", "Pune mein 2 BHK chahiye")
                booked = await qualify_and_book(phone, model)
                await model.say("agent", f"Booked, {booked['reference']}")
            call = await finished_call(owner, org)

    assert (call.status, call.end_reason) == ("completed", "caller_hangup")
    assert call.telephony_provider == "exotel" and call.voice_model == "gpt-live-1.2"
    assert call.usage == {"seconds": 9}
    assert {"errors", "interruptions_at_s", "tool_ms"} <= set(call.metrics)
    with wave.open(str(tmp_path / call.recording_path)) as recording:
        assert recording.getnchannels() == 2
    [lead] = await rows(owner, "SELECT * FROM leads WHERE org_id = :o", o=org.id)
    assert lead.id == call.lead_id and lead.status == "visit_scheduled"
    history = await rows(
        owner,
        "SELECT data FROM activities WHERE lead_id = :l AND kind = 'requirements_updated'",
        l=lead.id,
    )
    assert [a.data["new"]["status"] for a in history] == ["qualified"]
    [visit] = await rows(owner, "SELECT * FROM visits WHERE org_id = :o", o=org.id)
    assert (visit.call_id, visit.lead_id) == (call.id, lead.id)
    assert visit.reference == booked["reference"]
    turns = await rows(
        owner,
        "SELECT speaker, text, start_ms FROM transcript_turns WHERE call_id = :c ORDER BY seq",
        c=call.id,
    )
    assert [t.speaker for t in turns] == ["agent", "caller", "agent"]
    assert all(t.start_ms is not None and t.start_ms >= 0 for t in turns)
    ran = await rows(owner, "SELECT name FROM tool_invocations WHERE call_id = :c", c=call.id)
    assert sorted(r.name for r in ran) == [
        "book_visit",
        "book_visit",
        "find_visit_slots",
        "save_caller_details",
        "search_properties",
    ]
    assert not list(tmp_path.glob("calls/*.json"))
    logged = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("app."))
    for secret in (caller[3:], org.phone_line[3:], "Ravi", "chahiye"):
        assert secret not in logged


async def test_a_withheld_number_books_after_giving_a_phone(db, make_org, owner, tmp_path):
    org = await make_org()
    await add_property(owner, org)
    phone = number()
    async with FakeVendor({"type": "session.started"}) as vendor:
        async with running(tmp_path, db, vendor) as (url, auth):
            async with phone_call(url, auth, vendor, org.phone_line, "") as (line, _):
                model = Model(vendor)
                early = await model.tool("request_human", reason="x")
                assert early["code"] == "phone_needed"
                await qualify_and_book(line, model, phone=phone)
            call = await finished_call(owner, org)
    [customer] = await rows(owner, "SELECT * FROM customers WHERE org_id = :o", o=org.id)
    assert (customer.phone_e164, customer.name) == (phone, "Ravi")
    assert call.customer_id == customer.id and call.lead_id is not None
    assert len(await rows(owner, "SELECT 1 FROM visits WHERE org_id = :o", o=org.id)) == 1


async def test_two_organisations_stay_apart(db, make_org, owner, tmp_path):
    first, second = await make_org(), await make_org()
    await add_property(owner, first, "ONE", name="First Towers")
    await add_property(owner, second, "TWO", name="Second Towers")
    caller = number()  # the same person rings both
    for org, ref, other in ((first, "ONE", "TWO"), (second, "TWO", "ONE")):
        async with FakeVendor({"type": "session.started"}) as vendor:
            async with running(tmp_path, db, vendor) as (url, auth):
                async with phone_call(url, auth, vendor, org.phone_line, caller) as (phone, setup):
                    assert "instructions): nothing" in json.dumps(setup)
                    model = Model(vendor)
                    await model.tool("save_caller_details", city=f"City {ref}")
                    found = await model.tool("search_properties")
                    assert [r["property_id"] for r in found["results"]] == [ref]
                    missing = await model.tool("get_property_details", property_id=other)
                    assert missing["code"] == "not_found"
                await finished_call(owner, org)
    for org, ref in ((first, "ONE"), (second, "TWO")):
        [lead] = await rows(owner, "SELECT city FROM leads WHERE org_id = :o", o=org.id)
        assert lead.city == f"City {ref}"


async def test_an_unknown_line_never_reaches_the_vendor(db, tmp_path):
    async with FakeVendor({"type": "session.started"}) as vendor:
        async with running(tmp_path, db, vendor) as (url, auth):
            async with connect(url, additional_headers=auth) as phone:
                await phone.send(json.dumps(start_in(called="+918022223333")))
                try:
                    await asyncio.wait_for(phone.recv(), 3)
                except ConnectionClosed as exc:
                    assert (exc.rcvd.code, exc.rcvd.reason) == (1008, "unknown line")
                else:
                    raise AssertionError("the call was not refused")
        assert vendor.path == "" and vendor.received.empty()


async def test_the_transcript_goes_to_a_redacted_file_if_the_database_fails(
    db, make_org, owner, tmp_path, caplog, monkeypatch
):
    org = await make_org()

    async def broken(*args, **kwargs):
        raise OSError("postgresql://secret")

    monkeypatch.setattr(calls, "finish_call", broken)
    async with FakeVendor({"type": "session.started"}) as vendor:
        async with running(tmp_path, db, vendor) as (url, auth):
            async with phone_call(url, auth, vendor, org.phone_line, number()):
                await Model(vendor).say("caller", "mera number 98123 45678")
            async with asyncio.timeout(8):
                while not (files := list(tmp_path.glob("calls/*.json"))):  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
                await asyncio.sleep(0.05)
    log = json.loads(files[0].read_text(encoding="utf-8"))
    assert log["transcript"] == [{"speaker": "caller", "text": "mera number ******5678"}]
    assert log["end_reason"] == "caller_hangup"
    assert (tmp_path / log["recording"]).exists() and log["recording"].startswith("recordings/")
    assert "could not save to the database (OSError)" in caplog.text
    assert "secret" not in caplog.text
