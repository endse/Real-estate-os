"""The summary worker, against a real database. The vendor is always a fake."""

import asyncio
import json
import logging

import httpx
import pytest
from fakes import rows
from sqlalchemy import text
from summary_helpers import NOW, TURNS, answer, job, make_call, queue_first
from test_visits import add_property, at, book

from app import worker
from app.domain import leads, summaries
from app.domain.common import Actor
from app.settings import Settings
from app.summaries.client import OpenAISummarizer, SummaryError

NEVER_LOGGED = ("Baner", "नब्बे", "sk-secret", "vendor says")


class Fake:
    model = "fake-summary"

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.asked = 0
        self.recorded = None

    async def summarize(self, turns, recorded=()):
        self.asked += 1
        self.recorded = list(recorded)
        outcome = self.outcomes.pop(0) if self.outcomes else answer()
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


async def run_job(db, owner, call_id, fake) -> None:
    await queue_first(owner, call_id)
    assert await worker.Worker(db, fake).run_once()


async def lead_of(db, org, lead_id):
    async with db.tenant(org.id) as connection:
        return await leads.get_lead(connection, org.id, lead_id)


async def activities(owner, lead_id, kind="call_summary"):
    return await rows(
        owner,
        "SELECT actor_type, summary, data FROM activities WHERE lead_id = :l AND kind = :k",
        l=lead_id,
        k=kind,
    )


async def test_summary_is_saved_and_blanks_are_filled(db, make_org, owner):
    org = await make_org()
    call_id, lead_id = await make_call(db, org)
    await run_job(db, owner, call_id, Fake())
    stored = await job(owner, call_id)
    assert (stored.status, stored.attempts, stored.model) == ("done", 1, "fake-summary")
    assert (stored.lease_until, stored.error_code) == (None, None)
    lead = await lead_of(db, org, lead_id)
    assert (lead.city, lead.locality, lead.bhk, lead.budget_max_inr) == (
        "Pune",
        "Baner",
        2,
        9_000_000,
    )
    assert lead.field_sources["city"] == {
        **lead.field_sources["city"],
        "source": "ai_call",
        "call_id": str(call_id),
    }
    assert lead.status == "qualified"
    ((actor, text, _),) = await activities(owner, lead_id)
    assert actor == "ai" and "2 BHK" in text


async def test_values_already_there_are_never_overwritten(db, make_org, owner):
    org = await make_org()
    call_id, lead_id = await make_call(db, org)
    async with db.tenant(org.id) as connection:
        await leads.update_requirements(
            connection,
            org.id,
            lead_id,
            Actor("user", user_id=org.sales_id),
            leads.Requirements(city="Mumbai", budget_min_inr=20_000_000),
        )
        await leads.update_requirements(
            connection, org.id, lead_id, Actor("ai"), leads.Requirements(bhk=3)
        )
    await run_job(db, owner, call_id, Fake())
    lead = await lead_of(db, org, lead_id)
    assert (lead.city, lead.bhk, lead.locality) == ("Mumbai", 3, "Baner")
    # A stored budget end is not paired with one from the call.
    assert (lead.budget_min_inr, lead.budget_max_inr) == (20_000_000, None)
    assert (await job(owner, call_id)).status == "done"


async def test_imagined_speech_leaves_the_lead_alone(db, make_org, owner):
    org = await make_org()
    metrics = {"errors": ["caller words without any sound"]}
    call_id, lead_id = await make_call(db, org, metrics=metrics)
    before = await lead_of(db, org, lead_id)
    await run_job(db, owner, call_id, Fake())
    assert await lead_of(db, org, lead_id) == before
    stored = await job(owner, call_id)
    assert stored.status == "done" and "Baner" in stored.summary
    assert len(await activities(owner, lead_id)) == 1


async def test_do_not_contact_lead_is_not_changed(db, make_org, owner):
    org = await make_org()
    call_id, lead_id = await make_call(db, org)
    async with db.tenant(org.id) as connection:
        await leads.set_status(connection, org.id, lead_id, Actor("ai"), "do_not_contact")
    before = await lead_of(db, org, lead_id)
    await run_job(db, owner, call_id, Fake())
    assert await lead_of(db, org, lead_id) == before
    assert (await job(owner, call_id)).status == "done"


async def test_a_refused_lead_update_still_saves_the_summary(db, make_org, owner, monkeypatch):
    org = await make_org()
    call_id, lead_id = await make_call(db, org)

    async def refuse(*args, **kwargs):
        raise leads.DomainError("do_not_contact", "No.")

    monkeypatch.setattr(leads, "update_requirements", refuse)
    await run_job(db, owner, call_id, Fake())
    assert (await job(owner, call_id)).status == "done"
    assert (await lead_of(db, org, lead_id)).city is None


async def test_call_without_a_lead(db, make_org, owner):
    org = await make_org()
    call_id, _ = await make_call(db, org, lead=False)
    await run_job(db, owner, call_id, Fake())
    assert (await job(owner, call_id)).status == "done"


async def test_retries_back_off_then_give_up(db, make_org, owner):
    org = await make_org()
    call_id, lead_id = await make_call(db, org)
    fake = Fake(*[SummaryError("server_error", retryable=True)] * 5)
    for attempt, delay in enumerate((5, 20, 60, 180), start=1):
        await run_job(db, owner, call_id, fake)
        stored = await job(owner, call_id)
        assert (stored.status, stored.attempts, stored.lease_until) == ("pending", attempt, None)
        assert stored.error_code == "server_error"
        assert (stored.run_after - stored.updated_at).total_seconds() == delay
    await run_job(db, owner, call_id, fake)
    stored = await job(owner, call_id)
    assert (stored.status, stored.attempts) == ("failed", 5)
    assert await activities(owner, lead_id) == []


async def test_permanent_failure_is_not_retried(db, make_org, owner):
    org = await make_org()
    call_id, _ = await make_call(db, org)
    await run_job(db, owner, call_id, Fake(SummaryError("refused", retryable=False)))
    stored = await job(owner, call_id)
    assert (stored.status, stored.attempts, stored.error_code) == ("failed", 1, "refused")


async def test_unexpected_error_is_retried(db, make_org, owner):
    org = await make_org()
    call_id, _ = await make_call(db, org)
    await run_job(db, owner, call_id, Fake(ValueError("Baner")))
    stored = await job(owner, call_id)
    assert (stored.status, stored.error_code) == ("pending", "internal")


async def test_a_hanging_vendor_times_out(db, make_org, owner, monkeypatch):
    class Hangs(Fake):
        async def summarize(self, turns, recorded=()):
            await asyncio.Event().wait()

    monkeypatch.setattr(worker, "VENDOR_LIMIT_S", 0.01)
    org = await make_org()
    call_id, _ = await make_call(db, org)
    await run_job(db, owner, call_id, Hangs())
    assert (await job(owner, call_id)).error_code == "timeout"


async def test_stopping_hands_the_job_back(db, make_org, owner):
    org = await make_org()
    call_id, _ = await make_call(db, org)
    with pytest.raises(asyncio.CancelledError):
        await run_job(db, owner, call_id, Fake(asyncio.CancelledError()))
    stored = await job(owner, call_id)
    assert (stored.status, stored.attempts, stored.lease_until) == ("pending", 0, None)


async def test_two_workers_never_take_the_same_job(db, make_org, owner):
    org = await make_org()
    made = [(await make_call(db, org, lead=False))[0] for _ in range(6)]
    await queue_first(owner, *made)
    first, second = Fake(), Fake()
    workers = [worker.Worker(db, first), worker.Worker(db, second)]
    assert all(await asyncio.gather(*(workers[n % 2].run_once() for n in range(6))))
    assert first.asked + second.asked == 6
    for call_id in made:
        stored = await job(owner, call_id)
        assert (stored.status, stored.attempts) == ("done", 1)


async def test_no_transaction_is_open_while_the_model_works(db, make_org, owner):
    org = await make_org()
    call_id, _ = await make_call(db, org)

    class Looks(Fake):
        async def summarize(self, turns, recorded=()):
            # Fails at once if the worker still holds the row.
            await rows(
                owner,
                "SELECT 1 FROM call_summaries WHERE call_id = :c FOR UPDATE NOWAIT",
                c=call_id,
            )
            return await super().summarize(turns, recorded)

    await run_job(db, owner, call_id, Looks())
    assert (await job(owner, call_id)).status == "done"


async def test_expired_lease_is_retaken_and_the_late_worker_cannot_save(db, make_org, owner):
    org = await make_org()
    call_id, lead_id = await make_call(db, org)
    await queue_first(owner, call_id)
    async with db.anonymous() as connection:
        late = await summaries.claim(connection, 120, 5)
    assert late == (org.id, call_id, 1)
    await rows(
        owner,
        "UPDATE call_summaries SET lease_until = now() - interval '1 second' WHERE call_id = :c",
        c=call_id,
    )
    assert await worker.Worker(db, Fake()).run_once()
    stored = await job(owner, call_id)
    assert (stored.status, stored.attempts) == ("done", 2)
    async with db.tenant(org.id) as connection:
        await summaries.fail(connection, org.id, call_id, 1, "timeout", None)
        assert not await summaries.save(
            connection,
            org.id,
            call_id,
            1,
            model="late",
            summary="late",
            interest="cold",
            requirements=[],
            objections=[],
            next_step=None,
        )
    assert await job(owner, call_id) == stored
    assert len(await activities(owner, lead_id)) == 1


async def test_the_last_attempt_dying_ends_as_failed(db, make_org, owner):
    org = await make_org()
    call_id, _ = await make_call(db, org)
    held, _ = await make_call(db, org)
    await rows(
        owner,
        "UPDATE call_summaries SET attempts = 5, lease_until = now() - interval '1 second'"
        " WHERE call_id = :c",
        c=call_id,
    )
    await rows(
        owner,
        "UPDATE call_summaries SET attempts = 5, lease_until = now() + interval '1 hour'"
        " WHERE call_id = :c",
        c=held,
    )
    spare, _ = await make_call(db, org)
    await run_job(db, owner, spare, Fake())
    stored = await job(owner, call_id)
    assert (stored.status, stored.error_code) == ("failed", "attempts_exhausted")
    assert (await job(owner, held)).status == "pending"


async def test_nothing_sensitive_is_logged(db, make_org, owner, caplog):
    org = await make_org()
    call_id, _ = await make_call(db, org)
    responses = [
        httpx.Response(500, text="vendor says Baner sk-secret"),
        httpx.Response(400, json={"error": {"message": "vendor says नब्बे"}}),
    ]
    transport = httpx.MockTransport(lambda request: responses.pop(0))
    caplog.set_level(logging.DEBUG, logger="app")
    caplog.set_level(logging.INFO, logger="httpx")
    async with httpx.AsyncClient(transport=transport) as http:
        summarizer = OpenAISummarizer(http, "sk-secret", "m")
        await run_job(db, owner, call_id, summarizer)
        await run_job(db, owner, call_id, summarizer)
    await queue_first(owner, call_id)
    await rows(owner, "UPDATE call_summaries SET status = 'pending' WHERE call_id = :c", c=call_id)
    await run_job(db, owner, call_id, Fake(RuntimeError(f"vendor says {TURNS[1].text}")))
    stored = await job(owner, call_id)
    assert stored.error_code == "internal" and "http_400" in caplog.text
    everything = caplog.text + json.dumps(dict(stored._mapping), default=str)
    assert not [secret for secret in NEVER_LOGGED if secret in everything]


async def test_the_loop_waits_when_idle_and_backs_off_in_an_outage(db):
    outcomes = [OSError("Baner"), OSError(), OSError(), True, False, OSError()]
    waits: list[float] = []

    class Scripted(worker.Worker):
        async def run_once(self) -> bool:
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    async def wait(seconds: float) -> None:
        waits.append(seconds)
        if not outcomes:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await Scripted(db, Fake(), wait=wait)._loop()
    assert waits == [1, 2, 4, worker.IDLE_S, 1]


async def test_runs_two_at_a_time_until_cancelled(db):
    running = 0
    both = asyncio.Event()

    class Busy(worker.Worker):
        async def run_once(self) -> bool:
            nonlocal running
            running += 1
            if running == 2:
                both.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(Busy(db, Fake()).run())
    await asyncio.wait_for(both.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert running == 2


@pytest.mark.parametrize(
    ("values", "missing"),
    [
        ({"openai_api_key": "k"}, "DATABASE_URL"),
        ({"database_url": "postgresql+asyncpg://x"}, "OPENAI_API_KEY"),
    ],
)
def test_startup_needs_its_settings(values, missing, monkeypatch):
    for name in ("DATABASE_URL", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit, match=missing):
        worker._required(Settings(_env_file=None, **values))
    assert Settings(_env_file=None).summary_model == "gpt-6-luna"


async def test_the_summary_is_told_what_this_call_booked(db, make_org, owner):
    org = await make_org()
    home = await add_property(owner, org)
    call_id, lead_id = await make_call(db, org)
    other_id, _ = await make_call(db, org)
    visit = await book(db, org, lead_id, home, at(16), now=NOW, actor=Actor("ai", call_id=call_id))
    async with db.tenant(org.id) as connection:
        await connection.execute(
            text(
                "INSERT INTO followups (org_id, lead_id, call_id, kind, reason, due_at)"
                " VALUES (:o, :l, :c, 'callback', 'Asked for the price list', :d)"
            ),
            {"o": org.id, "l": lead_id, "c": call_id, "d": at(9, 30)},
        )
    fake = Fake()
    await run_job(db, owner, call_id, fake)
    assert fake.recorded == [
        f"Site visit booked: Green Acres, Tuesday 8 January, 4:00 PM, reference {visit.reference}",
        "Follow-up for the team, due Tuesday 8 January, 9:30 AM: Asked for the price list",
    ]
    await run_job(db, owner, other_id, fake)
    assert fake.recorded == []
