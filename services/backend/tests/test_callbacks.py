"""Enquiry callbacks against a real database: the check, the worker, the token and the call."""

import asyncio
import logging
import secrets
from dataclasses import replace
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from callback_helpers import (
    CALLER_ID,
    LIVE,
    NOW,
    Clock,
    FakeDialler,
    add_form,
    approve,
    attempts,
    clear_leftovers,
    enable,
    enquire,
    followups,
    stored,
)
from fakes import FakeProvider, rows, settings, start_in
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from test_gateway import CREDS, PATH, basic, get, websocket

from app.domain import callbacks, leads
from app.domain.callback_settings import OrgSettings
from app.domain.common import Actor, DomainError
from app.gateway import _HIDE_TOKENS, create_app
from app.tools.call_tools import CallTools
from app.voice import call_store, exotel
from app.worker import CallbackWorker

IST = ZoneInfo("Asia/Kolkata")
DEV = callbacks.CallbackConfig("dev")


@pytest.fixture(autouse=True)
async def no_leftovers(owner):
    await clear_leftovers(owner)


@pytest.fixture
async def ready(make_org, owner):
    """An organisation that is allowed to call, and its form."""
    org = await make_org()
    await enable(owner, org)
    await approve(owner, org)
    _, form_id = await add_form(owner, org)
    return org, form_id


def worker(db, dialler, clock, config=LIVE) -> CallbackWorker:
    return CallbackWorker(db, dialler, config, 900, now=clock)


async def drain(step) -> None:
    for _ in range(50):
        if not await step():
            return
    raise AssertionError("still busy")


# ---- the decision ----


def at(hour: int, minute: int = 0, day: int = 5) -> datetime:
    return datetime(2001, 3, day, hour, minute, tzinfo=IST)


def facts(**changes) -> callbacks.Facts:
    base = callbacks.Facts(
        mode="live",
        test_numbers=frozenset(),
        settings=OrgSettings(enabled=True, caller_id=CALLER_ID),
        zone=IST,
        approved=True,
        consented_at=at(10),
        opted_out=False,
        phone="+919812345678",
        lead_status="new",
        spoken_since=False,
        callback_attempts=0,
        customer_attempts=0,
        active_attempts=0,
        on_call=False,
    )
    return replace(base, **changes)


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"mode": "off"}, "mode_off"),
        ({"mode": "off", "approved": False, "opted_out": True}, "mode_off"),
        ({"settings": OrgSettings(enabled=False, caller_id=CALLER_ID)}, "not_enabled"),
        ({"settings": OrgSettings(enabled=True, caller_id=None)}, "not_enabled"),
        ({"approved": False}, "no_approval"),
        ({"consented_at": None}, "no_consent"),
        ({"opted_out": True}, "do_not_contact"),
        ({"mode": "test"}, "not_test_number"),
        ({"mode": "test", "test_numbers": frozenset({"+919800000000"})}, "not_test_number"),
        ({"phone": "+14155552671"}, "foreign_number"),
        ({"phone": "+911800123456"}, "foreign_number"),  # toll free
        ({"consented_at": at(11) - timedelta(days=7)}, "consent_expired"),
        ({"lead_status": "converted"}, "lead_closed"),
        ({"lead_status": "lost"}, "lead_closed"),
        ({"lead_status": "do_not_contact"}, "lead_closed"),
        ({"spoken_since": True}, "already_spoken"),
        ({"callback_attempts": 3}, "attempts_used"),
        ({"customer_attempts": 3}, "attempts_used"),
    ],
)
def test_each_block_reason(changes, reason):
    decision = callbacks.decide(facts(**changes), at(11))
    assert (decision.action, decision.reason) == ("block", reason)


@pytest.mark.parametrize(
    "now,opens_at",
    [
        (at(9, 59), at(10)),
        (at(10), None),
        (at(18, 59), None),
        (at(19), at(10, day=6)),
        (at(23), at(10, day=6)),
        (at(11, day=11), at(10, day=12)),  # Sunday is closed
    ],
)
def test_calling_hours(now, opens_at):
    decision = callbacks.decide(facts(consented_at=now - timedelta(hours=1)), now)
    if opens_at is None:
        assert decision.action == "call"
    else:
        assert (decision.action, decision.until) == ("wait", opens_at)


def test_consent_that_ends_before_opening_is_expired():
    evening = facts(consented_at=at(19, 30) - timedelta(days=7))  # ends 19:30 on the 5th
    assert callbacks.decide(evening, at(19, 5)).reason == "consent_expired"
    morning = facts(consented_at=at(9, 30) - timedelta(days=7))  # ends before the 10:00 opening
    assert callbacks.decide(morning, at(8)).reason == "consent_expired"
    just_in_time = facts(consented_at=at(10, 1) - timedelta(days=7))
    assert callbacks.decide(just_in_time, at(8)).action == "wait"
    no_days = OrgSettings(enabled=True, caller_id=CALLER_ID, weekdays=())
    assert callbacks.decide(facts(settings=no_days), at(11)).reason == "consent_expired"


def test_a_busy_organisation_waits_fifteen_seconds():
    decision = callbacks.decide(facts(active_attempts=2), at(11))
    assert (decision.action, decision.until) == ("wait", at(11) + timedelta(seconds=15))
    listed = facts(mode="test", test_numbers=frozenset({"+919812345678"}))
    assert callbacks.decide(listed, at(11)).action == "call"


# ---- enquiry to dial ----


async def test_a_good_enquiry_is_dialled_once(db, owner, ready):
    org, form_id = ready
    number = await enquire(db, org, form_id)
    ((row),) = await stored(owner, org)
    assert (row.status, row.next_attempt_at) == ("queued", NOW)
    dialler = FakeDialler()
    await asyncio.gather(
        *(worker(db, dialler, Clock()).dial_once() for _ in range(2)),
    )
    await drain(worker(db, dialler, Clock()).dial_once)
    ((to, caller_id, token),) = dialler.placed
    assert (to, caller_id) == (number, CALLER_ID)
    (attempt,) = await attempts(owner, org)
    assert attempt.status == "dialing" and attempt.provider_call_id.startswith("sid-")
    assert attempt.token_hash == callbacks.token_hash(token)
    assert attempt.token_expires_at == NOW + timedelta(minutes=3)
    assert (await stored(owner, org))[0].status == "dialing"
    assert await followups(owner, org) == []


async def test_two_starts_of_one_callback_make_one_attempt(db, owner, ready):
    org, form_id = ready
    await enquire(db, org, form_id)
    ((row),) = await stored(owner, org)

    async def start():
        async with db.tenant(org.id) as connection:
            return await callbacks.start_attempt(connection, org.id, row.id, LIVE, NOW)

    made = await asyncio.gather(start(), start())
    assert sum(dial is not None for dial in made) == 1
    assert len(await attempts(owner, org)) == 1


@pytest.mark.parametrize(
    "approval",
    [
        None,
        {"end": -1},
        {"start": 1},
        {"caller_id": "+918047000000"},
        {"kind": "dev"},
        {"revoked": True},
    ],
)
async def test_without_a_valid_approval_nothing_is_dialled(db, make_org, owner, approval):
    org = await make_org()
    await enable(owner, org)
    if approval is not None:
        revoked = approval.pop("revoked", False)
        approval_id = await approve(owner, org, **approval)
        if revoked:
            await rows(
                owner,
                "UPDATE callback_approvals SET revoked_at = now() WHERE id = :i",
                i=approval_id,
            )
    _, form_id = await add_form(owner, org)
    await enquire(db, org, form_id)
    dialler = FakeDialler()
    await drain(worker(db, dialler, Clock()).dial_once)
    ((row),) = await stored(owner, org)
    assert (row.status, row.reason, dialler.placed) == ("blocked", "no_approval", [])
    (followup,) = await followups(owner, org)
    assert (followup.kind, followup.status) == ("callback", "open")


async def test_operator_approvals_do_not_count_in_dev(db, owner, ready):
    org, form_id = ready
    await enquire(db, org, form_id, config=DEV)
    assert (await stored(owner, org))[0].reason == "no_approval"


@pytest.mark.parametrize(
    "sql,reason",
    [
        ("UPDATE callback_approvals SET revoked_at = now() WHERE org_id = :o", "no_approval"),
        ("UPDATE callback_settings SET enabled = false WHERE org_id = :o", "not_enabled"),
        ("UPDATE leads SET status = 'lost' WHERE org_id = :o", "lead_closed"),
    ],
)
async def test_the_check_runs_again_before_dialling(db, owner, ready, sql, reason):
    org, form_id = ready
    await enquire(db, org, form_id)
    await rows(owner, sql, o=org.id)
    dialler = FakeDialler()
    await drain(worker(db, dialler, Clock()).dial_once)
    ((row),) = await stored(owner, org)
    assert (row.status, row.reason, dialler.placed) == ("blocked", reason, [])


async def test_a_callback_left_from_an_earlier_mode_is_checked(db, owner, ready):
    org, form_id = ready
    await enquire(db, org, form_id)
    dialler = FakeDialler()
    config = callbacks.CallbackConfig("test")  # an empty list
    await drain(worker(db, dialler, Clock(), config).dial_once)
    assert ((await stored(owner, org))[0].reason, dialler.placed) == ("not_test_number", [])


async def test_outside_hours_it_waits_and_old_consent_is_refused(db, owner, ready):
    org, form_id = ready
    evening = NOW + timedelta(hours=9)  # 20:00
    await enquire(db, org, form_id, now=evening)
    ((row),) = await stored(owner, org)
    assert row.next_attempt_at == NOW + timedelta(hours=23)  # 10:00 tomorrow
    dialler = FakeDialler()
    await drain(worker(db, dialler, Clock(evening)).dial_once)
    assert dialler.placed == []
    await drain(worker(db, dialler, Clock(NOW + timedelta(days=8))).dial_once)
    assert (await stored(owner, org))[0].reason == "consent_expired"


async def test_a_call_in_which_they_spoke_stops_the_callback(db, owner, ready):
    org, form_id = ready
    number = await enquire(db, org, form_id)
    opened = await inbound(db, org, number)
    await call_store.save_call(db, opened, "caller_hangup", {}, None, [("caller", "haan", 1)])
    dialler = FakeDialler()
    await drain(worker(db, dialler, Clock()).dial_once)
    assert ((await stored(owner, org))[0].reason, dialler.placed) == ("already_spoken", [])


async def test_only_so_many_calls_at_once(db, owner, ready):
    org, form_id = ready
    await enable(owner, org, max_concurrent=1)
    for _ in range(2):
        await enquire(db, org, form_id)
    dialler = FakeDialler()
    await drain(worker(db, dialler, Clock()).dial_once)
    assert len(dialler.placed) == 1
    waiting = next(row for row in await stored(owner, org) if row.status == "queued")
    assert waiting.next_attempt_at == NOW + timedelta(seconds=15)


async def test_a_second_enquiry_neither_duplicates_nor_hurries(db, owner, ready):
    org, form_id = ready
    number = await enquire(db, org, form_id)
    await drain(worker(db, FakeDialler("unknown"), Clock()).dial_once)
    later = NOW + timedelta(minutes=1)
    await enquire(db, org, form_id, number, now=later)
    ((row),) = await stored(owner, org)
    assert (row.status, row.next_attempt_at) == ("queued", NOW + timedelta(hours=1))
    newest = await rows(
        owner,
        "SELECT id FROM enquiries WHERE org_id = :o ORDER BY submitted_at DESC",
        o=org.id,
    )
    assert row.enquiry_id == newest[0].id and len(newest) == 2


async def test_the_form_only_fills_blanks(db, owner, ready):
    org, form_id = ready
    number = await enquire(db, org, form_id, city="Pune", bhk=2, budget_max_inr=9_000_000)
    await enquire(db, org, form_id, number, name="Mallory", city="Delhi", bhk=5)
    (lead,) = await rows(
        owner,
        "SELECT l.city, l.bhk, l.budget_max_inr, l.source, l.status, c.name FROM leads l"
        " JOIN customers c ON c.id = l.customer_id WHERE l.org_id = :o",
        o=org.id,
    )
    assert tuple(lead) == ("Pune", 2, 9_000_000, "web", "new", "Meera")


async def test_staff_see_what_the_customer_wrote(db, owner, ready):
    org, form_id = ready
    await enquire(db, org, form_id, message="Garden side only")
    (row,) = await rows(
        owner, "SELECT summary FROM activities WHERE org_id = :o AND kind = 'enquiry'", o=org.id
    )
    assert "Garden side only" in row.summary


async def test_an_opted_out_customer_gets_no_call_and_no_followup(db, owner, ready):
    org, form_id = ready
    number = await enquire(db, org, form_id)
    async with db.tenant(org.id) as connection:
        customer = await leads.get_or_create_customer(connection, org.id, number)
        await leads.mark_do_not_contact(connection, org.id, customer.id, Actor("system"))
    ((row),) = await stored(owner, org)
    assert (row.status, row.reason) == ("cancelled", "do_not_contact")
    await enquire(db, org, form_id, number, now=NOW + timedelta(seconds=1))
    assert [r.status for r in await stored(owner, org)] == ["cancelled", "blocked"]
    assert await followups(owner, org) == []
    dialler = FakeDialler()
    await drain(worker(db, dialler, Clock()).dial_once)
    assert dialler.placed == []


async def test_the_stop_contact_tool_cancels_the_callback(db, owner, ready):
    org, form_id = ready
    number = await enquire(db, org, form_id)
    opened = await inbound(db, org, number)
    tools = CallTools(db, org.id, opened.call_id, opened.lead_id, opened.caller_lead_id)
    assert (await tools.execute("stop_contact", {}, "t1"))["recorded"]
    assert (await stored(owner, org))[0].status == "cancelled"


@pytest.mark.parametrize("first", ["opt_out", "start"])
async def test_an_opt_out_racing_a_start(db, owner, ready, first):
    org, form_id = ready
    number = await enquire(db, org, form_id)
    ((row),) = await stored(owner, org)
    held, release = asyncio.Event(), asyncio.Event()

    async def opt_out(connection):
        customer = await leads.get_or_create_customer(connection, org.id, number)
        await leads.mark_do_not_contact(connection, org.id, customer.id, Actor("system"))

    async def start(connection):
        return await callbacks.start_attempt(connection, org.id, row.id, LIVE, NOW)

    async def run(work, hold):
        async with db.tenant(org.id) as connection:
            result = await work(connection)
            if hold:
                held.set()
                await release.wait()
            return result

    works = (opt_out, start) if first == "opt_out" else (start, opt_out)
    one = asyncio.create_task(run(works[0], True))
    await held.wait()
    two = asyncio.create_task(run(works[1], False))
    done, _ = await asyncio.wait([two], timeout=0.3)
    assert not done  # it waits for the other transaction
    release.set()
    results = await asyncio.gather(one, two)
    made = await attempts(owner, org)
    if first == "opt_out":
        assert results[1] is None and made == []
    else:
        assert results[0] is not None and len(made) == 1
    assert (await stored(owner, org))[0].status == "cancelled"


# ---- outcomes ----


async def test_a_lost_dial_reply_is_not_repeated_at_once_then_retries_run_out(db, owner, ready):
    org, form_id = ready
    await enquire(db, org, form_id)
    dialler, clock = FakeDialler("unknown"), Clock()
    run = worker(db, dialler, clock)
    await drain(run.dial_once)
    ((row),) = await stored(owner, org)
    assert (row.status, row.next_attempt_at) == ("queued", NOW + timedelta(hours=1))
    assert [a.status for a in await attempts(owner, org)] == ["unknown"]
    clock.now = NOW + timedelta(minutes=59)
    await drain(run.dial_once)
    assert len(dialler.placed) == 1
    clock.now = NOW + timedelta(hours=1)
    dialler.outcome = "refused"
    await drain(run.dial_once)
    assert (await stored(owner, org))[0].next_attempt_at == clock.now + timedelta(hours=4)
    clock.now += timedelta(hours=4)
    await drain(run.dial_once)
    ((row),) = await stored(owner, org)
    assert (row.status, row.reason) == ("unreached", "attempts_used")
    assert [a.status for a in await attempts(owner, org)] == ["unknown", "failed", "failed"]
    assert len(dialler.placed) == 3 and len(await followups(owner, org)) == 1


async def dialled(db, ready, dialler=None, config=LIVE):
    """One enquiry taken as far as the dial. Returns the dialler."""
    org, form_id = ready
    await enquire(db, org, form_id, config=config)
    dialler = dialler or FakeDialler()
    await drain(worker(db, dialler, Clock(), config).dial_once)
    return dialler


@pytest.mark.parametrize("answer", ["busy", "no_answer", "failed"])
async def test_the_phone_company_result_closes_the_attempt(db, owner, ready, answer):
    org, _ = ready
    dialler = await dialled(db, ready)
    (attempt,) = await attempts(owner, org)
    dialler.answers[attempt.provider_call_id] = answer
    await drain(worker(db, dialler, Clock()).check_once)
    assert (await attempts(owner, org))[0].status == answer
    assert (await stored(owner, org))[0].next_attempt_at == NOW + timedelta(hours=1)


async def test_an_unanswered_token_expires_as_no_answer(db, owner, ready):
    org, _ = ready
    dialler = await dialled(db, ready)
    clock = Clock(NOW + timedelta(seconds=179))
    await drain(worker(db, dialler, clock).check_once)
    assert (await attempts(owner, org))[0].status == "dialing"
    clock.now = NOW + timedelta(minutes=4)
    await drain(worker(db, dialler, clock).check_once)
    assert (await attempts(owner, org))[0].status == "no_answer"


async def test_a_worker_that_died_before_dialling_leaves_unknown(db, owner, ready):
    org, form_id = ready
    await enquire(db, org, form_id)
    ((row),) = await stored(owner, org)
    async with db.tenant(org.id) as connection:
        assert await callbacks.start_attempt(connection, org.id, row.id, LIVE, NOW)
    dialler, clock = FakeDialler(), Clock(NOW + timedelta(minutes=3))
    run = worker(db, dialler, clock)
    await drain(run.dial_once)
    await drain(run.check_once)
    await drain(run.dial_once)
    assert [a.status for a in await attempts(owner, org)] == ["unknown"]
    assert dialler.placed == []


# ---- the database's own rules ----


async def test_the_app_cannot_make_or_alter_an_approval(db, owner, ready):
    org, _ = ready
    for statement in (
        "INSERT INTO callback_approvals (org_id, caller_id, kind, reference, approved_by,"
        " valid_until) VALUES (:org, '+918047111222', 'operator', 'x', 'x', now() + '1 day')",
        "UPDATE callback_approvals SET valid_until = now() + '1 year' WHERE org_id = :org",
        "UPDATE callback_approvals SET kind = 'operator' WHERE org_id = :org",
        "DELETE FROM callback_approvals WHERE org_id = :org",
        "UPDATE callback_settings SET caller_id = '+918000000001' WHERE org_id = :org",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with db.tenant(org.id) as connection:
                await connection.execute(text(statement), {"org": org.id})
    async with db.tenant(org.id) as connection:
        await connection.execute(text("UPDATE callback_approvals SET revoked_at = now()"))
    with pytest.raises(DBAPIError, match="stays revoked"):
        async with db.tenant(org.id) as connection:
            await connection.execute(text("UPDATE callback_approvals SET revoked_at = NULL"))


async def test_an_attempt_needs_an_approval(db, owner, ready):
    org, form_id = ready
    await enquire(db, org, form_id)
    with pytest.raises(IntegrityError, match="approval_id"):
        async with db.tenant(org.id) as connection:
            await connection.execute(
                text(
                    "INSERT INTO callback_attempts (org_id, callback_id, token_hash,"
                    " token_expires_at, started_at, next_check_at)"
                    " SELECT org_id, id, '\\x01', now(), now(), now() FROM callbacks"
                )
            )


async def test_enquiries_and_consent_wording_cannot_be_changed(db, owner, ready):
    org, form_id = ready
    await enquire(db, org, form_id)
    for statement in (
        "UPDATE enquiries SET message = 'x'",
        "DELETE FROM enquiries",
        "UPDATE enquiry_forms SET consent_text = 'x'",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with db.tenant(org.id) as connection:
                await connection.execute(text(statement))


# ---- the answered call ----


async def inbound(db, org, number):
    start = exotel.Start("MZ", secrets.token_hex(12), "AC", 8000, number, org.phone_line)
    return await call_store.open_call(
        db, start, telephony_provider="exotel", voice_provider="fake", voice_model="m", now=NOW
    )


def answered(token=None, call_sid=None) -> dict:
    message = start_in(caller="+910000000000", call_sid=call_sid or secrets.token_hex(12))
    if token is not None:
        message["start"]["custom_parameters"] = {"cb": token}
    return message


def gateway(db, tmp_path, now=NOW, **overrides):
    provider = FakeProvider(connect_error=OSError("no"))
    app = create_app(
        settings(tmp_path, **CREDS, **overrides),
        lambda _: provider,
        start_timeout_s=0.5,
        database=db,
        now=lambda: now,
    )
    return app, provider


async def footprint(owner, org) -> tuple:
    ((found),) = await rows(
        owner,
        "SELECT (SELECT count(*) FROM calls WHERE org_id = :o),"
        " (SELECT count(*) FROM leads WHERE org_id = :o)",
        o=org.id,
    )
    return tuple(found)


async def test_a_good_token_opens_the_outbound_call_once(db, owner, ready, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    org, _ = ready
    dialler = await dialled(db, ready)
    ((number, _, token),) = dialler.placed
    (attempt,) = await attempts(owner, org)
    app, provider = gateway(db, tmp_path)
    message = answered(token, attempt.provider_call_id)
    sent = await websocket(app, PATH, basic(), messages=[message])
    assert sent[-1]["reason"] == "connect_failed"
    assert "This call: you rang them" in provider.config.live_instructions
    assert provider.config.greeting_instruction.startswith("You called this person")
    assert "this call is recorded" in provider.config.greeting_instruction
    (call,) = await rows(owner, "SELECT * FROM calls WHERE org_id = :o", o=org.id)
    ((row),) = await stored(owner, org)
    assert (call.direction, call.lead_id) == ("outbound", row.lead_id)
    (attempt,) = await attempts(owner, org)
    assert (attempt.call_id, attempt.status) == (call.id, "completed")
    assert row.status == "queued"  # nobody said a word
    assert token not in caplog.text and number[3:] not in caplog.text

    before = await footprint(owner, org)
    sent = await websocket(app, PATH, basic(), messages=[answered(token)])
    assert sent[-1] == {"type": "websocket.close", "code": 1008, "reason": "callback refused"}
    assert await footprint(owner, org) == before


@pytest.mark.parametrize("case", ["unknown", "empty", "expired", "opted_out", "query", "none"])
async def test_a_refused_token_is_never_an_inbound_call(db, owner, ready, tmp_path, case):
    org, _ = ready
    dialler = await dialled(db, ready)
    ((number, _, token),) = dialler.placed
    (attempt,) = await attempts(owner, org)
    now, query = NOW, ""
    message = answered(token)
    message["start"]["to"] = org.phone_line  # would otherwise open an inbound call
    if case == "unknown":
        message["start"]["custom_parameters"] = {"cb": secrets.token_urlsafe(32)}
    elif case == "empty":
        message["start"]["custom_parameters"] = {"cb": ""}
    elif case == "expired":
        now = NOW + timedelta(minutes=3)
    elif case == "opted_out":
        await rows(
            owner, "UPDATE customers SET do_not_contact_at = now() WHERE org_id = :o", o=org.id
        )
    elif case == "query":
        del message["start"]["custom_parameters"]
        query = f"cb={token}"
    elif case == "none":  # our own call arriving without its token
        del message["start"]["custom_parameters"]
        message["start"]["call_sid"] = attempt.provider_call_id
    before = await footprint(owner, org)
    app, _ = gateway(db, tmp_path, now)
    sent = await websocket(app, PATH, basic(), query, messages=[message])
    assert sent[-1]["reason"] == "callback refused"
    assert await footprint(owner, org) == before
    assert (await attempts(owner, org))[0].token_used_at is None


async def open_answered(db, token):
    start = exotel.Start("MZ", secrets.token_hex(12), "AC", 8000)
    return await call_store.open_callback_call(
        db,
        start,
        token=token,
        telephony_provider="exotel",
        voice_provider="fake",
        voice_model="m",
        now=NOW,
    )


@pytest.mark.parametrize(
    "turns,opt_out,status",
    [
        ([("caller", "haan boliye", 1)], False, "done"),
        ([("agent", "Namaste", 1), ("caller", "  ", 2)], False, "queued"),
        ([("caller", "mat call karo", 1)], True, "cancelled"),
    ],
)
async def test_saving_the_call_settles_the_callback(db, owner, ready, turns, opt_out, status):
    org, _ = ready
    dialler = await dialled(db, ready)
    opened = await open_answered(db, dialler.placed[0][2])
    assert opened.context.outbound and opened.lead_id == opened.caller_lead_id
    assert (await stored(owner, org))[0].status == "in_call"
    if opt_out:
        tools = CallTools(db, org.id, opened.call_id, opened.lead_id, opened.caller_lead_id)
        await tools.execute("stop_contact", {}, "t1")
    await call_store.save_call(db, opened, "caller_hangup", {}, None, turns)
    assert (await stored(owner, org))[0].status == status
    assert (await attempts(owner, org))[0].status == "completed"


async def test_an_answered_call_that_is_never_saved_is_given_up(db, owner, ready):
    org, _ = ready
    dialler = await dialled(db, ready)
    await open_answered(db, dialler.placed[0][2])
    await drain(worker(db, dialler, Clock(NOW + timedelta(minutes=16))).check_once)
    assert (await attempts(owner, org))[0].status == "answered"
    await drain(worker(db, dialler, Clock(NOW + timedelta(minutes=18))).check_once)
    assert (await attempts(owner, org))[0].status == "unknown"


async def test_the_dev_phone_answers_only_its_own_organisation(db, make_org, owner, tmp_path):
    org, other = await make_org(), await make_org()
    await enable(owner, org)
    await approve(owner, org, kind="dev")
    _, form_id = await add_form(owner, org)
    await dialled(db, (org, form_id), config=DEV)
    (attempt,) = await attempts(owner, org)
    async with db.tenant(other.id) as connection:
        assert await callbacks.redeem(connection, other.id, attempt.id, NOW) is None

    def dev(line, mode="dev"):
        app, _ = gateway(db, tmp_path, dev_client=True, dev_line=line, outbound_mode=mode)
        return app, f"token={app.state.dev_token}"

    plain = {"event": "start", **answered()}
    for app, query in (dev(other.phone_line), dev(org.phone_line, "live")):
        sent = await websocket(app, "/dev/ws", query=query + "&answer=1", messages=[plain])
        assert [m["type"] for m in sent][-1] == "websocket.close"
        assert (await attempts(owner, org))[0].token_used_at is None
    app, query = dev(org.phone_line, "live")
    assert (await get(app, "/dev/callback", query=query))[0] == 404
    app, query = dev(other.phone_line)
    assert await get(app, "/dev/callback", query=query) == (200, b'{"ringing":false}')
    app, query = dev(org.phone_line)
    assert await get(app, "/dev/callback", query=query) == (200, b'{"ringing":true}')
    assert (await get(app, "/dev/callback"))[0] == 403
    assert b"Answer callback" in (await get(app, "/dev/talk", query=query))[1]
    sent = await websocket(app, "/dev/ws", query=query + "&answer=1", messages=[plain])
    assert sent[-1]["reason"] == "connect_failed"
    (call,) = await rows(owner, "SELECT * FROM calls WHERE org_id = :o", o=org.id)
    assert (call.direction, call.telephony_provider) == ("outbound", "dev")
    assert await get(app, "/dev/callback", query=query) == (200, b'{"ringing":false}')


def test_the_web_server_log_does_not_show_a_token():
    record = logging.LogRecord(
        "uvicorn.error",
        logging.INFO,
        "",
        1,
        '%s - "WebSocket %s" [accepted]',
        ("1.2.3.4:5", "/ws/telephony/exotel?cb=s3cr-et_1&x=2"),
        None,
    )
    assert _HIDE_TOKENS.filter(record)
    assert "s3cr" not in record.getMessage() and "cb=***&x=2" in record.getMessage()


async def test_settings_outside_the_legal_day_are_refused_by_the_database(owner, make_org):
    org = await make_org()
    for columns in ({"opens": time(8, 59)}, {"closes": time(21, 1)}, {"max_attempts": 4}):
        with pytest.raises(IntegrityError):
            await enable(owner, org, **columns)


async def test_cancel_only_while_waiting(db, owner, ready):
    org, _ = ready
    await dialled(db, ready)
    ((row),) = await stored(owner, org)
    with pytest.raises(DomainError, match="waiting"):
        async with db.tenant(org.id) as connection:
            await callbacks.cancel(connection, org.id, Actor("system"), row.id, NOW)


async def test_a_failing_dial_loop_leaves_the_checking_loop_running(db, monkeypatch, caplog):
    checked, enough = [], asyncio.Event()

    async def broken(*args, **kwargs):
        raise OSError("secret +919812345678")

    async def look(*args, **kwargs):
        checked.append(1)
        if len(checked) >= 3:
            enough.set()

    async def pause(seconds):
        await asyncio.sleep(0)

    monkeypatch.setattr(callbacks, "claim", broken)
    monkeypatch.setattr(callbacks, "claim_open_attempt", look)
    run = CallbackWorker(db, FakeDialler(), LIVE, 900, now=Clock(), wait=pause)
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(enough.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "callback dialling: OSError" in caplog.text and "secret" not in caplog.text
