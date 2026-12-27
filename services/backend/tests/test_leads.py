import asyncio
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import text

from app.domain.common import Actor, DomainError, NotFound
from app.domain.leads import (
    Requirements,
    assign,
    get_lead,
    get_or_create_customer,
    lead_timeline,
    list_leads,
    mark_do_not_contact,
    open_lead,
    set_name,
    set_status,
    update_requirements,
)

PHONE = "+919812345678"
AI = Actor("ai", call_id=None)
SYSTEM = Actor("system")


def user(org) -> Actor:
    return Actor("user", user_id=org.sales_id)


async def new_lead(db, org, phone=PHONE, **kwargs):
    async with db.tenant(org.id) as c:
        lead, _ = await open_lead(c, org.id, SYSTEM, phone, "manual", **kwargs)
    return lead


async def update(db, org, lead, actor, **fields):
    async with db.tenant(org.id) as c:
        return await update_requirements(c, org.id, lead.id, actor, Requirements(**fields))


async def count(db, org, table) -> int:
    async with db.tenant(org.id) as c:
        return await c.scalar(text(f"SELECT count(*) FROM {table}"))


@pytest.mark.parametrize(
    "fields",
    [
        {"bhk": 0},
        {"bhk": 11},
        {"budget_min_inr": -1},
        {"budget_max_inr": 0},
        {"property_type": "castle"},
        {"purpose": "rent"},
        {"city": "x" * 61},
        {"notes": "x" * 2001},
        {"surprise": 1},
    ],
)
def test_requirements_limits(fields):
    with pytest.raises(ValidationError):
        Requirements(**fields)


async def test_blank_name_never_replaces_a_name(db, make_org):
    org = await make_org()
    async with db.tenant(org.id) as c:
        first = await get_or_create_customer(c, org.id, "09812345678", "Asha")
        again = await get_or_create_customer(c, org.id, PHONE, "  ")
        renamed = await get_or_create_customer(c, org.id, PHONE, "Asha Rao")
    assert (again.id, again.name, renamed.name) == (first.id, "Asha", "Asha Rao")


async def test_open_lead_returns_the_open_lead_until_it_is_closed(db, make_org):
    org = await make_org()
    async with db.tenant(org.id) as c:
        first, created = await open_lead(
            c, org.id, SYSTEM, PHONE, "web", name="Asha", source_reference="form-1"
        )
        same, again = await open_lead(c, org.id, AI, "098123 45678", "inbound_call", name="Other")
    assert (created, again, same.id, same.name) == (True, False, first.id, "Asha")
    assert (first.status, first.source, first.source_reference) == ("new", "web", "form-1")
    for closed in ("converted", "lost"):
        async with db.tenant(org.id) as c:
            current, _ = await open_lead(c, org.id, SYSTEM, PHONE, "manual")
            await set_status(c, org.id, current.id, user(org), closed)
            fresh, created = await open_lead(c, org.id, SYSTEM, PHONE, "manual")
        assert created and fresh.id != current.id
    assert await count(db, org, "customers") == 1


async def test_open_lead_rejects_unknown_source_and_bad_phone(db, make_org):
    org = await make_org()
    for phone, source, code in ((PHONE, "fax", "invalid_source"), ("12", "web", "invalid_phone")):
        with pytest.raises(DomainError) as caught:
            async with db.tenant(org.id) as c:
                await open_lead(c, org.id, SYSTEM, phone, source)
        assert caught.value.code == code


@pytest.mark.parametrize("existing_customer", [False, True])
async def test_simultaneous_calls_make_one_customer_and_one_lead(db, make_org, existing_customer):
    org = await make_org()
    if existing_customer:
        async with db.tenant(org.id) as c:
            await get_or_create_customer(c, org.id, PHONE)

    async def call():
        async with db.tenant(org.id) as c:
            lead, created = await open_lead(c, org.id, AI, PHONE, "inbound_call")
            await asyncio.sleep(0.2)  # Keep the transaction open so the two really overlap.
            return lead.id, created

    results = await asyncio.gather(call(), call())
    assert results[0][0] == results[1][0]
    assert sorted(created for _, created in results) == [False, True]
    assert await count(db, org, "customers") == 1
    assert await count(db, org, "leads") == 1


async def test_only_set_fields_change_and_provenance_is_recorded(db, make_org):
    org = await make_org()
    lead = await new_lead(db, org)
    call_id = uuid4()
    await update(db, org, lead, Actor("ai", call_id=call_id), city="Pune", bhk=2)
    result = await update(db, org, lead, user(org), bhk=3)
    assert (result.changed, result.lead.city, result.lead.bhk) == (["bhk"], "Pune", 3)
    sources = result.lead.field_sources
    assert (sources["city"]["source"], sources["city"]["call_id"]) == ("ai_call", str(call_id))
    assert sources["bhk"]["source"] == "user" and sources["bhk"]["at"]
    cleared = await update(db, org, lead, user(org), city=None)
    assert (cleared.lead.city, cleared.lead.bhk) == (None, 3)


async def test_ai_cannot_overwrite_what_a_person_entered(db, make_org):
    org = await make_org()
    lead = await new_lead(db, org)
    await update(db, org, lead, user(org), bhk=3, city="Pune")
    result = await update(db, org, lead, AI, bhk=2, city=None, locality="Wakad")
    assert sorted(result.skipped) == ["bhk", "city"]
    assert (result.lead.bhk, result.lead.city, result.lead.locality) == (3, "Pune", "Wakad")
    assert result.lead.field_sources["bhk"]["source"] == "user"
    same = await update(db, org, lead, AI, bhk=3)
    assert same.skipped == [] and same.lead.field_sources["bhk"]["source"] == "user"


async def test_budget_is_checked_against_stored_values(db, make_org):
    org = await make_org()
    lead = await new_lead(db, org)
    await update(db, org, lead, AI, budget_max_inr=8_000_000)
    with pytest.raises(DomainError) as caught:
        await update(db, org, lead, AI, budget_min_inr=9_000_000)
    assert caught.value.code == "invalid_budget"
    both = await update(db, org, lead, AI, budget_min_inr=9_000_000, budget_max_inr=9_500_000)
    assert both.lead.budget_min_inr == 9_000_000


async def test_status_follows_what_is_known(db, make_org):
    org = await make_org()
    lead = await new_lead(db, org)
    partial = await update(db, org, lead, AI, city="Pune", budget_max_inr=8_000_000)
    assert partial.lead.status == "contacted"
    done = await update(db, org, lead, user(org), property_type="apartment")
    assert done.lead.status == "qualified"
    other = await new_lead(db, org, "+919812345679")
    by_system = await update(db, org, other, SYSTEM, city="Pune", budget_max_inr=8_000_000, bhk=2)
    assert by_system.lead.status == "new"
    by_ai = await update(db, org, other, AI, city="Pune", budget_max_inr=8_000_000, bhk=2)
    assert by_ai.lead.status == "qualified"


async def test_update_records_one_activity_with_old_and_new(db, make_org):
    org = await make_org()
    lead = await new_lead(db, org)
    await update(db, org, lead, AI, city="Pune")
    await update(db, org, lead, user(org), city="Noida", bhk=2)
    async with db.tenant(org.id) as c:
        timeline = await lead_timeline(c, org.id, lead.id)
    assert [a.kind for a in timeline] == [
        "requirements_updated",
        "requirements_updated",
        "lead_created",
    ]
    assert timeline[0].data["old"] == {"city": "Pune", "bhk": None}
    assert timeline[0].data["new"] == {"city": "Noida", "bhk": 2}
    assert timeline[0].actor_user_id == org.sales_id
    await update(db, org, lead, user(org), city="Noida")
    async with db.tenant(org.id) as c:
        assert len(await lead_timeline(c, org.id, lead.id)) == 3


async def test_assign_only_active_users_of_this_organisation(db, owner, make_org):
    org, other = await make_org(), await make_org()
    lead = await new_lead(db, org)
    async with db.tenant(org.id) as c:
        assigned = await assign(c, org.id, lead.id, user(org), org.sales_id)
        unassigned = await assign(c, org.id, lead.id, user(org), None)
    assert (assigned.assigned_user_id, unassigned.assigned_user_id) == (org.sales_id, None)
    async with owner.begin() as c:
        await c.execute(text("UPDATE users SET active = false WHERE id = :i"), {"i": org.sales_id})
    for user_id in (org.sales_id, other.sales_id, uuid4()):
        with pytest.raises(DomainError) as caught:
            async with db.tenant(org.id) as c:
                await assign(c, org.id, lead.id, SYSTEM, user_id)
        assert caught.value.code == "invalid_assignee"


async def test_ai_may_fill_or_correct_only_its_own_name(db, make_org):
    org = await make_org()
    lead = await new_lead(db, org)
    async with db.tenant(org.id) as c:
        assert (await set_name(c, org.id, lead.id, AI, "Ravi")).lead.name == "Ravi"
        assert (await set_name(c, org.id, lead.id, AI, "Ravee")).lead.name == "Ravee"
        await set_name(c, org.id, lead.id, user(org), "Ravi Kumar")
        refused = await set_name(c, org.id, lead.id, AI, "Robbie")
    assert (refused.lead.name, refused.skipped) == ("Ravi Kumar", ["name"])
    with pytest.raises(DomainError):
        async with db.tenant(org.id) as c:
            await set_name(c, org.id, lead.id, user(org), "  ")


async def test_list_filters_search_and_pages(db, make_org):
    org = await make_org()
    first = await new_lead(db, org, "+919812345671", name="Asha Rao")
    second = await new_lead(db, org, "+919812345672", name="Ravi")
    third = await new_lead(db, org, "+919812345673", name="100% Sure")
    async with db.tenant(org.id) as c:
        await set_status(c, org.id, second.id, user(org), "nurturing")
        await assign(c, org.id, first.id, user(org), org.sales_id)

        async def ids(**kwargs):
            return [item.id for item in (await list_leads(c, org.id, **kwargs)).items]

        assert await ids() == [third.id, second.id, first.id]
        assert await ids(status="nurturing") == [second.id]
        assert await ids(assigned_user_id=org.sales_id) == [first.id]
        assert await ids(search="asha") == [first.id]
        assert await ids(search="098123 45672") == [second.id]
        assert await ids(search="%") == [third.id]
        assert await ids(search="_") == []
        page = await list_leads(c, org.id, limit=2)
        rest = await list_leads(c, org.id, limit=2, cursor=page.next_cursor)
        assert [i.id for i in page.items + rest.items] == [third.id, second.id, first.id]
        assert rest.next_cursor is None
        assert len((await list_leads(c, org.id, limit=10_000)).items) == 3
        with pytest.raises(DomainError):
            await list_leads(c, org.id, cursor="nonsense")


async def test_do_not_contact(db, make_org):
    org = await make_org()
    lead = await new_lead(db, org)
    async with db.tenant(org.id) as c:
        for kind in ("callback", "human_requested"):
            await c.execute(
                text(
                    "INSERT INTO followups (org_id, lead_id, kind, reason, due_at)"
                    " VALUES (:org, :lead, :kind, 'r', now())"
                ),
                {"org": org.id, "lead": lead.id, "kind": kind},
            )
        await mark_do_not_contact(c, org.id, lead.customer_id, user(org))
        followups = dict((await c.execute(text("SELECT kind, status FROM followups"))).all())
        stopped = await get_lead(c, org.id, lead.id)
        inbound, created = await open_lead(c, org.id, AI, PHONE, "inbound_call")
    assert followups == {"callback": "suppressed", "human_requested": "open"}
    assert stopped.status == "do_not_contact" and stopped.do_not_contact_at
    assert (created, inbound.id) == (False, lead.id)
    assert inbound.do_not_contact_at == stopped.do_not_contact_at
    async with db.tenant(org.id) as c:
        await set_status(c, org.id, lead.id, user(org), "lost")
        later, created = await open_lead(c, org.id, AI, PHONE, "inbound_call")
    assert created and later.status == "do_not_contact" and later.do_not_contact_at


async def test_setting_the_status_do_not_contact_flags_the_customer(db, make_org):
    org = await make_org()
    lead = await new_lead(db, org)
    async with db.tenant(org.id) as c:
        result = await set_status(c, org.id, lead.id, user(org), "do_not_contact")
    assert result.do_not_contact_at


async def test_another_organisation_cannot_see_or_change_a_lead(db, make_org):
    org, other = await make_org(), await make_org()
    lead = await new_lead(db, org, name="Asha")
    attempts = [
        lambda c: get_lead(c, other.id, lead.id),
        lambda c: update_requirements(c, other.id, lead.id, AI, Requirements(bhk=2)),
        lambda c: set_status(c, other.id, lead.id, SYSTEM, "lost"),
        lambda c: set_name(c, other.id, lead.id, SYSTEM, "x"),
        lambda c: assign(c, other.id, lead.id, SYSTEM, other.sales_id),
        lambda c: lead_timeline(c, other.id, lead.id),
        lambda c: mark_do_not_contact(c, other.id, lead.customer_id, SYSTEM),
        # Even with the right org_id in the query, row-level security hides it.
        lambda c: get_lead(c, org.id, lead.id),
    ]
    for attempt in attempts:
        with pytest.raises(NotFound):
            async with db.tenant(other.id) as c:
                await attempt(c)
    async with db.tenant(other.id) as c:
        assert (await list_leads(c, other.id)).items == []
    async with db.tenant(org.id) as c:
        assert await get_lead(c, org.id, lead.id) == lead
