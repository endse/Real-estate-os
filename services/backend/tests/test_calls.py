"""Call records, against a real database."""

import asyncio
import secrets
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from app.domain import calls
from app.domain.common import DomainError, NotFound

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2030, 1, 7, 11, 0, tzinfo=IST)
TURNS = [calls.Turn("agent", "Namaste", 0), calls.Turn("caller", "Hello\x00", 900)]


async def add_lead(owner, org):
    phone = "+9198" + "".join(secrets.choice("0123456789") for _ in range(8))
    async with owner.begin() as connection:
        customer = await connection.scalar(
            text("INSERT INTO customers (org_id, phone_e164) VALUES (:o, :p) RETURNING id"),
            {"o": org.id, "p": phone},
        )
        lead = await connection.scalar(
            text(
                "INSERT INTO leads (org_id, customer_id, source) VALUES (:o, :c, 'manual')"
                " RETURNING id"
            ),
            {"o": org.id, "c": customer},
        )
    return customer, lead


async def count(owner, table, org):
    async with owner.connect() as connection:
        return await connection.scalar(
            text(f"SELECT count(*) FROM {table} WHERE org_id = :o"), {"o": org.id}
        )


async def start(db, org, external=None, started_at=NOW, **links):
    async with db.tenant(org.id) as connection:
        return await calls.start_call(
            connection,
            org.id,
            "exotel",
            external or secrets.token_hex(12),
            "inbound",
            "fake",
            "model-1",
            started_at=started_at,
            **links,
        )


async def finish(db, org, call_id, status="completed", turns=TURNS):
    async with db.tenant(org.id) as connection:
        return await calls.finish_call(
            connection,
            org.id,
            call_id,
            status,
            "caller_hangup",
            NOW + timedelta(seconds=125),
            {"barge_ins": 1, "note": "a\x00b"},
            None,
            turns,
        )


async def test_start_is_idempotent(db, make_org, owner):
    org = await make_org()
    external = secrets.token_hex(12)
    results = await asyncio.gather(*(start(db, org, external) for _ in range(4)))
    assert len({r.id for r in results}) == 1
    assert results[0].status == "in_progress" and results[0].started_at == NOW
    assert results[0].started_at.utcoffset() == timedelta(hours=5, minutes=30)
    assert await count(owner, "calls", org) == 1


async def test_another_orgs_call_id_fails_clearly(db, make_org):
    a, b = await make_org(), await make_org()
    external = secrets.token_hex(12)
    await start(db, a, external)
    with pytest.raises(DomainError) as caught:
        await start(db, b, external)
    assert caught.value.code == "call_id_conflict"


async def test_finish_writes_transcript_and_one_activity_once(db, make_org, owner):
    org = await make_org()
    customer, lead = await add_lead(owner, org)
    call = await start(db, org, lead_id=lead)
    assert call.customer_id == customer

    done = await finish(db, org, call.id)
    assert (done.status, done.end_reason) == ("completed", "caller_hangup")
    assert done.metrics == {"barge_ins": 1, "note": "ab"} and done.usage is None
    assert done.transcript == (TURNS[0], calls.Turn("caller", "Hello", 900))
    again = await finish(db, org, call.id, status="failed", turns=[calls.Turn("agent", "x")])
    assert again == done
    assert await count(owner, "transcript_turns", org) == 2
    assert await count(owner, "activities", org) == 1


async def test_simultaneous_finishes_do_not_duplicate(db, make_org, owner):
    org = await make_org()
    _, lead = await add_lead(owner, org)
    call = await start(db, org, lead_id=lead)
    await asyncio.gather(*(finish(db, org, call.id) for _ in range(4)))
    assert await count(owner, "transcript_turns", org) == 2
    assert await count(owner, "activities", org) == 1


async def test_finish_without_lead_or_turns(db, make_org, owner):
    org = await make_org()
    call = await start(db, org)
    done = await finish(db, org, call.id, status="failed", turns=[])
    assert done.status == "failed" and done.transcript == ()
    assert await count(owner, "activities", org) == 0


async def test_finish_refuses_bad_values(db, make_org):
    org = await make_org()
    call = await start(db, org)
    for change, code in (
        ({"status": "in_progress"}, "invalid_status"),
        ({"turns": [calls.Turn("robot", "hi")]}, "invalid_speaker"),
    ):
        with pytest.raises(DomainError) as caught:
            await finish(db, org, call.id, **change)
        assert caught.value.code == code


async def test_tool_invocations_keep_the_first(db, make_org, owner):
    org = await make_org()
    call = await start(db, org)
    async with db.tenant(org.id) as connection:
        assert await calls.get_tool_invocation(connection, org.id, call.id, "t1") is None
        first = await calls.record_tool_invocation(
            connection, org.id, call.id, "t1", "search", {"bhk": 2}, {"found": 3}, 12
        )
        again = await calls.record_tool_invocation(
            connection, org.id, call.id, "t1", "search", {"bhk": 3}, {"found": 0}, 99
        )
        assert again == first == await calls.get_tool_invocation(connection, org.id, call.id, "t1")
        assert first.arguments == {"bhk": 2} and first.result == {"found": 3}
    assert await count(owner, "tool_invocations", org) == 1


async def test_list_is_newest_first_and_paginates(db, make_org):
    org = await make_org()
    # Two share a start time, so the id has to break the tie between pages.
    made = [await start(db, org, started_at=NOW + timedelta(minutes=m)) for m in (0, 1, 1, 2, 3)]
    expected = [c.id for c in sorted(made, key=lambda c: (c.started_at, c.id), reverse=True)]
    seen, cursor = [], None
    async with db.tenant(org.id) as connection:
        while True:
            page = await calls.list_calls(connection, org.id, limit=2, cursor=cursor)
            seen += [c.id for c in page.items]
            cursor = page.next_cursor
            if cursor is None:
                break
        assert seen == expected
        assert len((await calls.list_calls(connection, org.id, limit=0)).items) == 1
        with pytest.raises(DomainError) as caught:
            await calls.list_calls(connection, org.id, cursor="nonsense")
        assert caught.value.code == "invalid_cursor"


async def test_list_limit_is_capped_at_100(db, make_org):
    org = await make_org()
    async with db.tenant(org.id) as connection:
        for _ in range(101):
            await calls.start_call(
                connection,
                org.id,
                "exotel",
                secrets.token_hex(12),
                "inbound",
                "fake",
                "model-1",
                started_at=NOW,
            )
        page = await calls.list_calls(connection, org.id, limit=1000)
    assert len(page.items) == 100 and page.next_cursor


async def test_cross_tenant_access_fails(db, make_org, owner):
    a, b = await make_org(), await make_org()
    customer, lead = await add_lead(owner, a)
    call = await start(db, a)
    for links in ({"lead_id": lead}, {"customer_id": customer}):
        with pytest.raises(NotFound):
            await start(db, b, **links)
    with pytest.raises(NotFound):
        await finish(db, b, call.id)
    async with db.tenant(a.id) as connection:
        await calls.record_tool_invocation(connection, a.id, call.id, "t", "n", {}, {}, 1)
    async with db.tenant(b.id) as connection:
        with pytest.raises(NotFound):
            await calls.get_call(connection, b.id, call.id)
        with pytest.raises(NotFound):
            await calls.record_tool_invocation(connection, b.id, call.id, "u", "n", {}, {}, 1)
        assert await calls.get_tool_invocation(connection, b.id, call.id, "t") is None
        assert (await calls.list_calls(connection, b.id)).items == []
