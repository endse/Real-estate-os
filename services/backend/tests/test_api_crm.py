"""The CRM routes: leads, properties, visits, follow-ups and calls."""

import secrets
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import text

from app.api.main import create_app
from app.domain import auth, calls
from app.domain.common import Actor
from app.settings import Settings

PASSWORD = "correct-horse-battery"
CSRF = {"X-Requested-With": "realestate-os"}
NOW = datetime(2027, 3, 1, 4, 0, tzinfo=UTC)  # 09:30 in India
SLOT = "2027-03-02T11:00:00+05:30"
LATER_SLOT = "2027-03-02T14:00:00+05:30"
HEADER = "external_ref,name,city,locality,property_type,price,bhk\n"
CSV = HEADER + "A1,One,Pune,Wakad,apartment,85 lakh,2\nA2,Two,Pune,Baner,apartment,95 lakh,3\n"


@pytest.fixture
def app(db):
    application = create_app(Settings(_env_file=None, cookie_secure=True, database_url=None), db)
    application.state.clock = lambda: NOW
    return application


@pytest.fixture
async def make_client(app):
    clients = []

    def make() -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://test", headers=CSRF
        )
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.aclose()


@pytest.fixture
def make_side(db, make_org, make_client):
    """An organisation with a signed-in admin and salesperson."""

    async def make():
        org = await make_org()
        signed_in = {}
        for role in ("admin", "sales"):
            email = f"{secrets.token_hex(8)}@example.test"
            async with db.tenant(org.id) as connection:
                user = await auth.create_user(
                    connection,
                    org.id,
                    Actor("system"),
                    email=email,
                    full_name=f"Test {role}",
                    password=PASSWORD,
                    role=role,
                    takes_visits=False,
                )
            client = make_client()
            response = await client.post(
                "/api/auth/login", json={"email": email, "password": PASSWORD}
            )
            assert response.status_code == 200
            signed_in[role] = (client, str(user.id))
        return Side(org, *signed_in["admin"], *signed_in["sales"])

    return make


class Side:
    def __init__(self, org, admin, admin_id, sales, sales_id) -> None:
        self.org = org
        self.admin, self.admin_id = admin, admin_id
        self.sales, self.sales_id = sales, sales_id


@pytest.fixture
async def side(make_side):
    return await make_side()


def phone() -> str:
    return "+9198" + "".join(secrets.choice("0123456789") for _ in range(8))


async def new_lead(client, **extra) -> dict:
    response = await client.post("/api/leads", json={"phone": phone(), **extra})
    assert response.status_code == 201, response.text
    return response.json()["lead"]


async def upload(client, content: str, query: str = "") -> httpx.Response:
    return await client.post(
        f"/api/properties/import{query}",
        files={"file": ("listings.csv", content.encode(), "text/csv")},
    )


async def listings(client) -> list[dict]:
    return (await client.get("/api/properties")).json()["items"]


async def make_property(side) -> dict:
    assert (await upload(side.admin, CSV, "?publish=true")).status_code == 200
    return (await listings(side.admin))[0]


async def book(client, lead_id, property_id, starts_at=SLOT, key=None) -> httpx.Response:
    return await client.post(
        "/api/visits",
        json={"lead_id": lead_id, "property_id": property_id, "starts_at": starts_at},
        headers={"Idempotency-Key": key or secrets.token_hex(8)},
    )


async def make_call(db, side, lead_id) -> str:
    async with db.tenant(side.org.id) as connection:
        call = await calls.start_call(
            connection,
            side.org.id,
            "exotel",
            secrets.token_hex(12),
            "inbound",
            "gemini_live",
            "model",
            lead_id=uuid.UUID(lead_id),
            started_at=NOW,
        )
        await calls.finish_call(
            connection,
            side.org.id,
            call.id,
            "completed",
            "caller_hung_up",
            NOW + timedelta(seconds=65),
            None,
            None,
            [calls.Turn("caller", "Hello"), calls.Turn("agent", "Namaste")],
        )
    return str(call.id)


def assert_nothing_private(response: httpx.Response) -> None:
    for word in ("org_id", "idempotency", "hash", "password"):
        assert word not in response.text


# Every route needs a session.


ROUTES = [
    ("GET", "/api/leads"),
    ("POST", "/api/leads"),
    ("GET", "/api/leads/{id}"),
    ("PATCH", "/api/leads/{id}"),
    ("POST", "/api/leads/{id}/do-not-contact"),
    ("GET", "/api/leads/{id}/matches"),
    ("GET", "/api/properties"),
    ("GET", "/api/properties/{id}"),
    ("POST", "/api/properties/import"),
    ("PATCH", "/api/properties/{id}"),
    ("POST", "/api/properties/{id}/verify-price"),
    ("GET", "/api/visits"),
    ("GET", "/api/visits/slots"),
    ("POST", "/api/visits"),
    ("POST", "/api/visits/{id}/cancel"),
    ("POST", "/api/visits/{id}/reschedule"),
    ("POST", "/api/visits/{id}/outcome"),
    ("GET", "/api/followups"),
    ("POST", "/api/followups"),
    ("POST", "/api/followups/{id}/complete"),
    ("GET", "/api/calls"),
    ("GET", "/api/calls/{id}"),
    ("GET", "/api/calls/{id}/recording"),
]


@pytest.mark.parametrize(("method", "path"), ROUTES)
async def test_every_route_needs_a_session(make_client, method, path):
    response = await make_client().request(method, path.format(id=uuid.uuid4()), json={})
    assert response.status_code == 401, response.text


# Leads


async def test_lead_create_list_and_detail(db, side):
    number = phone()
    body = {"phone": number, "name": "Asha Rao"}
    created = await side.sales.post("/api/leads", json=body)
    assert created.status_code == 201
    assert_nothing_private(created)
    lead = created.json()["lead"]
    assert created.json()["created"] is True
    assert (lead["phone_e164"], lead["name"], lead["source"]) == (number, "Asha Rao", "manual")
    assert lead["created_at"].endswith("+05:30")
    assert lead["field_sources"]["name"]["source"] == "user"

    again = await side.sales.post("/api/leads", json={"phone": number})
    assert again.status_code == 200
    assert again.json()["created"] is False and again.json()["lead"]["id"] == lead["id"]

    for query in ("", "?search=asha", f"?search={number[-6:]}", "?status=new&limit=1"):
        items = (await side.sales.get(f"/api/leads{query}")).json()["items"]
        assert [item["id"] for item in items] == [lead["id"]], query
    assert (await side.sales.get("/api/leads?assigned_user_id=me")).json()["items"] == []

    call_id = await make_call(db, side, lead["id"])
    home = await make_property(side)
    assert (await book(side.sales, lead["id"], home["id"])).status_code == 201
    followup = {
        "lead_id": lead["id"],
        "kind": "callback",
        "reason": "Ring back",
        "due_at": (NOW - timedelta(hours=1)).isoformat(),
    }
    assert (await side.sales.post("/api/followups", json=followup)).status_code == 201

    detail = await side.sales.get(f"/api/leads/{lead['id']}")
    assert detail.status_code == 200
    assert_nothing_private(detail)
    data = detail.json()
    assert data["lead"]["id"] == lead["id"]
    assert data["timeline"][-1]["kind"] == "lead_created"
    assert [call["id"] for call in data["calls"]] == [call_id]
    assert data["calls"][0]["started_at"] == "2027-03-01T09:30:00+05:30"
    assert [visit["starts_at"] for visit in data["visits"]] == [SLOT]
    assert [(f["reason"], f["overdue"]) for f in data["followups"]] == [("Ring back", True)]


async def test_lead_list_pages(side):
    ids = [(await new_lead(side.sales))["id"] for _ in range(3)]
    first = (await side.sales.get("/api/leads?limit=2")).json()
    second = (
        await side.sales.get("/api/leads", params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    assert [item["id"] for item in first["items"] + second["items"]] == ids[::-1]
    assert second["next_cursor"] is None


async def test_lead_patch_changes_everything_together(side):
    lead = await new_lead(side.sales)
    patch = {
        "name": "Ravi",
        "requirements": {"city": "Pune", "bhk": 2, "budget_max_inr": 9_000_000},
        "status": "nurturing",
        "assigned_user_id": side.sales_id,
    }
    response = await side.admin.patch(f"/api/leads/{lead['id']}", json=patch)
    assert response.status_code == 200, response.text
    data = response.json()
    assert (data["name"], data["city"], data["bhk"], data["status"]) == (
        "Ravi",
        "Pune",
        2,
        "nurturing",
    )
    assert data["assigned_user_id"] == side.sales_id
    mine = (await side.sales.get("/api/leads?assigned_user_id=me")).json()["items"]
    assert [item["id"] for item in mine] == [lead["id"]]
    unassigned = await side.admin.patch(f"/api/leads/{lead['id']}", json={"assigned_user_id": None})
    assert unassigned.json()["assigned_user_id"] is None


@pytest.mark.parametrize(
    "bad",
    [
        {"requirements": {"budget_min_inr": 9_000_000, "budget_max_inr": 1_000_000}},
        {"assigned_user_id": str(uuid.uuid4())},
    ],
)
async def test_lead_patch_is_all_or_nothing(side, bad):
    lead = await new_lead(side.sales, name="Before")
    before = (await side.admin.get(f"/api/leads/{lead['id']}")).json()
    patch = {"name": "After", "status": "lost", **bad}
    response = await side.admin.patch(f"/api/leads/{lead['id']}", json=patch)
    assert response.status_code == 422, response.text
    assert (await side.admin.get(f"/api/leads/{lead['id']}")).json() == before


async def test_sales_may_only_assign_to_themself(side):
    lead = await new_lead(side.sales)
    url = f"/api/leads/{lead['id']}"
    for value in (side.admin_id, None):
        refused = await side.sales.patch(url, json={"name": "No", "assigned_user_id": value})
        assert refused.status_code == 403
    assert (await side.sales.get(url)).json()["lead"]["name"] is None
    taken = await side.sales.patch(url, json={"assigned_user_id": side.sales_id})
    assert taken.status_code == 200 and taken.json()["assigned_user_id"] == side.sales_id


async def test_do_not_contact_and_matches(side):
    lead = await new_lead(side.sales)
    await make_property(side)
    await side.sales.patch(
        f"/api/leads/{lead['id']}",
        json={"requirements": {"city": "Pune", "bhk": 2, "budget_max_inr": 9_000_000}},
    )
    matches = await side.sales.get(f"/api/leads/{lead['id']}/matches")
    assert matches.status_code == 200
    assert_nothing_private(matches)
    assert [m["property"]["external_ref"] for m in matches.json()["results"]] == ["A1"]
    assert matches.json()["closest"] is None

    flagged = await side.sales.post(f"/api/leads/{lead['id']}/do-not-contact")
    assert flagged.status_code == 200
    assert flagged.json()["status"] == "do_not_contact" and flagged.json()["do_not_contact_at"]


async def test_validation_errors_do_not_echo_input(side):
    lead = await new_lead(side.sales)
    secret = "SECRET-INPUT-7781"
    home_url = f"/api/properties/{uuid.uuid4()}"
    responses = [
        await side.sales.post("/api/leads", json={"phone": secret}),
        await side.sales.post("/api/leads", json={"phone": phone(), "org_id": secret}),
        await side.sales.patch(f"/api/leads/{lead['id']}", json={"status": secret}),
        await side.sales.patch(f"/api/leads/{lead['id']}", json={"requirements": {"bhk": secret}}),
        await side.sales.patch(f"/api/leads/{lead['id']}", json={"name": None}),
        await side.sales.get("/api/leads", params={"cursor": secret}),
        await side.sales.get("/api/calls", params={"cursor": secret}),
        await side.admin.patch(home_url, json={"published": secret}),
        await side.admin.patch(home_url, json={}),
        await side.sales.post(
            "/api/followups",
            json={"lead_id": lead["id"], "kind": secret, "reason": "x", "due_at": SLOT},
        ),
        await book(side.sales, lead["id"], secret),
    ]
    for response in responses:
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"].startswith("invalid")
        assert secret not in response.text


# Properties


async def test_import_list_change_and_verify(side):
    dry = await upload(side.admin, CSV, "?dry_run=true")
    assert dry.json() == {"dry_run": True, "rows": 2, "created": 0, "updated": 0}
    assert await listings(side.admin) == []

    done = await upload(side.admin, CSV)
    assert done.json() == {"dry_run": False, "rows": 2, "created": 2, "updated": 0}
    first, second = await listings(side.sales)
    assert (first["external_ref"], first["published"], first["price_verified_at"]) == (
        "A1",
        False,
        None,
    )
    url = f"/api/properties/{first['id']}"
    changed = await side.admin.patch(url, json={"published": True, "available": False})
    assert (changed.json()["published"], changed.json()["available"]) == (True, False)
    verified = await side.admin.post(f"{url}/verify-price")
    assert verified.json()["price_verified_at"] == "2027-03-01T09:30:00+05:30"
    one = await side.sales.get(url)
    assert one.status_code == 200 and one.json() == verified.json()
    assert_nothing_private(one)
    only = (await side.sales.get("/api/properties?published=true")).json()["items"]
    assert [item["id"] for item in only] == [first["id"]]
    page = (await side.sales.get("/api/properties?limit=1")).json()
    rest = await side.sales.get("/api/properties", params={"cursor": page["next_cursor"]})
    assert [item["id"] for item in rest.json()["items"]] == [second["id"]]


async def test_import_row_errors_import_nothing(side):
    content = CSV + "A3,Three,Pune,Wakad,castle,SECRET-PRICE,2\n"
    response = await upload(side.admin, content)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_rows"
    assert [(row["row"], row["field"]) for row in error["rows"]] == [
        (4, "property_type"),
        (4, "price"),
    ]
    assert all(row["message"] for row in error["rows"])
    assert "SECRET-PRICE" not in response.text
    assert await listings(side.admin) == []


async def test_import_refuses_bad_uploads(side):
    url = "/api/properties/import"
    for response in (
        await side.admin.post(url, json={"file": "x"}),
        await side.admin.post(url, files={"other": ("a.csv", b"x")}),
        await side.admin.post(
            url, content=b"garbage", headers={"Content-Type": "multipart/form-data"}
        ),
        await side.admin.post(
            url,
            content=b"garbage",
            headers={"Content-Type": "multipart/form-data; boundary=zz"},
        ),
        await upload(side.admin, "not,a,listing\n1,2,3\n"),
    ):
        assert response.status_code == 422, response.text
    assert await listings(side.admin) == []


async def test_import_stops_reading_a_large_upload(side):
    sent = []

    async def body():
        yield b'--zz\r\nContent-Disposition: form-data; name="file"; filename="a.csv"\r\n\r\n'
        for number in range(64):
            sent.append(number)
            yield b"x" * (256 * 1024)
        yield b"\r\n--zz--\r\n"

    response = await side.admin.post(
        "/api/properties/import",
        content=body(),
        headers={"Content-Type": "multipart/form-data; boundary=zz"},
    )
    assert response.status_code == 413, response.text
    assert response.json()["error"]["code"] == "too_large"
    assert len(sent) < 64


async def test_sales_cannot_change_listings(side):
    home = await make_property(side)
    url = f"/api/properties/{home['id']}"
    for response in (
        await upload(side.sales, CSV.replace("A1", "B1")),
        await side.sales.patch(url, json={"available": False}),
        await side.sales.post(f"{url}/verify-price"),
    ):
        assert response.status_code == 403, response.text
    assert len(await listings(side.admin)) == 2
    assert (await side.sales.get(url)).json() == home


# Visits


async def test_book_reschedule_outcome_and_cancel(app, side):
    lead = await new_lead(side.sales)
    home = await make_property(side)
    slots = await side.sales.get(
        "/api/visits/slots", params={"day": "2027-03-02", "days": 1, "lead_id": lead["id"]}
    )
    assert slots.status_code == 200
    assert len(slots.json()["items"]) == 8
    assert slots.json()["items"][1]["starts_at"] == SLOT

    key = secrets.token_hex(8)
    first = await book(side.sales, lead["id"], home["id"], key=key)
    repeat = await book(side.sales, lead["id"], home["id"], key=key)
    assert first.status_code == repeat.status_code == 201
    assert first.json() == repeat.json()
    assert_nothing_private(first)
    assert first.json()["starts_at"] == SLOT
    other = await book(side.sales, lead["id"], home["id"], LATER_SLOT, key=key)
    assert other.status_code == 409
    assert (await book(side.sales, lead["id"], home["id"], LATER_SLOT)).status_code == 409

    window = {"from": "2027-03-01T00:00:00+05:30", "to": "2027-03-08T00:00:00+05:30"}
    listed = await side.sales.get("/api/visits", params=window)
    assert [v["id"] for v in listed.json()["items"]] == [first.json()["id"]]
    assert_nothing_private(listed)
    mine = await side.sales.get("/api/visits", params={**window, "assigned_user_id": "me"})
    assert mine.json()["items"] == []

    url = f"/api/visits/{first.json()['id']}"
    move = {"starts_at": LATER_SLOT}
    assert (await side.sales.post(f"{url}/reschedule", json=move)).status_code == 422
    headers = {"Idempotency-Key": secrets.token_hex(8)}
    moved = await side.sales.post(f"{url}/reschedule", json=move, headers=headers)
    assert moved.status_code == 200, moved.text
    again = await side.sales.post(f"{url}/reschedule", json=move, headers=headers)
    assert again.json() == moved.json() and moved.json()["starts_at"] == LATER_SLOT

    url = f"/api/visits/{moved.json()['id']}"
    early = await side.sales.post(f"{url}/outcome", json={"outcome": "attended"})
    assert early.status_code == 422
    app.state.clock = lambda: NOW + timedelta(days=2)
    done = await side.sales.post(f"{url}/outcome", json={"outcome": "attended"})
    assert done.json()["status"] == "attended"
    assert (await side.sales.post(f"{url}/cancel")).status_code == 409

    app.state.clock = lambda: NOW
    second = await book(side.sales, lead["id"], home["id"])
    cancelled = await side.sales.post(f"/api/visits/{second.json()['id']}/cancel")
    assert cancelled.json()["status"] == "cancelled"


async def test_booking_needs_an_idempotency_key(side):
    lead = await new_lead(side.sales)
    home = await make_property(side)
    response = await side.sales.post(
        "/api/visits",
        json={"lead_id": lead["id"], "property_id": home["id"], "starts_at": SLOT},
    )
    assert response.status_code == 422
    assert (await side.sales.get(f"/api/leads/{lead['id']}")).json()["visits"] == []


# Follow-ups and calls


async def test_followups(side):
    lead = await new_lead(side.sales, name="Meera")
    body = {"lead_id": lead["id"], "kind": "callback", "reason": "Ring back", "due_at": SLOT}
    created = await side.sales.post("/api/followups", json=body)
    assert created.status_code == 201
    assert_nothing_private(created)
    items = (await side.sales.get("/api/followups")).json()["items"]
    assert [(i["id"], i["customer_name"], i["due_at"]) for i in items] == [
        (created.json()["id"], "Meera", SLOT)
    ]
    done = await side.sales.post(f"/api/followups/{created.json()['id']}/complete")
    assert done.status_code == 200 and done.json()["status"] == "done"
    assert (await side.sales.get("/api/followups")).json()["items"] == []


async def test_calls(db, side):
    lead = await new_lead(side.sales, name="Meera")
    ids = [await make_call(db, side, lead["id"]) for _ in range(2)]
    first = await side.sales.get("/api/calls?limit=1")
    assert first.status_code == 200
    assert_nothing_private(first)
    item = first.json()["items"][0]
    assert "transcript" not in item
    assert (item["customer_name"], item["customer_phone"]) == ("Meera", lead["phone_e164"])
    second = await side.sales.get("/api/calls", params={"cursor": first.json()["next_cursor"]})
    assert {item["id"], second.json()["items"][0]["id"]} == set(ids)

    one = await side.sales.get(f"/api/calls/{ids[0]}")
    assert one.status_code == 200
    assert_nothing_private(one)
    assert [turn["text"] for turn in one.json()["transcript"]] == ["Hello", "Namaste"]
    assert one.json()["ended_at"] == "2027-03-01T09:31:05+05:30"


# Recordings

WAV = b"RIFF" + bytes(range(256)) * 8


async def set_recording(owner, call_id: str, path: str) -> None:
    async with owner.begin() as connection:
        await connection.execute(
            text("UPDATE calls SET recording_path = :path WHERE id = :id"),
            {"path": path, "id": call_id},
        )


async def opened(owner, call_id: str) -> list[str]:
    async with owner.connect() as connection:
        rows = await connection.scalars(
            text(
                "SELECT actor_user_id::text FROM audit_logs"
                " WHERE action = 'recording.opened' AND target_id = :id"
            ),
            {"id": call_id},
        )
        return list(rows.all())


@pytest.fixture
def data_dir(app, tmp_path):
    folder = tmp_path / "data"
    (folder / "recordings").mkdir(parents=True)
    (folder / "recordings" / "one.wav").write_bytes(WAV)
    app.state.settings.data_dir = str(folder)
    return folder


@pytest.fixture
async def recorded(db, owner, side, data_dir) -> str:
    lead = await new_lead(side.sales)
    call_id = await make_call(db, side, lead["id"])
    await set_recording(owner, call_id, "recordings/one.wav")
    return call_id


async def test_recording_plays_and_is_audited(owner, side, recorded):
    url = f"/api/calls/{recorded}/recording"
    response = await side.sales.get(url)
    assert response.status_code == 200
    assert response.content == WAV
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["cache-control"] == "private, no-store"
    assert await opened(owner, recorded) == [side.sales_id]


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("bytes=0-99", WAV[:100]),
        ("bytes=100-199", WAV[100:200]),
        ("bytes=100-", WAV[100:]),
        ("bytes=-100", WAV[-100:]),
    ],
)
async def test_recording_ranges(owner, side, recorded, header, expected):
    """Any part of a recording counts as opening it, but one listener is logged once."""
    url = f"/api/calls/{recorded}/recording"
    await side.sales.get(url, headers={"Range": header})
    response = await side.sales.get(url, headers={"Range": header})
    assert response.status_code == 206
    assert response.content == expected
    assert response.headers["cache-control"] == "private, no-store"
    assert await opened(owner, recorded) == [side.sales_id]
    await side.admin.get(url, headers={"Range": header})
    assert len(await opened(owner, recorded)) == 2


async def test_call_says_whether_there_is_a_recording(db, side, recorded):
    lead = await new_lead(side.sales)
    silent = await make_call(db, side, lead["id"])
    listed = await side.sales.get("/api/calls")
    flags = {item["id"]: item["has_recording"] for item in listed.json()["items"]}
    assert flags == {recorded: True, silent: False}
    one = await side.sales.get(f"/api/calls/{recorded}")
    assert one.json()["has_recording"] is True
    detail = await side.sales.get(f"/api/leads/{lead['id']}")
    assert [call["has_recording"] for call in detail.json()["calls"]] == [False]
    for response in (listed, one, detail):
        assert "recording_path" not in response.text and "one.wav" not in response.text


async def test_recording_of_another_organisation_is_not_found(owner, make_side, recorded):
    other = await make_side()
    response = await other.admin.get(f"/api/calls/{recorded}/recording")
    assert response.status_code == 404
    assert await opened(owner, recorded) == []


@pytest.mark.parametrize(
    "stored",
    ["recordings/gone.wav", "../outside.wav", "recordings/../../outside.wav", "ABSOLUTE", None],
)
async def test_missing_or_escaping_recording_is_refused(owner, side, recorded, data_dir, stored):
    outside = data_dir.parent / "outside.wav"
    outside.write_bytes(WAV)
    await set_recording(owner, recorded, str(outside) if stored == "ABSOLUTE" else stored)
    response = await side.sales.get(f"/api/calls/{recorded}/recording")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert await opened(owner, recorded) == []
    assert (await side.sales.get(f"/api/calls/{uuid.uuid4()}/recording")).status_code == 404


# Tenant isolation


async def test_another_organisation_is_invisible(db, owner, make_side):
    ours, theirs = await make_side(), await make_side()
    lead = await new_lead(theirs.sales, name="Hidden Person")
    home = await make_property(theirs)
    visit = (await book(theirs.sales, lead["id"], home["id"])).json()
    followup = (
        await theirs.sales.post(
            "/api/followups",
            json={"lead_id": lead["id"], "kind": "callback", "reason": "x", "due_at": SLOT},
        )
    ).json()
    call_id = await make_call(db, theirs, lead["id"])
    own_lead = await new_lead(ours.sales)
    own_home = await make_property(ours)

    async def their_rows() -> list:
        async with owner.connect() as connection:
            rows = []
            for table in ("leads", "properties", "visits", "followups", "activities"):
                found = await connection.scalars(
                    text(f"SELECT t::text FROM {table} t WHERE org_id = :org ORDER BY 1"),
                    {"org": theirs.org.id},
                )
                rows.append(found.all())
            return rows

    before = await their_rows()
    admin = ours.admin
    lead_url, home_url = f"/api/leads/{lead['id']}", f"/api/properties/{home['id']}"
    visit_url = f"/api/visits/{visit['id']}"
    headers = {"Idempotency-Key": secrets.token_hex(8)}
    responses = [
        await admin.get(lead_url),
        await admin.patch(lead_url, json={"name": "Mine now"}),
        await admin.post(f"{lead_url}/do-not-contact"),
        await admin.get(f"{lead_url}/matches"),
        await admin.get(home_url),
        await admin.patch(home_url, json={"published": False}),
        await admin.post(f"{home_url}/verify-price"),
        await admin.get(f"/api/visits/slots?day=2027-03-02&lead_id={lead['id']}"),
        await book(admin, lead["id"], own_home["id"], LATER_SLOT),
        await book(admin, own_lead["id"], home["id"], LATER_SLOT),
        await admin.post(f"{visit_url}/cancel"),
        await admin.post(
            f"{visit_url}/reschedule", json={"starts_at": LATER_SLOT}, headers=headers
        ),
        await admin.post(f"{visit_url}/outcome", json={"outcome": "attended"}),
        await admin.post(
            "/api/followups",
            json={"lead_id": lead["id"], "kind": "callback", "reason": "y", "due_at": SLOT},
        ),
        await admin.post(f"/api/followups/{followup['id']}/complete"),
        await admin.get(f"/api/calls/{call_id}"),
    ]
    for response in responses:
        assert response.status_code == 404, f"{response.request.url}: {response.text}"
    refused = await admin.patch(
        f"/api/leads/{own_lead['id']}", json={"assigned_user_id": theirs.sales_id}
    )
    assert refused.status_code == 422

    window = "from=2027-03-01T00:00:00Z&to=2027-03-08T00:00:00Z"
    hidden = (lead["id"], home["id"], visit["id"], followup["id"], call_id, "Hidden Person")
    for path in (
        "/api/leads",
        "/api/leads?search=Hidden",
        f"/api/leads?assigned_user_id={theirs.sales_id}",
        "/api/properties",
        f"/api/visits?{window}",
        "/api/followups",
        "/api/calls",
    ):
        listed = await admin.get(path)
        assert listed.status_code == 200
        assert not any(value in listed.text for value in hidden), path
    assert await their_rows() == before
