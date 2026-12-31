"""The voice model's tools, against a real database."""

import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fakes import add_property, rows

from app.domain import calls, leads
from app.domain.common import Actor
from app.tools.call_tools import CallTools, _price_words

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2030, 1, 7, 8, 0, tzinfo=IST)  # a Monday, before opening
TEN = "2030-01-08T10:00:00+05:30"
USER = Actor("user")


def number() -> str:
    return "+9198" + "".join(secrets.choice("0123456789") for _ in range(8))


@pytest.fixture
async def org(make_org, owner):
    org = await make_org()
    await add_property(owner, org, "GA-1")
    await add_property(owner, org, "HIDDEN", published=False)
    await add_property(owner, org, "SOLD", available=False, locality="Wakad")
    return org


async def make_call(db, org, caller: str | None = None, database=None) -> CallTools:
    """A call in progress; with `caller`, the lead was found by caller ID."""
    async with db.tenant(org.id) as connection:
        lead = None
        if caller:
            lead, _ = await leads.open_lead(connection, org.id, Actor("ai"), caller, "inbound_call")
        call = await calls.start_call(
            connection,
            org.id,
            "exotel",
            secrets.token_hex(12),
            "inbound",
            "fake",
            "model-1",
            lead_id=lead.id if lead else None,
            started_at=NOW,
        )
    lead_id = lead.id if lead else None
    return CallTools(database or db, org.id, call.id, lead_id, lead_id, now=lambda: NOW)


async def existing_customer(db, org, phone, name="Meera", **wanted):
    """A lead that staff filled in before this call."""
    async with db.tenant(org.id) as connection:
        lead, _ = await leads.open_lead(connection, org.id, Actor("system"), phone, "manual")
        await leads.set_name(connection, org.id, lead.id, USER, name)
        if wanted:
            await leads.update_requirements(
                connection, org.id, lead.id, USER, leads.Requirements(**wanted)
            )
    return lead.id


async def lead_row(owner, org):
    [row] = await rows(owner, "SELECT * FROM leads WHERE org_id = :o", o=org.id)
    return row


async def followups_of(owner, org):
    return await rows(
        owner,
        "SELECT kind, reason, status, due_at FROM followups WHERE org_id = :o ORDER BY created_at",
        o=org.id,
    )


def book_args(property_id="GA-1", starts_at=TEN, confirmed=True):
    return {"property_id": property_id, "starts_at": starts_at, "caller_confirmed": confirmed}


async def test_specs_are_plain_schemas_both_vendors_accept(db, org):
    specs = (await make_call(db, org)).specs()
    assert [s.name for s in specs] == [
        "get_caller_context",
        "save_caller_details",
        "search_properties",
        "get_property_details",
        "find_visit_slots",
        "book_visit",
        "create_follow_up",
        "request_human",
        "stop_contact",
        "end_call",
    ]
    text = json.dumps([s.parameters for s in specs])
    for banned in ("anyOf", "const", '"null"', "$ref", "title", "default", "maxLength"):
        assert banned not in text
    for spec in specs:
        assert spec.parameters["type"] == "object" and spec.parameters["properties"]
        assert all("type" in p for p in spec.parameters["properties"].values())
        assert not {"org_id", "lead_id", "call_id"} & set(spec.parameters["properties"])
    book = specs[5].parameters
    assert book["required"] == ["property_id", "starts_at", "caller_confirmed"]
    assert book["properties"]["caller_confirmed"]["type"] == "boolean"


async def test_saving_needs_a_detail_and_a_lead(db, org, owner):
    tools = await make_call(db, org)
    nothing = await tools.execute("save_caller_details", {"city": None, "name": "  "})
    assert nothing["code"] == "nothing_to_save"
    result = await tools.execute("save_caller_details", {"city": "Pune"})
    assert result["code"] == "phone_needed" and "phone" in result["error"]
    bad = await tools.execute("save_caller_details", {"phone": "12", "city": "Pune"})
    assert bad["code"] == "invalid_phone"
    assert not await rows(owner, "SELECT 1 FROM leads WHERE org_id = :o", o=org.id)


async def test_a_stated_phone_opens_the_lead_and_links_the_call(db, org, owner):
    tools = await make_call(db, org)
    # Both at once: the follow-up must see the lead the first tool attaches.
    result, followup = await asyncio.gather(
        tools.execute("save_caller_details", {"phone": number(), "name": "Ravi", "city": "Pune"}),
        tools.execute("create_follow_up", {"kind": "callback", "reason": "Evening"}),
    )
    assert result == {"saved": ["phone", "name", "city"], "not_changed": []}
    assert followup["recorded"] is True and followup["due"] == "Monday 7 January, 9 AM"
    lead = await lead_row(owner, org)
    assert (lead.city, lead.source, lead.status) == ("Pune", "inbound_call", "contacted")
    [call] = await rows(owner, "SELECT lead_id, customer_id FROM calls WHERE org_id = :o", o=org.id)
    assert (call.lead_id, call.customer_id) == (lead.id, lead.customer_id)
    await tools.execute("save_caller_details", {"budget_max_inr": 9_500_000, "bhk": 2})
    assert (await lead_row(owner, org)).status == "qualified"


async def test_nulls_and_blanks_cannot_clear_anything(db, org, owner):
    tools = await make_call(db, org, number())
    await tools.execute("save_caller_details", {"city": "Pune", "bhk": 2})
    result = await tools.execute(
        "save_caller_details", {"city": "", "bhk": None, "locality": "Baner"}
    )
    assert result == {"saved": ["locality"], "not_changed": []}
    lead = await lead_row(owner, org)
    assert (lead.city, lead.bhk, lead.locality) == ("Pune", 2, "Baner")


async def test_what_a_person_entered_stays_and_is_followed_up(db, org, owner):
    phone = number()
    await existing_customer(db, org, phone, budget_max_inr=8_000_000, city="Pune")
    tools = await make_call(db, org, phone)
    result = await tools.execute(
        "save_caller_details", {"name": "Mira", "budget_max_inr": 12_000_000, "bhk": 3}
    )
    assert result == {"saved": ["bhk"], "not_changed": ["name", "budget_max_inr"]}
    lead = await lead_row(owner, org)
    assert (lead.budget_max_inr, lead.bhk) == (8_000_000, 3)
    [customer] = await rows(owner, "SELECT name FROM customers WHERE org_id = :o", o=org.id)
    assert customer.name == "Meera"
    [followup] = await followups_of(owner, org)
    assert followup.kind == "confirm_details"
    assert "name=Mira" in followup.reason and "budget_max_inr=12000000" in followup.reason


async def test_another_number_does_not_switch_leads_and_one_follow_up_keeps_all(db, org, owner):
    phone, other = number(), number()
    await existing_customer(db, org, phone, city="Pune")
    tools = await make_call(db, org, phone)
    same = await tools.execute("save_caller_details", {"phone": phone[3:]})
    assert same == {"saved": ["phone"], "not_changed": []}
    result = await tools.execute("save_caller_details", {"phone": other})
    assert "team will confirm" in result["note"].lower() and result["saved"] == []
    await tools.execute("save_caller_details", {"city": "Mumbai"})
    await tools.execute("create_follow_up", {"kind": "confirm_details", "reason": "Loan?"})
    [followup] = await followups_of(owner, org)
    assert other in followup.reason and "city=Mumbai" in followup.reason
    assert "Loan?" in followup.reason
    customers = await rows(owner, "SELECT phone_e164 FROM customers WHERE org_id = :o", o=org.id)
    assert [c.phone_e164 for c in customers] == [phone]


async def test_a_stated_number_discloses_nothing_about_it(db, org, owner):
    phone = number()
    await existing_customer(db, org, phone, budget_max_inr=8_000_000, city="Delhi")
    earlier = await make_call(db, org, phone)
    booked = await agree_and_book(earlier)

    tools = await make_call(db, org)  # withheld number, then states that one
    saved = await tools.execute(
        "save_caller_details", {"phone": phone, "name": "Zed", "city": "Pune"}
    )
    assert saved == {"saved": ["phone", "name", "city"], "not_changed": []}
    again = await tools.execute("book_visit", book_args(starts_at="2030-01-09T10:00:00+05:30"))
    assert again["booked"] is False and again["code"] == "already_booked"
    await tools.execute("stop_contact", {})
    refused = await tools.execute("create_follow_up", {"kind": "callback", "reason": "x"})
    assert refused["code"] == "do_not_contact"
    heard = json.dumps([saved, again, refused])
    for stored in ("Meera", "Delhi", "8000000", booked["reference"], "asked not", "10:00"):
        assert stored not in heard
    assert (await lead_row(owner, org)).city == "Delhi"


async def test_a_stated_number_does_not_reveal_a_stored_budget(db, org):
    phone = number()
    await existing_customer(db, org, phone, budget_min_inr=8_000_000)
    tools = await make_call(db, org)
    result = await tools.execute(
        "save_caller_details", {"phone": phone, "budget_max_inr": 5_000_000}
    )
    assert result["code"] == "invalid_budget" and "minimum" not in result["error"]


async def test_search_and_details_show_only_published_listings_of_this_org(
    db, org, make_org, owner
):
    other = await make_org()
    await add_property(owner, other, "THEIRS")
    tools = await make_call(db, org)
    found = await tools.execute("search_properties", {"city": "Pune", "bhk": 2})
    assert [r["property_id"] for r in found["results"]] == ["GA-1"]
    listing = found["results"][0]
    assert listing["price_spoken"] == "ninety lakh" and listing["price_verified"] is False
    assert not {"id", "org_id", "price_inr"} & set(listing)
    closest = await tools.execute("search_properties", {"max_price_inr": 1_000_000})
    assert closest["results"] == []
    assert closest["closest_option"]["differs_on"] == ["max_price_inr"]
    assert closest["closest_option"]["label"].startswith("Closest")
    assert closest["available_cities"] == ["Pune"]

    details = await tools.execute("get_property_details", {"property_id": "GA-1"})
    assert details["property"]["name"] == "Green Acres"
    assert details["unlisted_details"] == "unknown_confirm_with_team"
    for ref in ("THEIRS", "HIDDEN", "SOLD", "nope"):
        for name in ("get_property_details", "find_visit_slots"):
            assert (await tools.execute(name, {"property_id": ref}))["code"] == "not_found"


async def test_visit_slots(db, org):
    tools = await make_call(db, org)
    soon = await tools.execute("find_visit_slots", {"property_id": "GA-1"})
    assert {slot["starts_at"][:10] for slot in soon["slots"]} == {
        "2030-01-07",
        "2030-01-08",
        "2030-01-09",
    }
    assert (soon["checked_day"], soon["sample_slots_only"], soon["other_days_checked"]) == (
        None,
        True,
        False,
    )
    today = await tools.execute("find_visit_slots", {"property_id": "GA-1", "day": "2030-01-07"})
    hours = [slot["starts_at"][11:13] for slot in today["slots"]]
    assert hours == ["10", "11", "12", "13", "14", "15", "16", "17"]  # all of them, not a sample
    assert (today["checked_day"], today["all_slots_for_day"], today["other_days_checked"]) == (
        "2030-01-07",
        True,
        False,
    )
    assert today["slots"][0] == {
        "starts_at": "2030-01-07T10:00:00+05:30",
        "spoken": "Monday 7 January, 10 AM",
    }
    past = await tools.execute("find_visit_slots", {"property_id": "GA-1", "day": "2029-12-01"})
    assert past["slots"] == [] and past["status"] == "no_open_slots_on_checked_day"
    assert past["next_open_slots"][0]["starts_at"].startswith("2030-01-07")
    far = await tools.execute("find_visit_slots", {"property_id": "GA-1", "day": "2031-01-01"})
    assert far["slots"] == [] and "next_open_slots" not in far
    bad = await tools.execute("find_visit_slots", {"property_id": "GA-1", "day": "kal"})
    assert bad["code"] == "invalid_day"


async def agree_and_book(tools, tool_call_id=None, **changes) -> dict:
    """The details are read back, the caller answers, and the booking is made."""
    asked = await tools.execute("book_visit", book_args(**changes))
    assert asked["booked"] is False and "read_back" in asked, asked
    tools.caller_spoke()
    return await tools.execute("book_visit", book_args(**changes), tool_call_id)


async def test_a_name_given_before_the_yes_says_that_nothing_is_booked(db, org, owner):
    tools = await make_call(db, org, number())
    before = await tools.execute("save_caller_details", {"city": "Noida"})
    assert "booking" not in before
    asked = await tools.execute("book_visit", book_args(confirmed=False))
    tools.caller_spoke()
    named = await tools.execute("save_caller_details", {"name": "Priya Verma"})
    assert "NOT booked" in named["booking"] and asked["read_back"] in named["booking"]
    assert (await tools.execute("book_visit", book_args()))["booked"] is True
    after = await tools.execute("save_caller_details", {"bhk": 2})
    assert "booking" not in after


@pytest.mark.parametrize("how", ["search", "time", "refused"])
async def test_a_dropped_visit_is_not_brought_up_again(db, org, owner, how):
    tools = await make_call(db, org, number())
    assert "read_back" in await tools.execute("book_visit", book_args(confirmed=False))
    tools.caller_spoke()
    if how == "search":
        await tools.execute("search_properties", {"city": "Noida"})
    elif how == "time":
        for _ in range(3):
            tools.caller_spoke()
    else:
        past = {**book_args(confirmed=False), "starts_at": "2020-01-01T10:00:00+05:30"}
        assert "error" in await tools.execute("book_visit", past)
    assert "booking" not in await tools.execute("save_caller_details", {"bhk": 3})


async def test_nothing_is_booked_until_the_caller_answers_the_read_back(db, org, owner):
    tools = await make_call(db, org, number())
    tools.caller_spoke()
    for confirmed in (False, True, True):  # the model insisting is not the caller agreeing
        asked = await tools.execute("book_visit", book_args(confirmed=confirmed))
        assert (asked["booked"], asked["read_back"]) == (
            False,
            "Green Acres, Tuesday 8 January, 10 AM",
        )
    assert not await rows(owner, "SELECT 1 FROM visits WHERE org_id = :o", o=org.id)
    assert (await lead_row(owner, org)).status == "new"
    tools.caller_spoke()
    # Agreeing to one time is not agreeing to another.
    other = await tools.execute("book_visit", book_args(starts_at="2030-01-08T11:00:00+05:30"))
    assert other["booked"] is False
    tools.caller_spoke()
    assert (await agree_and_book(tools))["booked"] is True


async def test_a_search_fills_blank_requirements_only(db, org, owner):
    tools = await make_call(db, org, number())
    await tools.execute("save_caller_details", {"bhk": 3})
    await tools.execute("search_properties", {"city": "Pune", "bhk": 2, "max_price_inr": 9_000_000})
    lead = await lead_row(owner, org)
    assert (lead.city, lead.bhk, lead.budget_max_inr) == ("Pune", 3, 9_000_000)


@pytest.mark.parametrize(
    ("price", "words"),
    [
        ("72 lakh", "seventy-two lakh"),
        ("72.5 lakh", "seventy-two point five lakh"),
        ("1.05 crore", "one point zero five crore"),
        ("123.5 lakh", "one hundred twenty-three point five lakh"),
        ("85,12,345 rupees", "85,12,345 rupees"),
    ],
)
def test_prices_are_given_in_words(price, words):
    assert _price_words(price) == words


@pytest.mark.parametrize(
    "args,code",
    [
        (book_args(confirmed="true"), "invalid_arguments"),
        (book_args(starts_at="2030-01-08T10:00:00"), "invalid_time"),
        (book_args(starts_at="tomorrow"), "invalid_time"),
        (book_args(starts_at="2030-01-08T03:00:00+05:30"), "invalid_slot"),
        (book_args(property_id="HIDDEN"), "not_found"),
        (book_args(property_id="SOLD"), "property_unavailable"),
        ({**book_args(), "lead_id": "x"}, "invalid_arguments"),
    ],
)
async def test_booking_refusals_say_it_is_not_booked(db, org, owner, args, code):
    tools = await make_call(db, org, number())
    result = await tools.execute("book_visit", args)
    assert result["booked"] is False and result["code"] == code
    assert not await rows(owner, "SELECT 1 FROM visits WHERE org_id = :o", o=org.id)


async def test_booking_then_replay_and_a_taken_slot(db, org, owner):
    no_lead = await (await make_call(db, org)).execute("book_visit", book_args())
    assert no_lead["booked"] is False and "phone" in no_lead["error"]

    tools = await make_call(db, org, number())
    result = await agree_and_book(tools, "t1")
    reference = result["reference"]
    assert result == {
        "missing_name": True,
        "booked": True,
        "host": "sales_team",
        "next": "Tell them in the caller's language, then give the reference.",
        "reference": reference,
        "reference_spoken": " ".join(reference.replace("-", "")),
        "time": "Tuesday 8 January, 10 AM",
        "property": "Green Acres",
    }
    # The same tool call id returns what was stored, without looking at the new arguments.
    assert await tools.execute("book_visit", book_args(confirmed=False), "t1") == result
    assert await tools.execute("book_visit", book_args(), "t2") == result
    assert len(await rows(owner, "SELECT 1 FROM visits WHERE org_id = :o", o=org.id)) == 1
    assert (await lead_row(owner, org)).status == "visit_scheduled"

    rival = await make_call(db, org, number())
    # Refused before anything is read back, whether or not the model claims a yes.
    unconfirmed = await rival.execute("book_visit", book_args(confirmed=False), "t8")
    assert (unconfirmed["booked"], unconfirmed["code"]) == (False, "slot_taken")
    taken = await rival.execute("book_visit", book_args(), "t9")
    assert (taken["booked"], taken["code"]) == (False, "slot_taken")
    starts = [s["starts_at"] for s in taken["alternatives"]]
    assert starts and TEN not in starts

    stored = await rows(
        owner,
        "SELECT provider_tool_call_id AS id, result FROM tool_invocations WHERE org_id = :o",
        o=org.id,
    )
    by_id = {r.id: r.result for r in stored}
    assert by_id["t1"] == result and by_id["t9"] == taken


async def test_follow_ups_requests_for_a_person_and_stopping(db, org, owner):
    tools = await make_call(db, org, number())
    due = "2030-01-09T18:30:00+05:30"
    made = await tools.execute(
        "create_follow_up", {"kind": "callback", "reason": "After work", "due_at": due}
    )
    assert made == {
        "recorded": True,
        "kind": "callback",
        "due": "Wednesday 9 January, 6:30 PM",
        "who": "team",
    }
    naive = await tools.execute(
        "create_follow_up", {"kind": "callback", "reason": "x", "due_at": "2030-01-09T18:30"}
    )
    assert naive["code"] == "invalid_time"
    asked = await tools.execute("request_human", {"reason": "Wants a manager"})
    assert asked["recorded"] is True
    stopped = await tools.execute("stop_contact", {})
    assert stopped == {
        "recorded": True,
        "status": "do_not_contact_saved",
        "call_end_call_next": True,
    }
    assert (await lead_row(owner, org)).status == "do_not_contact"
    states = {f.kind: f.status for f in await followups_of(owner, org)}
    assert states == {"callback": "suppressed", "human_requested": "open"}


async def test_tools_that_need_a_lead_ask_for_a_number(db, org):
    tools = await make_call(db, org)
    for name, args in [
        ("create_follow_up", {"kind": "callback", "reason": "x"}),
        ("request_human", {"reason": "x"}),
        ("stop_contact", {}),
    ]:
        result = await tools.execute(name, args)
        assert result["code"] == "phone_needed", name


async def test_end_call_and_unknown_tools(db, org, owner):
    tools = await make_call(db, org)
    assert await tools.execute("end_call", {"reason": "bye"}) == {"ok": True}
    assert (await tools.execute("drop_tables", {}))["code"] == "unknown_tool"
    extra = await tools.execute("search_properties", {"org_id": "x"})
    assert extra["code"] == "invalid_arguments"
    stored = await rows(owner, "SELECT name FROM tool_invocations WHERE org_id = :o", o=org.id)
    assert sorted(r.name for r in stored) == ["drop_tables", "end_call", "search_properties"]


class Broken:
    @asynccontextmanager
    async def tenant(self, org_id):
        raise OSError("+919812345678 postgresql://secret")
        yield


async def test_a_lost_database_never_raises_or_claims_a_booking(db, org, caplog):
    tools = await make_call(db, org, number(), database=Broken())
    booking = await tools.execute("book_visit", book_args())
    assert booking["code"] == "not_confirmed" and "booked" not in booking
    assert (await tools.execute("search_properties", {}))["code"] == "internal"
    assert await tools.execute("end_call", {"reason": "bye"}) == {"ok": True}
    assert "OSError" in caplog.text
    assert "98123" not in caplog.text and "secret" not in caplog.text


async def test_a_cancelled_tool_leaves_nothing_behind(db, org, owner, monkeypatch):
    tools = await make_call(db, org, number())
    reached = asyncio.Event()

    async def hang(*args, **kwargs):
        reached.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(calls, "record_tool_invocation", hang)
    task = asyncio.create_task(tools.execute("book_visit", book_args()))
    await asyncio.wait_for(reached.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not await rows(owner, "SELECT 1 FROM visits WHERE org_id = :o", o=org.id)


async def finish(db, org, tools) -> None:
    for _ in range(2):  # a repeat must not add a second one
        async with db.tenant(org.id) as connection:
            await calls.finish_call(
                connection, org.id, tools._call, "completed", "caller_hangup", NOW, None, None, []
            )


async def test_a_visit_asked_for_but_not_booked_becomes_a_follow_up(db, org, owner):
    tools = await make_call(db, org, number())
    await tools.execute("find_visit_slots", {"property_id": "GA-1"})
    await finish(db, org, tools)
    [made] = await followups_of(owner, org)
    assert (made.kind, made.status) == ("callback", "open")
    assert "Asked to visit Green Acres" in made.reason
    assert made.due_at > NOW


async def test_no_extra_follow_up_when_nothing_is_left_to_do(db, org, owner):
    booked = await make_call(db, org, number())
    assert (await agree_and_book(booked))["booked"]
    stopped = await make_call(db, org, number())
    await stopped.execute("find_visit_slots", {"property_id": "GA-1"})
    await stopped.execute("stop_contact", {})
    only_searched = await make_call(db, org, number())
    await only_searched.execute("search_properties", {})
    unknown = await make_call(db, org)
    await unknown.execute("find_visit_slots", {"property_id": "GA-1"})
    for tools in (booked, stopped, only_searched, unknown):
        await finish(db, org, tools)
    assert await followups_of(owner, org) == []

    asked = await make_call(db, org, number())
    await asked.execute("find_visit_slots", {"property_id": "GA-1"})
    await asked.execute("create_follow_up", {"kind": "callback", "reason": "Call at six"})
    await finish(db, org, asked)
    [made] = await followups_of(owner, org)
    assert made.reason == "Call at six"


async def test_outbound_caller_context_is_gated_until_caller_speaks_and_confirms(db, org):
    from app.agent.persona import CallContext

    ctx = CallContext(
        "Nira",
        "Demo Realty",
        NOW,
        {"name": "Chirag Yadav", "city": "Noida", "budget_max_inr": 9_000_000},
        outbound=True,
        enquiry_message="Looking for 2 BHK near metro",
        purpose="Follow up on Daydream Residency",
        visits=[
            {"property": "Green Acres", "time": "Tuesday 8 January, 10 AM", "reference": "V-1"}
        ],
        last_summary="Asked about Noida options.",
        available_cities=("Pune",),
    )
    phone = number()
    async with db.tenant(org.id) as connection:
        lead, _ = await leads.open_lead(connection, org.id, Actor("ai"), phone, "inbound_call")
        call = await calls.start_call(
            connection,
            org.id,
            "exotel",
            secrets.token_hex(12),
            "outbound",
            "fake",
            "model-1",
            lead_id=lead.id,
            started_at=NOW,
        )
    tools = CallTools(db, org.id, call.id, lead.id, lead.id, now=lambda: NOW, context=ctx)
    # Before caller speaks: refused even if model claims caller_confirmed=True.
    early = await tools.execute("get_caller_context", {"caller_confirmed": True})
    assert early == {"allowed": False, "status": "wait_for_caller_confirmation"}
    # After caller speaks, still refused if caller_confirmed=False.
    tools.caller_spoke()
    unconfirmed = await tools.execute("get_caller_context", {"caller_confirmed": False})
    assert unconfirmed == {"allowed": False, "status": "wait_for_caller_confirmation"}
    # Once caller spoke and confirmed: full spoken context unlocked.
    unlocked = await tools.execute("get_caller_context", {"caller_confirmed": True})
    assert unlocked == {
        "allowed": True,
        "data_only": True,
        "known": {"name": "Chirag Yadav", "city": "Noida", "budget_max": "ninety lakh"},
        "enquiry_message": "Looking for 2 BHK near metro",
        "reason_for_call": "Follow up on Daydream Residency",
        "booked_visits": [
            {"property": "Green Acres", "time": "Tuesday 8 January, 10 AM", "reference": "V-1"}
        ],
        "last_call_summary": "Asked about Noida options.",
    }


async def test_inbound_caller_context_waits_for_confirmation(db, org):
    from app.agent.persona import CallContext

    phone = number()
    async with db.tenant(org.id) as connection:
        lead, _ = await leads.open_lead(connection, org.id, Actor("ai"), phone, "inbound_call")
        call = await calls.start_call(
            connection,
            org.id,
            "exotel",
            secrets.token_hex(12),
            "inbound",
            "fake",
            "model-1",
            lead_id=lead.id,
            started_at=NOW,
        )
    visit = {"property": "Green Acres", "time": "Tuesday 8 January, 10 AM", "reference": "V-1"}
    ctx = CallContext("Nira", "Demo Realty", NOW, visits=[visit], last_summary="Asked about Pune.")
    tools = CallTools(db, org.id, call.id, lead.id, lead.id, now=lambda: NOW, context=ctx)
    tools.caller_spoke()
    refused = await tools.execute("get_caller_context", {"caller_confirmed": False})
    assert refused == {"allowed": False, "status": "wait_for_caller_confirmation"}
    unlocked = await tools.execute("get_caller_context", {"caller_confirmed": True})
    assert unlocked["booked_visits"] == [visit]


async def test_stated_phone_never_unlocks_stored_context(db, org):
    phone = number()
    await existing_customer(db, org, phone, budget_max_inr=8_000_000, city="Delhi")
    tools = await make_call(db, org)
    tools.caller_spoke()
    await tools.execute("save_caller_details", {"phone": phone})
    got = await tools.execute("get_caller_context", {"caller_confirmed": True})
    assert got == {"allowed": True, "data_only": True, "known": {}}
