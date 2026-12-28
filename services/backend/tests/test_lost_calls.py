# ruff: noqa: F811 (imported fixtures are named again as arguments)
"""Calls in progress: the CRM's live list, and closing those whose gateway was lost."""

import asyncio
import json
import secrets
import wave
from datetime import UTC, datetime, timedelta

import pytest
from callback_helpers import add_form, approve, attempts, enable, enquire, stored
from conftest import APP_URL
from fakes import rows, settings, start_in

from app import worker
from app.domain import callbacks, calls, leads
from app.domain.common import Actor
from app.voice import call_store, exotel
from tests.test_api_crm import (  # noqa: F401 (fixtures)
    app,
    make_client,
    make_side,
    side,
)

# A Monday, 11:00 in India. The sweep works across organisations: on a clock this early it closes
# only calls made here. Later than 2002, so that the callback tests do not clear these rows.
PAST = datetime(2003, 3, 3, 5, 30, tzinfo=UTC)
# Far ahead, so that the sweep tests never close the calls of the live list.
FUTURE = datetime(2041, 3, 4, 5, 30, tzinfo=UTC)


async def start(db, org, started_at, provider="exotel", lead_name=None, ended=False):
    async with db.tenant(org.id) as connection:
        lead_id = None
        if lead_name is not None:
            phone = "+9198" + "".join(secrets.choice("0123456789") for _ in range(8))
            lead, _ = await leads.open_lead(
                connection, org.id, Actor("ai"), phone, "inbound_call", name=lead_name or None
            )
            lead_id = lead.id
        call = await calls.start_call(
            connection,
            org.id,
            provider,
            secrets.token_hex(12),
            "inbound",
            "fake",
            "m",
            lead_id=lead_id,
            started_at=started_at,
        )
        if ended:
            await calls.finish_call(
                connection, org.id, call.id, "completed", "hangup", started_at, None, None, []
            )
    return call.id


async def row(owner, call_id):
    (found,) = await rows(owner, "SELECT * FROM calls WHERE id = :c", c=call_id)
    return found


def sweeper(db, tmp_path, now=PAST):
    return worker.LostCalls(db, 900, str(tmp_path), now=lambda: now)


def write_wav(path, frames=800):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(bytes(frames * 4))


# The live list.


async def test_live_calls(app, side, db, make_org, owner):
    app.state.clock = lambda: FUTURE
    other = await make_org()
    minutes = timedelta(minutes=1)
    known = await start(db, side.org, FUTURE - 3 * minutes, lead_name="Meera")
    hidden = await start(db, side.org, FUTURE - 2 * minutes, "browser")
    unnamed = await start(db, side.org, FUTURE - minutes, "dev", lead_name="")
    await start(db, side.org, FUTURE - 16 * minutes)
    await start(db, side.org, FUTURE - minutes, ended=True)
    await start(db, other, FUTURE - minutes)
    for client in (side.admin, side.sales):
        response = await client.get("/api/calls/live")
        assert response.status_code == 200
        items = response.json()["items"]
        assert [i["id"] for i in items] == [str(known), str(hidden), str(unnamed)]
    assert set(items[0]) == {"id", "lead_id", "lead_name", "direction", "is_test", "started_at"}
    assert [(i["lead_name"], i["is_test"]) for i in items] == [
        ("Meera", False),
        (None, True),
        (None, True),
    ]
    assert items[0]["lead_id"] and items[1]["lead_id"] is None
    assert items[0]["started_at"].endswith("+05:30")
    assert "+9198" not in response.text

    listed = (await side.admin.get("/api/calls")).json()["items"]
    flags = {i["id"]: i["is_test"] for i in listed}
    assert (flags[str(known)], flags[str(hidden)], flags[str(unnamed)]) == (False, True, True)
    single = (await side.admin.get(f"/api/calls/{hidden}")).json()
    assert single["is_test"] is True
    detail = (await side.admin.get(f"/api/leads/{items[2]['lead_id']}")).json()
    assert [c["is_test"] for c in detail["calls"]] == [True]


async def test_live_calls_are_at_most_twenty(app, side, db):
    app.state.clock = lambda: FUTURE
    made = [await start(db, side.org, FUTURE - timedelta(seconds=60 - n)) for n in range(22)]
    items = (await side.admin.get("/api/calls/live")).json()["items"]
    assert [i["id"] for i in items] == [str(c) for c in made[:20]]


# The sweep.


async def test_stale_calls_are_closed_and_young_ones_left(db, make_org, owner, tmp_path):
    org = await make_org()
    old = PAST - timedelta(minutes=21)
    recorded = await start(db, org, old, lead_name="Asha")
    cut_off = await start(db, org, old)
    young = await start(db, org, PAST - timedelta(minutes=19))
    finished = await start(db, org, old, ended=True)
    write_wav(tmp_path / f"recordings/{org.id}/{recorded}.wav")
    half = tmp_path / f"recordings/{org.id}/{cut_off}.wav"
    write_wav(half)
    half.write_bytes(half.read_bytes()[:200])

    await sweeper(db, tmp_path).run_once()

    closed = await row(owner, recorded)
    assert (closed.status, closed.end_reason) == ("failed", "lost")
    assert closed.ended_at == old + timedelta(minutes=15)
    assert closed.recording_path == f"recordings/{org.id}/{recorded}.wav"
    assert (await row(owner, cut_off)).recording_path is None
    assert (await row(owner, cut_off)).end_reason == "lost"
    assert (await row(owner, young)).status == "in_progress"
    assert (await row(owner, finished)).end_reason == "hangup"
    ((status,),) = await rows(
        owner, "SELECT status FROM call_summaries WHERE call_id = :c", c=recorded
    )
    assert status == "skipped"

    # A gateway that was alive after all saves late: nothing changes.
    opened = call_store.OpenedCall(org.id, recorded, None, None, None)
    await call_store.save_call(db, opened, "caller_hangup", {}, None, [("caller", "hello", 0)])
    after = await row(owner, recorded)
    assert (after.status, after.end_reason, after.ended_at) == (
        "failed",
        "lost",
        closed.ended_at,
    )
    assert await rows(owner, "SELECT 1 FROM transcript_turns WHERE call_id = :c", c=recorded) == []
    # Tidy: the young call would be stale to a later clock.
    await sweeper(db, tmp_path, PAST + timedelta(hours=1)).run_once()


async def test_one_failing_call_does_not_block_the_others(
    db, make_org, owner, tmp_path, monkeypatch, caplog
):
    org = await make_org()
    old = PAST - timedelta(minutes=30)
    bad = await start(db, org, old)
    good = await start(db, org, old + timedelta(minutes=1))
    finish = calls.finish_call

    async def failing(connection, org_id, call_id, *args, **kwargs):
        if call_id == bad:
            raise RuntimeError("secret values")
        return await finish(connection, org_id, call_id, *args, **kwargs)

    monkeypatch.setattr(calls, "finish_call", failing)
    await sweeper(db, tmp_path).run_once()
    assert (await row(owner, good)).end_reason == "lost"
    assert (await row(owner, bad)).status == "in_progress"
    assert str(bad) in caplog.text and "secret values" not in caplog.text
    monkeypatch.undo()
    await sweeper(db, tmp_path).run_once()
    assert (await row(owner, bad)).end_reason == "lost"


async def test_a_lost_callback_call_is_tried_again_later(db, make_org, owner, tmp_path):
    org = await make_org()
    live = callbacks.CallbackConfig("live")
    await enable(owner, org)
    await approve(owner, org, end=2000)
    _, form_id = await add_form(owner, org)
    await enquire(db, org, form_id, now=PAST)
    (callback,) = await stored(owner, org)
    async with db.tenant(org.id) as connection:
        dial = await callbacks.start_attempt(connection, org.id, callback.id, live, PAST)
    message = start_in(call_sid=f"CA{secrets.token_hex(8)}")
    opened = await call_store.open_callback_call(
        db,
        exotel.parse_message(json.dumps(message)),
        token=dial.token,
        telephony_provider="exotel",
        voice_provider="fake",
        voice_model="m",
        now=PAST,
    )
    await sweeper(db, tmp_path, PAST + timedelta(minutes=21)).run_once()

    assert (await row(owner, opened.call_id)).end_reason == "lost"
    (attempt,) = await attempts(owner, org)
    assert attempt.status == "completed"
    (callback,) = await stored(owner, org)
    assert callback.status == "queued"
    assert callback.next_attempt_at == PAST + timedelta(minutes=15, hours=1)
    await rows(owner, "UPDATE callbacks SET status = 'cancelled' WHERE org_id = :o", o=org.id)


async def test_the_loop_waits_a_minute_and_backs_off_on_an_outage(db, tmp_path, monkeypatch):
    waits = []
    outcomes = [OSError(), OSError(), 0, 0]

    async def wait(seconds):
        waits.append(seconds)
        if not outcomes:
            raise asyncio.CancelledError

    loop = worker.LostCalls(db, 900, str(tmp_path), wait=wait)

    async def run_once():
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(loop, "run_once", run_once)
    with pytest.raises(asyncio.CancelledError):
        await loop.run()
    assert waits == [1.0, 2.0, 60.0, 60.0]


async def test_the_worker_looks_for_lost_calls_with_callbacks_off(tmp_path, monkeypatch):
    started = []

    async def run(self):
        started.append(type(self).__name__)

    for kind in (worker.Worker, worker.LostCalls, worker.CallbackWorker):
        monkeypatch.setattr(kind, "run", run)
    await worker._serve(settings(tmp_path, outbound_mode="off"), APP_URL, "sk-test")
    # CallbackWorker runs too: with calls off it only hands AI follow-ups back to people.
    assert sorted(started) == ["CallbackWorker", "LostCalls", "Worker"]
