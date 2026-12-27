"""Follow-up rules, against a real database."""

import asyncio
import secrets
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from app.domain import followups
from app.domain.common import Actor, DomainError, NotFound

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2030, 1, 7, 11, 0, tzinfo=IST)
SYSTEM = Actor("system")


async def add_lead(owner, org, do_not_contact=None):
    phone = "+9198" + "".join(secrets.choice("0123456789") for _ in range(8))
    async with owner.begin() as connection:
        customer = await connection.scalar(
            text(
                "INSERT INTO customers (org_id, phone_e164, do_not_contact_at)"
                " VALUES (:o, :p, :d) RETURNING id"
            ),
            {"o": org.id, "p": phone, "d": do_not_contact},
        )
        return await connection.scalar(
            text(
                "INSERT INTO leads (org_id, customer_id, source) VALUES (:o, :c, 'manual')"
                " RETURNING id"
            ),
            {"o": org.id, "c": customer},
        )


async def add_call(owner, org):
    async with owner.begin() as connection:
        return await connection.scalar(
            text(
                "INSERT INTO calls (org_id, telephony_provider, provider_call_id, direction,"
                " voice_provider, voice_model) VALUES (:o, 'exotel', :c, 'inbound', 'fake', 'm')"
                " RETURNING id"
            ),
            {"o": org.id, "c": secrets.token_hex(8)},
        )


async def activities(owner, org):
    async with owner.connect() as connection:
        return await connection.scalar(
            text("SELECT count(*) FROM activities WHERE org_id = :o"), {"o": org.id}
        )


async def create(db, org, lead, kind="callback", reason="Call me", due=NOW, actor=SYSTEM):
    async with db.tenant(org.id) as connection:
        return await followups.create_followup(connection, org.id, actor, lead, kind, reason, due)


@pytest.fixture
async def setup(make_org, owner):
    org = await make_org()
    return org, await add_lead(owner, org)


async def test_open_one_is_reused_per_kind_lead_and_call(db, setup, owner):
    org, lead = setup
    call = Actor("ai", call_id=await add_call(owner, org))
    first = await create(db, org, lead, actor=call)
    assert first.due_at == NOW and first.due_at.utcoffset() == timedelta(hours=5, minutes=30)
    assert (await create(db, org, lead, actor=call)).id == first.id
    assert await activities(owner, org) == 1

    moved = await create(db, org, lead, due=NOW + timedelta(hours=1), actor=call)
    assert moved.id == first.id and moved.due_at == NOW + timedelta(hours=1)
    assert await activities(owner, org) == 2

    assert (await create(db, org, lead, kind="confirm_details", actor=call)).id != first.id
    assert (await create(db, org, lead)).id != first.id  # not from that call
    assert (await create(db, org, await add_lead(owner, org), actor=call)).id != first.id


async def test_simultaneous_requests_give_one(db, setup, owner):
    org, lead = setup
    results = await asyncio.gather(*(create(db, org, lead) for _ in range(5)))
    assert len({r.id for r in results}) == 1
    assert await activities(owner, org) == 1


async def test_request_human_is_due_now_and_never_moves_later(db, setup):
    org, lead = setup

    async def ask(now):
        async with db.tenant(org.id) as connection:
            return await followups.request_human(connection, org.id, SYSTEM, lead, "Help", now)

    first = await ask(NOW)
    assert first.kind == "human_requested" and first.due_at == NOW
    again = await ask(NOW + timedelta(minutes=5))
    assert again.id == first.id and again.due_at == NOW


async def test_do_not_contact_refuses_only_callbacks(db, setup, owner):
    org, _ = setup
    lead = await add_lead(owner, org, do_not_contact=NOW)
    with pytest.raises(DomainError) as caught:
        await create(db, org, lead)
    assert caught.value.code == "do_not_contact"
    assert await activities(owner, org) == 0
    await create(db, org, lead, kind="human_requested")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"kind": "other"}, "invalid_kind"),
        ({"reason": "  "}, "invalid_reason"),
        ({"due": NOW.replace(tzinfo=None)}, "invalid_time"),
    ],
)
async def test_bad_input(db, setup, change, code):
    org, lead = setup
    with pytest.raises(DomainError) as caught:
        await create(db, org, lead, **change)
    assert caught.value.code == code


async def test_complete_and_list_overdue_first(db, setup, owner):
    org, lead = setup
    later = await create(db, org, lead, due=NOW + timedelta(days=1))
    overdue = await create(db, org, lead, kind="confirm_details", due=NOW - timedelta(days=1))
    async with db.tenant(org.id) as connection:
        listed = await followups.list_open(connection, org.id, NOW)
        assert [(f.id, f.overdue) for f in listed] == [(overdue.id, True), (later.id, False)]
        done = await followups.complete_followup(connection, org.id, SYSTEM, overdue.id)
        await followups.complete_followup(connection, org.id, SYSTEM, overdue.id)
        assert done.status == "done"
        assert [f.id for f in await followups.list_open(connection, org.id, NOW)] == [later.id]
    assert await activities(owner, org) == 3
    assert (await create(db, org, lead, kind="confirm_details")).id != overdue.id


async def test_cross_tenant_access_fails(db, setup, make_org):
    org, lead = setup
    other = await make_org()
    followup = await create(db, org, lead)
    with pytest.raises(NotFound):
        await create(db, other, lead)
    async with db.tenant(other.id) as connection:
        with pytest.raises(NotFound):
            await followups.complete_followup(connection, other.id, SYSTEM, followup.id)
        assert await followups.list_open(connection, other.id, NOW) == []
