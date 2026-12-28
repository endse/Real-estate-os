"""The public enquiry routes, and the signed-in callback and settings routes."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from callback_helpers import add_form, approve, enable, phone, stored
from fakes import rows
from test_api_crm import CSRF, app, make_client, make_side, side  # noqa: F401 (fixtures)

from app.api.enquiries import EnquiryLimits, Window
from app.domain.common import DomainError

# 09:30 in India, as the CRM tests' clock has it.
NOW = datetime(2027, 3, 1, 4, 0, tzinfo=UTC)


@pytest.fixture
def public(app):  # noqa: F811
    """A visitor with no login, from a chosen address."""
    app.state.settings.outbound_mode = "live"
    clients = []

    def make(address="203.0.113.7", headers=CSRF) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=app, client=(address, 4000))
        client = httpx.AsyncClient(transport=transport, base_url="https://test", headers=headers)
        clients.append(client)
        return client

    yield make


async def open_form(owner, org):
    await enable(owner, org)
    await approve(owner, org, start=0, end=20000)
    key, _ = await add_form(owner, org)
    return key


def body(**changes) -> dict:
    return {"name": "Meera", "phone": phone(), "consent": True, **changes}


async def test_the_same_answer_whoever_the_number_is(app, owner, make_org, public):  # noqa: F811
    org = await make_org()
    key = await open_form(owner, org)
    client = public()
    new, opted_out = body(), body()
    await client.post(f"/api/public/enquiries/{key}", json=opted_out)
    await rows(owner, "UPDATE customers SET do_not_contact_at = now() WHERE org_id = :o", o=org.id)
    replies = [
        await client.post(f"/api/public/enquiries/{key}", json=item)
        for item in (new, new, opted_out)
    ]
    assert {(r.status_code, r.text) for r in replies} == {(202, '{"received":true}')}
    assert await rows(owner, "SELECT count(*) FROM enquiries WHERE org_id = :o", o=org.id) == [(4,)]


async def test_the_form_shows_only_name_and_wording(owner, make_org, public):
    org = await make_org()
    key = await open_form(owner, org)
    client = public()
    response = await client.get(f"/api/public/enquiry-forms/{key}")
    assert response.json() == {
        "org_name": f"Org {org.slug[4:]}",
        "consent_text": "Call me about my enquiry.",
    }
    await rows(owner, "UPDATE enquiry_forms SET active = false WHERE org_id = :o", o=org.id)
    for response in (
        await client.get(f"/api/public/enquiry-forms/{key}"),
        await client.post(f"/api/public/enquiries/{key}", json=body()),
        await client.get("/api/public/enquiry-forms/nothing"),
    ):
        assert response.status_code == 404
    assert await stored(owner, org) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"consent": False},
        {"consent": "yes"},
        {"name": "  "},
        {"phone": "12"},
        {"bhk": 0},
        {"org_id": "x"},
        {"message": "a" * 1001},
    ],
)
async def test_bad_input_saves_nothing(owner, make_org, public, changes):
    org = await make_org()
    key = await open_form(owner, org)
    response = await public().post(f"/api/public/enquiries/{key}", json=body(**changes))
    assert response.status_code == 422 and response.json()["error"]["code"]
    assert await stored(owner, org) == []


async def test_the_trap_field_and_a_missing_header_save_nothing(owner, make_org, public):
    org = await make_org()
    key = await open_form(owner, org)
    trapped = await public().post(f"/api/public/enquiries/{key}", json=body(website="http://x"))
    assert (trapped.status_code, trapped.json()) == (202, {"received": True})
    plain = await public(headers={}).post(f"/api/public/enquiries/{key}", json=body())
    assert plain.status_code == 403
    for table in ("enquiries", "leads", "customers", "callbacks"):
        assert await rows(owner, f"SELECT 1 FROM {table} WHERE org_id = :o", o=org.id) == []


async def send(client, key, **headers) -> int:
    # A bot's submission: it counts towards the limits without storing anything.
    response = await client.post(
        f"/api/public/enquiries/{key}", json=body(website="x"), headers=headers
    )
    return response.status_code


async def test_five_per_address_in_ten_minutes(app, owner, make_org, public):  # noqa: F811
    clock = [0.0]
    app.state.enquiry_limits = EnquiryLimits(lambda: clock[0])
    key = await open_form(owner, await make_org())
    # Not our proxy, so the header is ignored.
    direct = public()
    forged = [await send(direct, key, **{"X-Forwarded-For": f"198.51.100.{n}"}) for n in range(6)]
    assert forged == [202] * 5 + [429]
    proxy = public("127.0.0.1")
    for n in range(6):
        assert await send(proxy, key, **{"X-Forwarded-For": f"9.9.9.{n}, 198.51.100.1"}) == (
            202 if n < 5 else 429
        )
    assert await send(proxy, key, **{"X-Forwarded-For": "198.51.100.2"}) == 202
    clock[0] = 600
    assert await send(direct, key) == 202


async def test_sixty_per_form_in_an_hour(app, owner, make_org, public):  # noqa: F811
    key = await open_form(owner, await make_org())
    results = [await send(public(f"198.51.100.{n}"), key) for n in range(61)]
    assert results == [202] * 60 + [429]


def test_the_limiter_memory_is_bounded():
    window = Window(1, 60, lambda: 0.0, max_keys=3)
    for n in range(10):
        window.hit(str(n))
    assert len(window) == 3
    with pytest.raises(DomainError):
        window.hit("9")


async def test_lead_callbacks_and_cancel(owner, side, make_side, public):  # noqa: F811
    key = await open_form(owner, side.org)
    await public().post(f"/api/public/enquiries/{key}", json=body())
    ((row),) = await stored(owner, side.org)
    listed = await side.sales.get(f"/api/leads/{row.lead_id}/callbacks")
    (item,) = listed.json()["items"]
    assert set(item) == {
        "id",
        "status",
        "reason",
        "enquired_at",
        "next_attempt_at",
        "attempts",
        "followup_id",
        "purpose",
    }
    assert (item["followup_id"], item["purpose"]) == (None, None)
    assert (item["status"], item["attempts"]) == ("queued", [])
    assert item["next_attempt_at"] == "2027-03-01T10:00:00+05:30"

    other = await make_side()
    assert (await other.admin.get(f"/api/leads/{row.lead_id}/callbacks")).status_code == 404
    assert (await other.admin.post(f"/api/callbacks/{row.id}/cancel")).status_code == 404

    cancelled = await side.sales.post(f"/api/callbacks/{row.id}/cancel")
    assert cancelled.json()["status"] == "cancelled"
    again = await side.sales.post(f"/api/callbacks/{row.id}/cancel")
    assert (again.status_code, again.json()["error"]["code"]) == (409, "not_open")
    audit = await rows(
        owner,
        "SELECT actor_user_id FROM audit_logs WHERE org_id = :o AND action = 'callback.cancelled'",
        o=side.org.id,
    )
    assert [str(a.actor_user_id) for a in audit] == [side.sales_id]


async def test_the_crm_opt_out_cancels_the_callback(owner, side, public):  # noqa: F811
    key = await open_form(owner, side.org)
    await public().post(f"/api/public/enquiries/{key}", json=body())
    ((row),) = await stored(owner, side.org)
    response = await side.sales.patch(
        f"/api/leads/{row.lead_id}", json={"status": "do_not_contact"}
    )
    assert response.status_code == 200, response.text
    assert (await stored(owner, side.org))[0].status == "cancelled"


async def test_settings_are_for_admins_and_are_audited(app, owner, side):  # noqa: F811
    url = "/api/callback-settings"
    for response in (
        await side.sales.get(url),
        await side.sales.patch(url, json={"enabled": True}),
        await side.sales.post("/api/enquiry-forms", json={"name": "a", "consent_text": "b"}),
        await side.sales.patch("/api/enquiry-forms/x", json={"active": False}),
    ):
        assert response.status_code == 403
    assert (await side.admin.get(url)).json() == {
        "mode": "off",
        "enabled": False,
        "caller_id": None,
        "opens": "10:00",
        "closes": "19:00",
        "weekdays": [0, 1, 2, 3, 4, 5],
        "consent_days": 7,
        "max_attempts": 3,
        "max_concurrent": 2,
        "approval": None,
        "forms": [],
    }
    changes = {
        "enabled": True,
        "opens": "09:00",
        "closes": "21:00",
        "weekdays": [2, 1, 1],
        "max_attempts": 2,
    }
    changed = (await side.admin.patch(url, json=changes)).json()
    assert {k: changed[k] for k in changes} == {**changes, "weekdays": [1, 2]}
    for bad in (
        {"opens": "08:59"},
        {"closes": "21:01"},
        {"opens": "15:00", "closes": "14:00"},
        {"opens": "9"},
        {"weekdays": []},
        {"weekdays": [7]},
        {"max_attempts": 4},
        {"enabled": None},
        {"caller_id": "+918000000001"},
        {"consent_days": 30},
    ):
        assert (await side.admin.patch(url, json=bad)).status_code == 422, bad

    app.state.settings.outbound_mode = "live"
    await enable(owner, side.org)
    await approve(owner, side.org, start=0, end=20000)
    approval = (await side.admin.get(url)).json()["approval"]
    assert set(approval) == {"kind", "reference", "approved_by", "valid_from", "valid_until"}

    wording = {"name": "Website", "consent_text": "Call me."}
    made = await side.admin.post("/api/enquiry-forms", json=wording)
    assert made.status_code == 201
    form = made.json()
    assert form == {**wording, "key": form["key"], "active": True}
    off = await side.admin.patch(f"/api/enquiry-forms/{form['key']}", json={"active": False})
    assert off.json()["active"] is False
    assert (await side.admin.get(url)).json()["forms"] == [off.json()]
    changed_text = await side.admin.patch(
        f"/api/enquiry-forms/{form['key']}", json={"active": True, "consent_text": "x"}
    )
    assert changed_text.status_code == 422
    empty = await side.admin.post("/api/enquiry-forms", json={"name": "x", "consent_text": " "})
    assert empty.status_code == 422
    actions = await rows(
        owner,
        "SELECT action FROM audit_logs WHERE org_id = :o AND action LIKE ANY"
        " (ARRAY['callback%', 'enquiry%']) ORDER BY id",
        o=side.org.id,
    )
    assert [a.action for a in actions] == [
        "callback_settings.updated",
        "enquiry_form.created",
        "enquiry_form.updated",
    ]


async def test_another_admin_cannot_touch_a_form(owner, side, make_side):  # noqa: F811
    key = await open_form(owner, side.org)
    other = await make_side()
    response = await other.admin.patch(f"/api/enquiry-forms/{key}", json={"active": False})
    assert response.status_code == 404
    assert (await other.admin.get("/api/callback-settings")).json()["forms"] == []


async def test_in_off_mode_an_enquiry_becomes_a_followup(app, owner, side, public):  # noqa: F811
    key = await open_form(owner, side.org)
    app.state.settings.outbound_mode = "off"
    response = await public().post(f"/api/public/enquiries/{key}", json=body())
    assert response.status_code == 202
    ((row),) = await stored(owner, side.org)
    assert (row.status, row.reason) == ("blocked", "mode_off")
    (item,) = (await side.sales.get("/api/followups")).json()["items"]
    assert item["kind"] == "callback" and "off" in item["reason"]
    assert datetime.fromisoformat(item["due_at"]) - NOW < timedelta(seconds=1)
