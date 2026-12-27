"""Site visit rules, against a real database."""

import asyncio
import secrets
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from app.domain import visits
from app.domain.common import Actor, DomainError, NotFound

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2030, 1, 7, 8, 0, tzinfo=IST)  # a Monday, before opening
TODAY = date(2030, 1, 7)
SYSTEM = Actor("system")


def at(hour, minute=0, day=8):
    return datetime(2030, 1, day, hour, minute, tzinfo=IST)


async def run(owner, sql, **values):
    async with owner.begin() as connection:
        result = await connection.execute(text(sql), values)
        return result.all() if result.returns_rows else []


async def add_lead(owner, org, assigned=None, status="new", do_not_contact=None):
    phone = "+9198" + "".join(secrets.choice("0123456789") for _ in range(8))
    [(customer,)] = await run(
        owner,
        "INSERT INTO customers (org_id, phone_e164, do_not_contact_at) VALUES (:o, :p, :d)"
        " RETURNING id",
        o=org.id,
        p=phone,
        d=do_not_contact,
    )
    [(lead,)] = await run(
        owner,
        "INSERT INTO leads (org_id, customer_id, source, assigned_user_id, status)"
        " VALUES (:o, :c, 'manual', :u, :s) RETURNING id",
        o=org.id,
        c=customer,
        u=assigned,
        s=status,
    )
    return lead


async def add_property(owner, org, published=True, available=True):
    [(ident,)] = await run(
        owner,
        "INSERT INTO properties (org_id, external_ref, name, city, locality, property_type,"
        " price_inr, published, available) VALUES (:o, :r, 'Green Acres', 'Pune', 'Baner',"
        " 'apartment', 9000000, :p, :a) RETURNING id",
        o=org.id,
        r=secrets.token_hex(6),
        p=published,
        a=available,
    )
    return ident


async def add_user(owner, org, takes_visits=True, active=True):
    [(ident,)] = await run(
        owner,
        "INSERT INTO users (org_id, email, full_name, role, password_hash, takes_visits, active)"
        " VALUES (:o, :e, 'Second Person', 'sales', '!', :v, :a) RETURNING id",
        o=org.id,
        e=f"{secrets.token_hex(8)}@example.test",
        v=takes_visits,
        a=active,
    )
    return ident


async def book(db, org, lead, home, starts_at, key=None, now=NOW, actor=SYSTEM):
    async with db.tenant(org.id) as connection:
        return await visits.book_visit(
            connection, org.id, actor, lead, home, starts_at, key or secrets.token_hex(8), now
        )


async def slots(db, org, now=NOW, day_from=TODAY, **options):
    async with db.tenant(org.id) as connection:
        return await visits.available_slots(connection, org.id, now, day_from, **options)


async def count(owner, table, org):
    [(n,)] = await run(owner, f"SELECT count(*) FROM {table} WHERE org_id = :o", o=org.id)
    return n


async def refused(code, work):
    with pytest.raises(DomainError) as caught:
        await work
    assert caught.value.code == code
    return caught.value


@pytest.fixture
async def setup(make_org, owner):
    org = await make_org()
    return org, await add_lead(owner, org), await add_property(owner, org)


async def test_slots_follow_hours_grid_and_notice(db, setup, owner):
    org, _, _ = setup
    found = await slots(db, org, days=1, limit=100)
    assert [s.starts_at for s in found] == [at(h, day=7) for h in range(10, 18)]
    assert found[-1].ends_at == at(18, day=7)
    assert found[0].starts_at.utcoffset() == timedelta(hours=5, minutes=30)
    later = await slots(db, org, now=at(10, 1, day=7), days=1, limit=100)
    assert later[0].starts_at == at(13, day=7)  # 12:00 is under two hours away
    exact = await slots(db, org, now=at(10, day=7), days=1, limit=100)
    assert exact[0].starts_at == at(12, day=7)

    await run(owner, "UPDATE organizations SET visit_minutes = 90 WHERE id = :o", o=org.id)
    found = await slots(db, org, days=1, limit=100)
    assert [s.starts_at.strftime("%H:%M") for s in found] == [
        "10:00",
        "11:30",
        "13:00",
        "14:30",
        "16:00",
    ]


async def test_slots_are_spread_closed_days_skipped_and_capped_at_30_days(db, setup, owner):
    org, _, _ = setup
    found = await slots(db, org)
    assert [(s.starts_at.day, s.starts_at.hour) for s in found] == [
        (7, 10),
        (7, 14),
        (8, 10),
        (8, 14),
        (9, 10),
        (9, 14),
    ]
    await run(owner, "DELETE FROM visit_hours WHERE org_id = :o AND weekday = 1", o=org.id)
    assert {s.starts_at.day for s in await slots(db, org)} == {7, 9}
    far = await slots(db, org, day_from=date(2030, 2, 4), days=1000, limit=1000)
    assert max(s.starts_at for s in far) <= NOW + timedelta(days=30)
    assert await slots(db, org, day_from=date(2031, 1, 1)) == []
    assert await slots(db, org, day_from=date(2020, 1, 1)) == []


async def test_busy_and_assigned_salesperson(db, setup, owner):
    org, lead, home = setup
    await book(db, org, lead, home, at(10))
    free = await slots(db, org, day_from=date(2030, 1, 8), days=1, limit=100)
    assert at(10) not in [s.starts_at for s in free]

    second = await add_user(owner, org)
    free = await slots(db, org, day_from=date(2030, 1, 8), days=1, limit=100)
    assert at(10) in [s.starts_at for s in free]
    # The lead's own salesperson is busy, so this lead is not offered the time.
    mine = await slots(db, org, day_from=date(2030, 1, 8), days=1, limit=100, lead_id=lead)
    assert at(10) not in [s.starts_at for s in mine]
    other = await add_lead(owner, org, assigned=second)
    theirs = await slots(db, org, day_from=date(2030, 1, 8), days=1, limit=100, lead_id=other)
    assert at(10) in [s.starts_at for s in theirs]


async def test_nobody_takes_visits(db, setup, owner):
    org, lead, home = setup
    await run(owner, "UPDATE users SET active = false WHERE id = :u", u=org.sales_id)
    assert await slots(db, org) == []
    await refused("slot_taken", book(db, org, lead, home, at(10)))


async def test_booking_updates_lead_and_records_one_activity(db, setup, owner):
    org, lead, home = setup
    visit = await book(db, org, lead, home, at(11).astimezone(UTC))
    assert visit.starts_at == at(11) and visit.ends_at == at(12)
    assert visit.starts_at.utcoffset() == timedelta(hours=5, minutes=30)
    assert visit.assigned_user_id == org.sales_id and visit.status == "booked"
    assert visit.reference.startswith("V-") and visit.reference[2:].isdigit()
    assert len(visit.reference) == 6
    [(status, assigned)] = await run(
        owner, "SELECT status, assigned_user_id FROM leads WHERE id = :l", l=lead
    )
    assert (status, assigned) == ("visit_scheduled", org.sales_id)
    assert await count(owner, "activities", org) == 1


@pytest.mark.parametrize("status", ["converted", "lost", "do_not_contact"])
async def test_booking_leaves_closed_statuses_and_do_not_contact_may_book(db, setup, owner, status):
    org, _, home = setup
    lead = await add_lead(owner, org, status=status, do_not_contact=NOW)
    await book(db, org, lead, home, at(11))
    [(after,)] = await run(owner, "SELECT status FROM leads WHERE id = :l", l=lead)
    assert after == status


@pytest.mark.parametrize(
    "starts_at",
    [
        at(11).replace(tzinfo=None),  # naive
        at(10, day=6),  # past
        at(9, day=7),  # under two hours
        at(10, 30),  # off grid
        at(9),  # before opening
        at(18),  # would end after closing
        datetime(2030, 3, 1, 10, tzinfo=IST),  # over 30 days
        at(10).replace(second=1),
    ],
)
async def test_invalid_slots_are_refused(db, setup, starts_at):
    org, lead, home = setup
    await refused("invalid_slot", book(db, org, lead, home, starts_at))


async def test_closed_day_is_refused(db, setup, owner):
    org, lead, home = setup
    await run(owner, "DELETE FROM visit_hours WHERE org_id = :o AND weekday = 1", o=org.id)
    await refused("invalid_slot", book(db, org, lead, home, at(11)))


@pytest.mark.parametrize("flags", [{"published": False}, {"available": False}])
async def test_unavailable_property(db, setup, owner, flags):
    org, lead, _ = setup
    home = await add_property(owner, org, **flags)
    await refused("property_unavailable", book(db, org, lead, home, at(11)))


async def test_already_booked_names_the_time(db, setup, owner):
    org, lead, home = setup
    await book(db, org, lead, home, at(11))
    error = await refused("already_booked", book(db, org, lead, home, at(14)))
    assert "Tue 8 Jan at 11:00" in error.message
    await book(db, org, lead, await add_property(owner, org), at(14))


async def test_assigned_user_else_least_loaded(db, setup, owner):
    org, lead, home = setup
    second = await add_user(owner, org)
    await add_user(owner, org, takes_visits=False)
    await add_user(owner, org, active=False)
    first = await book(db, org, lead, home, at(10))
    assert first.assigned_user_id == org.sales_id  # tie: the longest-standing user
    other = await book(db, org, await add_lead(owner, org), home, at(12))
    assert other.assigned_user_id == second  # fewer visits that day
    again = await book(db, org, lead, await add_property(owner, org), at(14))
    assert again.assigned_user_id == org.sales_id  # the lead's own salesperson


async def test_same_key_returns_the_original(db, setup, owner):
    org, lead, home = setup
    first = await book(db, org, lead, home, at(11), key="k1")
    again = await book(db, org, lead, home, at(11), key="k1", now=at(12))
    assert again == first
    assert await count(owner, "visits", org) == 1
    assert await count(owner, "activities", org) == 1
    await refused("idempotency_conflict", book(db, org, lead, home, at(12), key="k1"))
    other = await add_lead(owner, org)
    await refused("idempotency_conflict", book(db, org, other, home, at(11), key="k1"))


async def test_same_key_at_once_gives_one_visit(db, setup, owner):
    org, lead, home = setup
    results = await asyncio.gather(*(book(db, org, lead, home, at(11), key="k") for _ in range(5)))
    assert all(result == results[0] for result in results)
    assert await count(owner, "visits", org) == 1
    assert await count(owner, "activities", org) == 1


@pytest.mark.parametrize("people", [1, 2])
async def test_concurrent_bookings_of_one_slot(db, setup, owner, people):
    org, _, home = setup
    for _ in range(people - 1):
        await add_user(owner, org)
    leads = [await add_lead(owner, org) for _ in range(10)]
    results = await asyncio.gather(
        *(book(db, org, lead, home, at(11)) for lead in leads), return_exceptions=True
    )
    won = [r for r in results if isinstance(r, visits.Visit)]
    lost = [r for r in results if isinstance(r, DomainError) and r.code == "slot_taken"]
    assert (len(won), len(lost)) == (people, 10 - people)
    assert len({visit.assigned_user_id for visit in won}) == people
    assert await count(owner, "visits", org) == people
    assert await count(owner, "activities", org) == people


async def test_reference_collision_retries_and_widens(db, setup, owner, monkeypatch):
    org, lead, home = setup
    monkeypatch.setattr(visits.secrets, "randbelow", lambda n: 0)
    first = await book(db, org, lead, home, at(11))
    second = await book(db, org, await add_lead(owner, org), home, at(12))
    assert (first.reference, second.reference) == ("V-1000", "V-10000")


async def test_cancel_frees_the_slot(db, setup, owner):
    org, lead, home = setup
    visit = await book(db, org, lead, home, at(11))
    async with db.tenant(org.id) as connection:
        cancelled = await visits.cancel_visit(connection, org.id, SYSTEM, visit.id, NOW)
        await visits.cancel_visit(connection, org.id, SYSTEM, visit.id, NOW)
    assert cancelled.status == "cancelled"
    assert await count(owner, "activities", org) == 2
    await book(db, org, await add_lead(owner, org), home, at(11))


async def test_cancelling_the_last_visit_takes_back_the_lead_status(db, setup, owner):
    org, lead, home = setup

    async def status():
        [(value,)] = await run(owner, "SELECT status FROM leads WHERE id = :l", l=lead)
        return value

    async def cancel(visit):
        async with db.tenant(org.id) as connection:
            await visits.cancel_visit(connection, org.id, SYSTEM, visit.id, NOW)

    first = await book(db, org, lead, home, at(11))
    second = await book(db, org, lead, await add_property(owner, org), at(14))
    await cancel(first)
    assert await status() == "visit_scheduled"  # one visit is still booked
    await cancel(second)
    assert await status() == "qualified"

    third = await book(db, org, lead, home, at(11))
    await run(owner, "UPDATE leads SET status = 'nurturing' WHERE id = :l", l=lead)
    await cancel(third)
    assert await status() == "nurturing"  # a status set by a person is kept


async def test_outcome_only_after_start(db, setup, owner):
    org, lead, home = setup
    visit = await book(db, org, lead, home, at(11))

    async def mark(outcome, now):
        async with db.tenant(org.id) as connection:
            return await visits.set_outcome(connection, org.id, SYSTEM, visit.id, outcome, now)

    await refused("too_early", mark("attended", at(10, 59)))
    await refused("invalid_outcome", mark("cancelled", at(12)))
    assert (await mark("no_show", at(11))).status == "no_show"
    assert (await mark("attended", at(12))).status == "attended"
    async with db.tenant(org.id) as connection:
        with pytest.raises(DomainError, match="booked"):
            await visits.cancel_visit(connection, org.id, SYSTEM, visit.id, at(12))


async def test_reschedule_moves_once(db, setup, owner):
    org, lead, home = setup
    old = await book(db, org, lead, home, at(11), key="first")

    async def move():
        async with db.tenant(org.id) as connection:
            return await visits.reschedule_visit(
                connection, org.id, SYSTEM, old.id, at(14), "move", NOW
            )

    new = await move()
    assert new.starts_at == at(14) and new.id != old.id
    assert await move() == new
    rows = await run(owner, "SELECT status FROM visits WHERE org_id = :o", o=org.id)
    assert sorted(r.status for r in rows) == ["booked", "cancelled"]


@pytest.mark.parametrize(("target", "code"), [(at(10, 30), "invalid_slot"), (at(15), "slot_taken")])
async def test_failed_reschedule_keeps_the_old_visit(db, setup, owner, target, code):
    org, lead, home = setup
    old = await book(db, org, lead, home, at(11))
    await book(db, org, await add_lead(owner, org), home, at(15))
    before = await count(owner, "activities", org)
    # The caller handles the error and commits: the cancellation must still be undone.
    async with db.tenant(org.id) as connection:
        await refused(
            code,
            visits.reschedule_visit(connection, org.id, SYSTEM, old.id, target, "move", NOW),
        )
    [(status,)] = await run(owner, "SELECT status FROM visits WHERE id = :v", v=old.id)
    assert status == "booked"
    assert await count(owner, "activities", org) == before


async def test_list_visits(db, setup, owner):
    org, lead, home = setup
    second = await add_user(owner, org)
    late = await book(db, org, lead, home, at(14))
    early = await book(db, org, await add_lead(owner, org, assigned=second), home, at(10))
    async with db.tenant(org.id) as connection:
        both = await visits.list_visits(connection, org.id, at(0), at(23))
        assert [v.id for v in both] == [early.id, late.id]
        mine = await visits.list_visits(connection, org.id, at(0), at(23), second)
        assert [v.id for v in mine] == [early.id]
        assert await visits.list_visits(connection, org.id, at(15), at(23)) == []


async def test_london_across_dst(db, setup, owner):
    org, lead, home = setup
    await run(owner, "UPDATE organizations SET timezone = 'Europe/London' WHERE id = :o", o=org.id)
    now = datetime(2030, 3, 29, 8, tzinfo=UTC)
    found = await slots(db, org, now=now, day_from=date(2030, 3, 30), days=2, limit=100)
    first = {s.starts_at.day: s for s in reversed(found)}
    assert first[30].starts_at.astimezone(UTC).hour == 10  # GMT
    assert first[31].starts_at.astimezone(UTC).hour == 9  # BST
    assert first[30].starts_at.hour == first[31].starts_at.hour == 10
    assert len(found) == 16
    assert all(s.ends_at - s.starts_at == timedelta(hours=1) for s in found)
    await refused(
        "invalid_slot",
        book(db, org, lead, home, datetime(2030, 3, 31, 17, tzinfo=UTC), now=now),
    )
    visit = await book(db, org, lead, home, datetime(2030, 3, 31, 9, tzinfo=UTC), now=now)
    assert visit.starts_at.hour == 10 and visit.starts_at.utcoffset() == timedelta(hours=1)


async def test_cross_tenant_access_fails(db, setup, make_org, owner):
    org, lead, home = setup
    other = await make_org()
    visit = await book(db, org, lead, home, at(11))
    their_lead = await add_lead(owner, other)
    their_home = await add_property(owner, other)
    with pytest.raises(NotFound):
        await book(db, other, lead, their_home, at(12))
    with pytest.raises(NotFound):
        await book(db, other, their_lead, home, at(12))
    with pytest.raises(NotFound):
        await slots(db, other, lead_id=lead)
    async with db.tenant(other.id) as connection:
        for work in (
            visits.cancel_visit(connection, other.id, SYSTEM, visit.id, NOW),
            visits.set_outcome(connection, other.id, SYSTEM, visit.id, "attended", at(12)),
            visits.reschedule_visit(connection, other.id, SYSTEM, visit.id, at(14), "x", NOW),
        ):
            await refused("not_found", work)
        assert await visits.list_visits(connection, other.id, at(0), at(23)) == []
