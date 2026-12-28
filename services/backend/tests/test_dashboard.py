"""The dashboard's counts and lists."""

# The imported fixtures are used by name.
# ruff: noqa: F401, F811

from datetime import UTC, datetime, timedelta

from fakes import rows
from summary_helpers import make_call
from test_api_crm import NOW, app, book, make_client, make_property, make_side, new_lead, side

# NOW is 09:30 on 1 March in India, so that day began at 18:30 UTC on 28 February.
MIDNIGHT = datetime(2027, 2, 28, 18, 30, tzinfo=UTC)


async def stamp(owner, table, column, row_id, moment):
    await rows(owner, f"UPDATE {table} SET {column} = :at WHERE id = :id", at=moment, id=row_id)


async def test_empty(side):
    body = (await side.sales.get("/api/dashboard")).json()
    zero = {"calls": 0, "new_leads": 0, "visits_booked": 0}
    assert body == {
        "today": zero,
        "last_7_days": zero,
        "daily": [{"date": f"2027-02-{day}", **zero} for day in range(23, 29)]
        + [{"date": "2027-03-01", **zero}],
        "open_followups": 0,
        "overdue_followups": 0,
        "leads_by_status": dict.fromkeys(
            ("new", "contacted", "qualified", "visit_scheduled", "nurturing", "converted", "lost",
             "do_not_contact"),
            0,
        ),
        "upcoming_visits": [],
        "recent_calls": [],
    }  # fmt: skip


async def test_counts_by_the_organisations_day(db, side, owner):
    moments = [
        MIDNIGHT,  # today
        MIDNIGHT - timedelta(seconds=1),  # yesterday, though the same UTC day
        MIDNIGHT - timedelta(days=6),  # the first of the last 7 days
        MIDNIGHT - timedelta(days=6, seconds=1),
    ]
    made = []
    for moment in moments:
        call_id, lead_id = await make_call(db, side.org)
        await stamp(owner, "calls", "started_at", call_id, moment)
        await stamp(owner, "leads", "created_at", lead_id, moment)
        made.append(call_id)
    home = await make_property(side)
    lead = await new_lead(side.sales)
    await stamp(owner, "leads", "created_at", lead["id"], MIDNIGHT)
    booked = (await book(side.sales, lead["id"], home["id"])).json()
    await stamp(owner, "visits", "created_at", booked["id"], MIDNIGHT)
    other = await new_lead(side.sales)
    await stamp(owner, "leads", "created_at", other["id"], MIDNIGHT - timedelta(days=30))
    dropped = (await book(side.sales, other["id"], home["id"], "2027-03-02T15:00:00+05:30")).json()
    await stamp(owner, "visits", "created_at", dropped["id"], MIDNIGHT)
    assert (await side.sales.post(f"/api/visits/{dropped['id']}/cancel")).status_code == 200
    for due in (NOW - timedelta(hours=1), NOW + timedelta(hours=1)):
        response = await side.sales.post(
            "/api/followups",
            json={
                "lead_id": lead["id"],
                "kind": "callback" if due > NOW else "confirm_details",
                "reason": "Call",
                "due_at": due.isoformat(),
            },
        )
        assert response.status_code == 201

    body = (await side.sales.get("/api/dashboard")).json()
    assert body["today"] == {"calls": 1, "new_leads": 2, "visits_booked": 1}
    assert body["last_7_days"] == {"calls": 3, "new_leads": 4, "visits_booked": 1}
    empty = {"calls": 0, "new_leads": 0, "visits_booked": 0}
    assert body["daily"] == [
        {"date": "2027-02-23", "calls": 1, "new_leads": 1, "visits_booked": 0},
        *({"date": f"2027-02-{day}", **empty} for day in range(24, 28)),
        # One second before midnight in India belongs to the 28th.
        {"date": "2027-02-28", "calls": 1, "new_leads": 1, "visits_booked": 0},
        {"date": "2027-03-01", "calls": 1, "new_leads": 2, "visits_booked": 1},
    ]
    assert (body["open_followups"], body["overdue_followups"]) == (2, 1)
    assert body["leads_by_status"]["new"] == 4
    assert body["leads_by_status"]["visit_scheduled"] == 1
    assert body["leads_by_status"]["qualified"] == 1  # its visit was cancelled
    window = {"from": "2027-03-01T00:00:00+05:30", "to": "2027-04-01T00:00:00+05:30"}
    listed = (await side.sales.get("/api/visits", params=window)).json()["items"]
    assert body["upcoming_visits"] == [v for v in listed if v["status"] == "booked"]
    assert body["recent_calls"] == (await side.sales.get("/api/calls")).json()["items"]


async def test_lists_hold_five(db, side):
    for _ in range(6):
        await make_call(db, side.org)
    body = (await side.sales.get("/api/dashboard")).json()
    assert len(body["recent_calls"]) == 5


async def test_dashboard_is_per_organisation_and_needs_a_login(db, make_side, make_client):
    a, b = await make_side(), await make_side()
    await make_call(db, a.org)
    body = (await b.admin.get("/api/dashboard")).json()
    assert all(day["calls"] == day["new_leads"] == 0 for day in body["daily"])
    assert body["recent_calls"] == [] and body["leads_by_status"]["new"] == 0
    assert (await make_client().get("/api/dashboard")).status_code == 401
