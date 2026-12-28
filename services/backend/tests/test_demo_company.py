"""The demo company of `prepare-demo` (docs/demo-pack.md), against a real database."""

import json
import logging
import re
import secrets
from datetime import datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import httpx
import pytest
from callback_helpers import (
    CALLER_ID,
    NOW,
    Clock,
    FakeDialler,
    approve,
    attempts,
    clear_leftovers,
    enable,
)
from fakes import rows
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import cli
from app.api.main import create_app
from app.db import Database
from app.domain import auth, callbacks, demo_company, demo_listings, followups
from app.domain.callback_settings import OrgSettings
from app.domain.common import Actor
from app.settings import Settings, get_settings
from app.summaries.client import ModelSummary, _english_parts
from app.summaries.evidence import verify
from app.worker import CallbackWorker
from tests.conftest import OWNER_URL, Org

IST = ZoneInfo("Asia/Kolkata")
SAMPLE_NUMBERS = [f"+91000000000{n}" for n in range(1, 7)]
CSRF = {"X-Requested-With": "realestate-os"}


@pytest.fixture(autouse=True)
def pictures_read_once(monkeypatch):
    """Drawing 54 pictures takes seconds, and they are the same for every company."""
    monkeypatch.setattr(demo_listings, "load_listings", _listings)


@lru_cache(maxsize=1)
def _listings(folder):
    return demo_listings._load(folder)


@pytest.fixture
async def owner_db(migrated):
    database = Database(OWNER_URL)
    yield database
    await database.dispose()


def moment(hour: int = 12, minute: int = 0) -> datetime:
    """A day of this test's own, so that no two runs make the same slug."""
    day = datetime(2100, 1, 1, tzinfo=IST) + timedelta(days=secrets.randbelow(290_000))
    return day.replace(hour=hour, minute=minute, second=secrets.randbelow(60))


@pytest.fixture
def make(owner_db, tmp_path):
    async def make(now=None, **extra) -> demo_company.Made:
        return await demo_company.create(
            owner_db,
            now=now or moment(),
            data_dir=str(tmp_path),
            folder=cli.DEMO_FOLDER,
            **extra,
        )

    return make


async def query(owner, made, sql, **values):
    return await rows(owner, sql, org=made.org_id, **values)


def line_number() -> str:
    return "+9180" + "".join(secrets.choice("0123456789") for _ in range(8))


@pytest.mark.parametrize("clock", [(0, 10), (12, 0), (23, 50)])
async def test_times_hold_at_any_hour(make, owner, clock):
    now = moment(*clock)
    made = await make(now)
    today = now.date()

    def local(value):
        return value.astimezone(IST)

    found = await query(
        owner, made, "SELECT * FROM calls WHERE org_id = :org ORDER BY started_at, id"
    )
    assert len(found) == 6
    for call in found:
        assert call.started_at < call.ended_at <= now
        assert today - timedelta(days=6) < local(call.started_at).date() <= today
        assert (call.telephony_provider, call.voice_provider, call.voice_model) == ("sample",) * 3
        assert call.metrics is None and call.usage is None and call.recording_path is None
        # We ring only in calling hours; the agent answers at any hour.
        if call.direction == "outbound":
            assert 10 <= local(call.started_at).hour < 19
    assert sum(local(c.started_at).date() == today for c in found) == 2
    assert {c.direction for c in found} == {"inbound", "outbound"}
    for earlier, later in zip(found, found[1:], strict=False):
        assert earlier.ended_at <= later.started_at

    visits = await query(owner, made, "SELECT * FROM visits WHERE org_id = :org")
    by_status = {}
    for visit in visits:
        by_status.setdefault(visit.status, []).append(visit)
        start, end = local(visit.starts_at), local(visit.ends_at)
        assert 10 <= start.hour and end.hour + end.minute / 60 <= 18
        assert visit.created_at <= now
    assert [len(by_status[s]) for s in ("booked", "attended", "cancelled")] == [2, 1, 1]
    assert all(v.starts_at > now for v in by_status["booked"])
    assert by_status["attended"][0].ends_at < now
    first, second = sorted(by_status["booked"], key=lambda v: v.starts_at)
    assert first.ends_at <= second.starts_at

    open_ = await query(
        owner, made, "SELECT * FROM followups WHERE org_id = :org AND status = 'open'"
    )
    assert sorted(f.due_at < now for f in open_) == [False, True]
    assert {f.handler for f in open_} == {"person"}

    for table, column in (
        ("activities", "created_at"),
        ("customers", "created_at"),
        ("leads", "created_at"),
        ("leads", "updated_at"),
        ("followups", "created_at"),
        ("call_summaries", "updated_at"),
    ):
        ((latest,),) = await query(
            owner, made, f"SELECT max({column}) FROM {table} WHERE org_id = :org"
        )
        assert latest <= now, (table, column)


async def test_nothing_is_left_for_a_worker_or_a_call(make, owner):
    now = moment()
    made = await make(now)
    for sql in (
        "SELECT 1 FROM call_summaries WHERE org_id = :org AND status <> 'done'",
        "SELECT 1 FROM followups WHERE org_id = :org AND handler = 'ai'",
        "SELECT 1 FROM callbacks WHERE org_id = :org",
        "SELECT 1 FROM callback_attempts WHERE org_id = :org",
        "SELECT 1 FROM callback_settings WHERE org_id = :org",
        "SELECT 1 FROM callback_approvals WHERE org_id = :org",
        "SELECT 1 FROM calls WHERE org_id = :org AND status = 'in_progress'",
        "SELECT 1 FROM phone_lines WHERE org_id = :org",
    ):
        assert await query(owner, made, sql) == [], sql


async def test_the_words_match_the_rows(make, owner):
    made = await make()
    homes = {
        r.external_ref: r
        for r in await query(owner, made, "SELECT * FROM properties WHERE org_id = :org")
    }
    assert not homes["NOI-003"].available
    calls = await query(
        owner, made, "SELECT id, direction FROM calls WHERE org_id = :org ORDER BY started_at"
    )
    said = []
    for call in calls:
        turns = await query(
            owner,
            made,
            "SELECT speaker, text FROM transcript_turns WHERE org_id = :org AND call_id = :call"
            " ORDER BY seq",
            call=call.id,
        )
        words = " ".join(t.text for t in turns)
        assert 10 <= len(turns) <= 18
        assert turns[0].speaker == "agent"
        greeting = turns[0].text
        assert "AI assistant" in greeting and made.name in greeting
        assert "record" in greeting
        assert "{" not in words
        said.append(words)

        ((summary, next_step),) = await query(
            owner,
            made,
            "SELECT summary, next_step FROM call_summaries WHERE org_id = :org AND call_id = :call",
            call=call.id,
        )
        assert "{" not in summary + next_step
        # Every home named is at the price of its row, and every visit of the call as booked.
        for home in homes.values():
            if home.name in words and home.available:
                rupees = home.price_inr
                price = (
                    f"{rupees / 10_000_000:g}" if rupees >= 10_000_000 else f"{rupees / 100_000:g}"
                )
                assert re.search(rf"\b{re.escape(price)} (lakh|crore|लाख|करोड़)", words), home.name
        for visit in await query(
            owner,
            made,
            "SELECT v.starts_at, v.reference, p.name FROM visits v JOIN properties p"
            " ON p.id = v.property_id WHERE v.org_id = :org AND v.call_id = :call",
            call=call.id,
        ):
            start = visit.starts_at.astimezone(IST)
            day = f"{start:%A} {start.day} {start:%B}"
            assert day in words and visit.name in words
            assert f"{start.hour % 12 or 12} {start:%p}" in words
            assert " ".join(visit.reference.replace("-", "")) in words
            assert day in summary and visit.reference in summary and visit.name in summary


async def test_summaries_pass_the_workers_own_check(make, owner):
    made = await make()
    found = await query(owner, made, "SELECT * FROM call_summaries WHERE org_id = :org")
    assert len(found) == 6
    assert {s.interest for s in found} == {"hot", "warm", "cold"}
    for stored in found:
        turns = await query(
            owner,
            made,
            "SELECT speaker, text FROM transcript_turns WHERE org_id = :org AND call_id = :call"
            " ORDER BY seq",
            call=stored.call_id,
        )
        claimed = ModelSummary(
            summary=stored.summary,
            interest=stored.interest,
            requirements={
                item["field"]: {k: item[k] for k in ("value", "turn", "quote")}
                for item in stored.requirements
            },
            objections=stored.objections,
            next_step=stored.next_step,
        )
        checked = verify(claimed, turns)
        by_field = sorted(stored.requirements, key=lambda item: item["field"])
        assert sorted(checked.requirements, key=lambda item: item["field"]) == by_field
        assert checked.objections == stored.objections
        assert (checked.summary, checked.next_step) == (stored.summary, stored.next_step)
        assert not re.search("[\u0900-\u097f]", _english_parts(claimed))


@pytest.mark.parametrize("number", SAMPLE_NUMBERS)
@pytest.mark.parametrize("mode", ["dev", "test", "live"])
def test_the_check_refuses_a_sample_number(number, mode):
    def facts(phone):
        return callbacks.Facts(
            mode=mode,
            test_numbers=frozenset({phone}),
            settings=OrgSettings(enabled=True, caller_id=CALLER_ID),
            zone=IST,
            approved=True,
            consented_at=NOW,
            opted_out=False,
            phone=phone,
            lead_status="qualified",
            spoken_since=False,
            callback_attempts=0,
            customer_attempts=0,
            active_attempts=0,
            on_call=False,
        )

    assert callbacks.decide(facts("+919812345678"), NOW).action == "call"
    decision = callbacks.decide(facts(number), NOW)
    assert (decision.action, decision.reason) == ("block", "foreign_number")


@pytest.mark.parametrize("mode", ["dev", "test", "live"])
async def test_a_follow_up_given_to_the_ai_never_dials(make, db, owner, mode):
    await clear_leftovers(owner)
    # Near the helpers' clock: a worker on it claims only what these tests made.
    now = NOW - timedelta(seconds=secrets.randbelow(10 * 86400))
    made = await make(now)
    org = Org(made.org_id, made.slug, None, None, "")
    await enable(owner, org)
    await approve(owner, org, kind="dev" if mode == "dev" else "operator")
    ((admin_id,),) = await query(
        owner, made, "SELECT id FROM users WHERE org_id = :org AND role = 'admin'"
    )
    leads = await query(owner, made, "SELECT id FROM leads WHERE org_id = :org")
    staff = Actor("user", user_id=admin_id)
    for lead in leads:
        async with db.tenant(made.org_id) as connection:
            await followups.create_followup(
                connection,
                made.org_id,
                staff,
                lead.id,
                "callback",
                "Ring them",
                NOW,
                handler="ai",
                customer_agreed=True,
                mode=mode,
                now=NOW,
            )
    dialler = FakeDialler()
    config = callbacks.CallbackConfig(mode, frozenset(SAMPLE_NUMBERS))
    worker = CallbackWorker(db, dialler, config, 900, now=Clock(NOW))
    for step in (worker.queue_once, worker.dial_once):
        for _ in range(50):
            if not await step():
                break

    assert dialler.placed == [] and await attempts(owner, org) == []
    blocked = await query(owner, made, "SELECT status, reason FROM callbacks WHERE org_id = :org")
    assert [tuple(r) for r in blocked] == [("blocked", "foreign_number")] * 6
    back = await query(
        owner, made, "SELECT handler, reason FROM followups WHERE org_id = :org AND reason ~ 'Ring'"
    )
    assert len(back) == 6
    assert all(f.handler == "person" for f in back)
    assert all("not an Indian mobile or landline" in f.reason for f in back)


@pytest.fixture
def command(monkeypatch, tmp_path):
    """Runs prepare-demo with a data folder and a clock of the test's own."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WEB_ORIGINS", "https://demo.test/,http://localhost:3100")
    monkeypatch.setattr(cli, "_now", moment)
    get_settings.cache_clear()

    async def run(*args: str) -> int:
        return await cli.run(["prepare-demo", *args], owner_url=OWNER_URL)

    yield run
    get_settings.cache_clear()


def logins(tmp_path) -> dict:
    content = (tmp_path / "data" / "reviewer-logins.txt").read_text(encoding="utf-8")
    return {
        "slug": re.search(r"^Company: (\S+)$", content, re.M).group(1),
        "address": re.search(r"^Address: (\S+)$", content, re.M).group(1),
        "emails": re.findall(r"^(?:Admin|Salesperson): +(\S+)$", content, re.M),
        "passwords": re.findall(r"^Password: +(\S+)$", content, re.M),
    }


async def test_command_twice_makes_two_companies(command, db, owner, tmp_path, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    others = "SELECT id, name, is_demo FROM organizations WHERE slug = 'demo-realty'"
    before = await rows(owner, others)
    runs = []
    for _ in range(2):
        assert await command() == 0
        output = capsys.readouterr()
        given = logins(tmp_path)
        runs.append(given)
        path = (tmp_path / "data" / "reviewer-logins.txt").resolve()
        assert output.out.splitlines() == [
            f"Created the demo company Daydream Homes ({given['slug']}).",
            "It has 27 demo listings, 6 sample leads and 6 sample calls.",
            "No phone line was changed.",
            f"The logins for the reviewer are in {path}",
            "Callbacks are off and no approval is recorded. To allow them, a person runs the"
            " command below with the true details, then switches callbacks on in Settings:",
            f"uv run python -m app.cli record-approval --org {given['slug']} --caller-id NUMBER"
            ' --reference "REFERENCE" --approved-by "NAME" --valid-until YYYY-MM-DD',
        ]
        assert given["address"] == "https://demo.test"
        assert len(given["passwords"]) == 2
        for password in given["passwords"]:
            assert password not in output.out + output.err + caplog.text
            assert re.fullmatch(r"[a-z2-9]{4}(-[a-z2-9]{4}){3}", password)
    first, second = runs
    assert first["slug"] != second["slug"]
    assert not set(first["emails"]) & set(second["emails"])
    assert await rows(owner, others) == before
    for given in runs:
        assert all(email.endswith("@demo.example") for email in given["emails"])
        for email, password, role in zip(
            given["emails"], given["passwords"], ("admin", "sales"), strict=True
        ):
            _, user = await auth.login(db, email, password, 1)
            assert user.role == role
        ((count,),) = await rows(
            owner,
            "SELECT count(*) FROM calls c JOIN organizations o ON o.id = c.org_id"
            " WHERE o.slug = :slug",
            slug=given["slug"],
        )
        assert count == 6


async def test_the_line_is_added_then_moved(command, owner, tmp_path, capsys):
    line = line_number()
    owns = (
        "SELECT o.slug FROM phone_lines p JOIN organizations o ON o.id = p.org_id"
        " WHERE p.e164 = :line"
    )
    assert await command("--line", line) == 0
    first = logins(tmp_path)["slug"]
    output = capsys.readouterr().out
    assert f"The line ******{line[-4:]} was added to it." in output and line not in output
    assert await rows(owner, owns, line=line) == [(first,)]

    assert await command("--line", line) == 0
    second = logins(tmp_path)["slug"]
    output = capsys.readouterr().out
    assert f"The line ******{line[-4:]} was moved from {first} to it." in output
    assert await rows(owner, owns, line=line) == [(second,)]

    assert await command("--line", "12345") == 1


async def test_a_failure_leaves_nothing(command, make, owner, monkeypatch, tmp_path, capsys):
    line = line_number()
    holder = await make(line=line)
    now = moment()
    monkeypatch.setattr(cli, "_now", lambda: now)
    files = set(tmp_path.rglob("*.webp"))

    async def broken(*args):
        raise RuntimeError("broken")

    monkeypatch.setattr(demo_company, "_add_followup", broken)
    with pytest.raises(RuntimeError):
        await command("--line", line)
    slug = f"demo-{now:%Y%m%d-%H%M%S}"
    assert await rows(owner, "SELECT 1 FROM organizations WHERE slug = :s", s=slug) == []
    assert await rows(owner, "SELECT org_id FROM phone_lines WHERE e164 = :l", l=line) == [
        (holder.org_id,)
    ]
    assert set(tmp_path.rglob("*.webp")) == files
    assert not (tmp_path / "data" / "reviewer-logins.txt").exists()


async def test_an_unwritable_logins_file_is_said_plainly(command, owner, monkeypatch, capsys):
    made = []
    create = auth.create_user

    async def spy(*args, **kwargs):
        made.append(kwargs["password"])
        return await create(*args, **kwargs)

    def refused(path, content):
        raise PermissionError("no")

    monkeypatch.setattr(auth, "create_user", spy)
    monkeypatch.setattr(cli, "_write_logins", refused)
    assert await command() == 1
    output = capsys.readouterr()
    assert "could not be written" in output.err and "create-user --org demo-" in output.err
    assert len(made) == 2
    assert not any(password in output.out + output.err for password in made)
    slug = re.search(r"--org (demo-\S+)", output.err).group(1)
    assert await rows(owner, "SELECT 1 FROM organizations WHERE slug = :s", s=slug)


@pytest.fixture
async def sign_in(db):
    clients = []

    async def sign_in(email, password, now) -> tuple[httpx.AsyncClient, dict]:
        app = create_app(Settings(_env_file=None, database_url=None, cookie_secure=True), db)
        app.state.clock = lambda: now
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://test", headers=CSRF
        )
        clients.append(client)
        response = await client.post("/api/auth/login", json={"email": email, "password": password})
        assert response.status_code == 200
        return client, response.json()

    yield sign_in
    for client in clients:
        await client.aclose()


async def get(client, url) -> dict:
    response = await client.get(url)
    assert response.status_code == 200, response.text
    return response.json()


async def test_the_screens_through_the_api(make, sign_in):
    now = moment(15, 0)
    made = await make(now)
    client, me = await sign_in(made.admin_email, made.admin_password, now)
    assert me["demo"] is True and me["ai_calls"] is False
    assert (await get(client, "/api/auth/me"))["demo"] is True

    board = await get(client, "/api/dashboard")
    assert board["today"] == {"calls": 2, "new_leads": 2, "visits_booked": 1}
    assert board["last_7_days"] == {"calls": 6, "new_leads": 6, "visits_booked": 3}
    assert (board["open_followups"], board["overdue_followups"]) == (2, 1)
    assert len(board["upcoming_visits"]) == 2
    assert all(call["sample"] and not call["is_test"] for call in board["recent_calls"])

    calls = (await get(client, "/api/calls"))["items"]
    assert len(calls) == 6
    for call in calls:
        assert call["sample"] and not call["has_recording"]
        assert call["summary"]["status"] == "done"
    detail = await get(client, f"/api/calls/{calls[0]['id']}")
    assert detail["sample"] and len(detail["transcript"]) >= 10

    leads = (await get(client, "/api/leads"))["items"]
    assert sorted(lead["phone_e164"] for lead in leads) == SAMPLE_NUMBERS
    assert "सुनीता वर्मा" in [lead["name"] for lead in leads]
    assert len({lead["status"] for lead in leads}) == 5
    rahul = next(lead for lead in leads if lead["name"] == "Rahul Sharma")
    assert (rahul["city"], rahul["bhk"], rahul["budget_max_inr"]) == ("Noida", 2, 9000000)
    lead = await get(client, f"/api/leads/{rahul['id']}")
    assert [c["sample"] for c in lead["calls"]] == [True]
    assert [v["status"] for v in lead["visits"]] == ["booked"]
    assert {a["kind"] for a in lead["timeline"]} >= {"lead_created", "call", "visit_booked"}

    window = {"from": now - timedelta(days=7), "to": now + timedelta(days=7)}
    visits = await client.get(
        "/api/visits", params={key: value.isoformat() for key, value in window.items()}
    )
    assert visits.status_code == 200, visits.text
    assert sorted(v["status"] for v in visits.json()["items"]) == [
        "attended",
        "booked",
        "booked",
        "cancelled",
    ]

    guide = await get(client, "/api/demo-guide")
    # The call that booked a visit and has the most noted from it.
    shown = await get(client, f"/api/calls/{guide['call_id']}")
    assert shown["customer_name"] == "Rahul Sharma"
    form = await client.get(f"/api/public/enquiry-forms/{guide['enquiry_key']}")
    assert form.json()["org_name"] == made.name


async def test_the_guide_is_each_demo_companys_own(make, sign_in, make_org, db, owner):
    now = moment()
    first, second = await make(now), await make()
    found = []
    for made in (first, second):
        client, _ = await sign_in(made.sales_email, made.sales_password, now)
        guide = await get(client, "/api/demo-guide")
        ((org_id,),) = await rows(
            owner, "SELECT org_id FROM calls WHERE id = :id", id=guide["call_id"]
        )
        assert org_id == made.org_id
        ((org_id,),) = await rows(
            owner, "SELECT org_id FROM enquiry_forms WHERE key = :k", k=guide["enquiry_key"]
        )
        assert org_id == made.org_id
        found.append(guide)
    assert found[0] != found[1]

    org = await make_org()
    email, password = f"{org.slug}-guide@example.test", "correct-horse-battery"
    async with db.tenant(org.id) as connection:
        await auth.create_user(
            connection,
            org.id,
            Actor("system"),
            email=email,
            full_name="Normal Person",
            password=password,
            role="admin",
        )
    client, me = await sign_in(email, password, now)
    assert me["demo"] is False
    response = await client.get("/api/demo-guide")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    client.cookies.clear()
    assert (await client.get("/api/demo-guide")).status_code == 401


async def test_the_app_cannot_change_is_demo(db, make_org):
    org = await make_org()
    async with db.tenant(org.id) as connection:
        assert not await connection.scalar(text("SELECT is_demo FROM organizations"))
    with pytest.raises(DBAPIError, match="permission denied"):
        async with db.tenant(org.id) as connection:
            await connection.execute(text("UPDATE organizations SET is_demo = true"))


def test_the_sample_numbers_do_not_exist():
    samples = json.loads((cli.DEMO_FOLDER / "samples.json").read_text(encoding="utf-8"))
    assert [lead["phone"] for lead in samples["leads"]] == SAMPLE_NUMBERS
