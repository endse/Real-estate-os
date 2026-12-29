"""Call setup and completion, against a real database."""

import logging
import secrets
import wave
from datetime import UTC, datetime

import pytest
from fakes import CALLER, FakeProvider, rows, settings, start_in, start_message
from test_gateway import CREDS, PATH, basic, websocket

from app.domain import calls, leads
from app.domain.common import Actor
from app.domain.phones import normalize_phone
from app.gateway import create_app
from app.voice import call_store, exotel
from app.voice.call_log import Recorder
from app.voice.providers import base

NOW = datetime(2030, 1, 7, 5, 30, tzinfo=UTC)


def start(org, caller=CALLER, call_sid=None) -> exotel.Start:
    base = start_message(caller)
    return exotel.Start(
        base.stream_sid,
        call_sid or secrets.token_hex(12),
        base.account_sid,
        8000,
        caller,
        org.phone_line,
    )


async def open_call(db, begin):
    return await call_store.open_call(
        db, begin, telephony_provider="exotel", voice_provider="fake", voice_model="m", now=NOW
    )


async def stored_call(db, org, call_id):
    async with db.tenant(org.id) as connection:
        return await calls.get_call(connection, org.id, call_id)


@pytest.mark.parametrize(
    "raw,line",
    [
        ("08047111222", "+918047111222"),
        ("+918047111222", "+918047111222"),
        ("8000000000", "+918000000000"),
        ("+14155552671", None),
        ("12", None),
        ("sip:abc", None),
        (None, None),
    ],
)
def test_the_dialled_line_accepts_any_possible_indian_number(raw, line):
    assert call_store.dialled_line(raw) == line


def test_the_development_line_is_usable(tmp_path):
    config = settings(tmp_path)
    assert call_store.dialled_line(config.dev_line) == config.dev_line


async def test_a_caller_becomes_a_lead_and_known_has_only_what_may_be_said(db, make_org, owner):
    org = await make_org()
    first = await open_call(db, start(org))
    assert first.lead_id == first.caller_lead_id and first.context.known == {}
    assert first.context.org_name.startswith("Org ") and first.context.agent_name == "Nira"
    assert first.context.now.hour == 11  # IST
    async with db.tenant(org.id) as connection:
        await leads.set_name(connection, org.id, first.lead_id, Actor("user"), "Meera")
        await leads.update_requirements(
            connection,
            org.id,
            first.lead_id,
            Actor("user"),
            leads.Requirements(city="Pune", notes="do not tell"),
        )
    second = await open_call(db, start(org))
    assert second.lead_id == first.lead_id
    assert second.context.known == {"name": "Meera", "city": "Pune"}
    stored = await rows(owner, "SELECT lead_id FROM calls WHERE org_id = :o", o=org.id)
    assert [c.lead_id for c in stored] == [first.lead_id] * 2


async def test_returning_caller_gets_cities_visits_and_last_summary(db, make_org, owner):
    from datetime import timedelta

    from fakes import add_property

    org = await make_org()
    await add_property(owner, org, "GA-1", city="Pune")
    await add_property(owner, org, "NOI-1", city="Noida")
    await add_property(owner, org, "SOLD-1", city="Mumbai", available=False)
    first = await open_call(db, start(org))
    await call_store.save_call(db, first, "caller_hangup", {}, None, [("caller", "hi", 1)])
    await rows(
        owner,
        "UPDATE call_summaries SET status = 'done', summary = 'Asked for 2 BHK in Noida.',"
        " next_step = 'Share options' WHERE call_id = :c",
        c=first.call_id,
    )
    await rows(
        owner,
        "INSERT INTO visits (org_id, lead_id, property_id, assigned_user_id, starts_at,"
        " ends_at, status, reference, idempotency_key)"
        " SELECT :o, :l, id, :u, :s, :e, 'booked', 'V-7777', 'k-1'"
        " FROM properties WHERE org_id = :o AND external_ref = 'GA-1'",
        o=org.id,
        l=first.lead_id,
        u=org.sales_id,
        s=NOW + timedelta(days=1),
        e=NOW + timedelta(days=1, hours=1),
    )
    second = await open_call(db, start(org))
    assert second.context.available_cities == ("Noida", "Pune")
    assert second.context.visits == [
        {"property": "Green Acres", "time": "Tuesday 8 January, 11 AM", "reference": "V-7777"}
    ]
    assert second.context.last_summary == "Asked for 2 BHK in Noida. Next step: Share options"


async def test_enquiry_callback_loads_enquiry_message(db, make_org, owner):
    from callback_helpers import (
        LIVE,
        FakeDialler,
        add_form,
        approve,
        clear_leftovers,
        enable,
        enquire,
    )
    from callback_helpers import NOW as CB_NOW

    from app.worker import CallbackWorker

    await clear_leftovers(owner)
    org = await make_org()
    await enable(owner, org)
    await approve(owner, org)
    _, form_id = await add_form(owner, org)
    await enquire(db, org, form_id, CALLER, message="Need 3 BHK near metro", now=CB_NOW)
    dialler = FakeDialler()
    work = CallbackWorker(db, dialler, LIVE, 900, now=lambda: CB_NOW)
    assert await work.dial_once()
    ((_, _, token),) = dialler.placed
    opened = await call_store.open_callback_call(
        db,
        start(org),
        token=token,
        telephony_provider="exotel",
        voice_provider="fake",
        voice_model="m",
        now=CB_NOW,
    )
    assert opened.context.outbound is True
    assert opened.context.enquiry_message == "Need 3 BHK near metro"


@pytest.mark.parametrize("caller", ["", "Anonymous", "+911"])
async def test_a_withheld_caller_has_no_lead(db, make_org, owner, caller):
    org = await make_org()
    opened = await open_call(db, start(org, caller))
    assert opened.lead_id is None and opened.context.known == {}
    assert not await rows(owner, "SELECT 1 FROM leads WHERE org_id = :o", o=org.id)


async def test_an_ended_call_is_not_reopened(db, make_org, owner):
    org = await make_org()
    opened = await open_call(db, start(org, "", "sid-" + org.slug))
    await call_store.save_call(db, opened, "caller_hangup", {}, None, [])
    with pytest.raises(call_store.CallAlreadyEnded):
        await open_call(db, start(org, CALLER, "sid-" + org.slug))
    assert not await rows(owner, "SELECT 1 FROM leads WHERE org_id = :o", o=org.id)


@pytest.mark.parametrize(
    "reason,status",
    [("agent_ended", "completed"), ("connect_failed", "failed"), ("provider_error", "failed")],
)
async def test_a_finished_call_is_stored(db, make_org, reason, status):
    org = await make_org()
    opened = await open_call(db, start(org))
    turns = [("agent", "Namaste", 0), ("caller", "mera number 98123 45678", 900)]
    await call_store.save_call(db, opened, reason, {"errors": []}, {"tokens": 1}, turns)
    call = await stored_call(db, org, opened.call_id)
    assert (call.status, call.end_reason, call.usage) == (status, reason, {"tokens": 1})
    assert [(t.speaker, t.text, t.start_ms) for t in call.transcript] == turns
    assert call.recording_path is None


@pytest.mark.parametrize("failures", [2, 3])
async def test_saving_is_tried_three_times(db, make_org, monkeypatch, failures):
    org = await make_org()
    opened = await open_call(db, start(org))
    real, tried = calls.finish_call, []

    async def flaky(*args, **kwargs):
        tried.append(1)
        if len(tried) <= failures:
            raise OSError("gone")
        return await real(*args, **kwargs)

    monkeypatch.setattr(calls, "finish_call", flaky)
    monkeypatch.setattr(call_store, "RETRY_DELAY_S", 0)
    save = call_store.save_call(db, opened, "caller_hangup", {}, None, [])
    if failures == 3:
        with pytest.raises(OSError):
            await save
    else:
        await save
    assert len(tried) == 3


def gateway(tmp_path, database=None, provider=None, **overrides):
    provider = provider or FakeProvider(connect_error=OSError("no"))
    return create_app(
        settings(tmp_path, **CREDS, **overrides), lambda _: provider, database=database
    )


async def dial(app, path=PATH, query="", **start_args):
    start_args.setdefault("call_sid", secrets.token_hex(12))
    headers = basic() if path == PATH else None
    return await websocket(app, path, headers, query, messages=[start_in(**start_args)])


async def test_an_unknown_line_is_refused_without_a_vendor(db, tmp_path, caplog):
    provider = FakeProvider()
    sent = await dial(gateway(tmp_path, db, provider), called="+918011112222")
    assert sent[-1] == {"type": "websocket.close", "code": 1008, "reason": "unknown line"}
    assert provider.config is None and not provider.closed
    assert "******2222" in caplog.text and "8011112222" not in caplog.text


async def test_a_call_that_already_ended_is_refused(db, make_org, tmp_path):
    org = await make_org()
    app = gateway(tmp_path, db)
    sid = secrets.token_hex(12)
    first = await dial(app, called=org.phone_line, call_sid=sid)
    assert first[-1]["reason"] == "connect_failed"
    again = await dial(app, called=org.phone_line, call_sid=sid)
    assert (again[-1]["code"], again[-1]["reason"]) == (1008, "call already ended")


async def test_a_setup_failure_closes_the_call(db, tmp_path, caplog, monkeypatch):
    async def broken(*args, **kwargs):
        raise OSError("postgresql://secret")

    monkeypatch.setattr(call_store, "open_call", broken)
    sent = await dial(gateway(tmp_path, db))
    assert sent[-1]["code"] == 1011
    assert "OSError" in caplog.text and "secret" not in caplog.text


async def only_call(db, owner, org):
    [row] = await rows(owner, "SELECT id FROM calls WHERE org_id = :o", o=org.id)
    return await stored_call(db, org, row.id)


class Talking(FakeProvider):
    """Says one thing, then the vendor ends the session."""

    async def connect(self, config):
        await super().connect(config)
        self.emit(base.Transcript("agent", "Namaste"))
        self.emit(base.Closed("done"))


async def test_a_call_ends_with_its_recording_and_transcript(db, make_org, owner, tmp_path):
    org = await make_org()
    provider = Talking()
    await dial(gateway(tmp_path, db, provider), called=org.phone_line)
    call = await only_call(db, owner, org)
    assert call.recording_path == f"recordings/{org.id}/{call.id}.wav"
    with wave.open(str(tmp_path / call.recording_path)) as recording:
        assert (recording.getnchannels(), recording.getframerate()) == (2, 8000)
    assert [t.text for t in call.transcript] == ["Namaste"]
    assert provider.config.greeting_instruction.endswith("that this call is recorded.")


async def test_a_recording_that_cannot_be_written_still_saves_the_call(
    db, make_org, owner, tmp_path, caplog, monkeypatch
):
    def full(self, path):
        raise OSError("secret path")

    monkeypatch.setattr(Recorder, "write", full)
    org = await make_org()
    await dial(gateway(tmp_path, db, Talking()), called=org.phone_line)
    call = await only_call(db, owner, org)
    assert call.recording_path is None and call.status == "completed"
    assert [t.text for t in call.transcript] == ["Namaste"]
    assert "could not write the recording (OSError)" in caplog.text
    assert "secret" not in caplog.text


async def test_each_browser_call_is_a_new_caller_unless_one_is_set(db, make_org, owner, tmp_path):
    org = await make_org()
    app = gateway(tmp_path, db, dev_client=True, dev_line=org.phone_line)
    for _ in range(3):
        await dial(app, "/dev/ws", f"token={app.state.dev_token}", caller="", called="")
    numbers = [
        r[0]
        for r in await rows(owner, "SELECT phone_e164 FROM customers WHERE org_id = :o", o=org.id)
    ]
    assert len(set(numbers)) == 3
    assert [normalize_phone(number) for number in numbers] == numbers


async def test_browser_calls_use_the_development_numbers(db, make_org, owner, tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="app")
    org = await make_org()
    app = gateway(
        tmp_path, db, dev_client=True, dev_line=org.phone_line, dev_caller="+919800000000"
    )
    query = f"token={app.state.dev_token}"
    for _ in range(2):  # the same ids from the browser are still two calls
        await dial(app, "/dev/ws", query, caller="", called="", call_sid="CA1")
    stored = await rows(
        owner,
        "SELECT c.telephony_provider, c.status, u.phone_e164 FROM calls c"
        " JOIN customers u ON u.id = c.customer_id WHERE c.org_id = :o",
        o=org.id,
    )
    assert [tuple(r) for r in stored] == [("dev", "failed", "+919800000000")] * 2
    assert len(list(tmp_path.glob(f"recordings/{org.id}/*.wav"))) == 2
    assert not list(tmp_path.glob("calls/*.json"))
    assert "9800000000" not in caplog.text


async def lifespan(app):
    async with app.router.lifespan_context(app):
        pass


async def test_only_a_database_the_app_made_is_disposed(db, tmp_path, monkeypatch):
    disposed = []

    async def dispose(self):
        disposed.append(self)

    monkeypatch.setattr(type(db), "dispose", dispose)
    await lifespan(gateway(tmp_path, db))
    await lifespan(gateway(tmp_path))
    assert disposed == []
    url = "postgresql+asyncpg://nobody:x@127.0.0.1:1/none"  # never connected to
    await lifespan(gateway(tmp_path, database_url=url))
    assert len(disposed) == 1
    monkeypatch.undo()
