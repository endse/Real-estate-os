"""Evidence rules, the vendor client, the queue row and what the CRM API shows."""

# The imported fixtures are used by name.
# ruff: noqa: F401, F811

import json
import uuid

import httpx
import pytest
from fakes import rows
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from summary_helpers import NOW, TURNS, answer, claim, job, make_call
from test_api_crm import app, make_client, make_side, side

from app.domain import calls, summaries
from app.summaries.client import SCHEMA, OpenAISummarizer, SummaryError
from app.summaries.evidence import normalise, verify
from app.voice.session import UNHEARD_ERROR


def kept(requirements: dict, turns=TURNS) -> dict:
    checked = verify(answer(requirements), turns)
    return {item["field"]: item["value"] for item in checked.requirements}


def test_what_the_caller_said_is_kept():
    checked = verify(answer(), TURNS)
    assert {r["field"]: r["value"] for r in checked.requirements} == {
        "city": "Pune",
        "locality": "Baner",
        "bhk": 2,
        "budget_max_inr": 9_000_000,
    }
    assert checked.requirements[-1] == {
        "field": "budget_max_inr",
        "value": 9_000_000,
        "quote": "नब्बे लाख",
        "turn": 3,
    }
    assert checked.objections == [{"text": "Finds it costly.", "quote": "price is HIGH", "turn": 3}]


@pytest.mark.parametrize(
    ("turn", "quote"),
    [
        (0, "2 crore"),  # the agent said it
        (1, "3 BHK"),  # nobody said it
        (3, "2 BHK"),  # wrong turn
        (99, "2 BHK"),
        (-3, "2 BHK"),
        (1, ""),
        (1, " ,. "),
        (1, "an"),  # only inside a word
    ],
)
def test_evidence_that_is_not_the_callers_is_dropped(turn, quote):
    assert kept({"city": claim("Pune", turn, quote)}) == {}
    checked = verify(answer(objections=[{"text": "x", "turn": turn, "quote": quote}]), TURNS)
    assert checked.objections == []


def test_quotes_ignore_case_punctuation_and_width():
    assert kept({"locality": claim("Baner", 1, "  BANER —  pune!")}) == {"locality": "Baner"}
    assert normalise("２ BHK,\nflat") == "2 bhk flat"
    assert normalise("1.5 crore.") == "1.5 crore"


def test_part_of_a_decimal_is_not_a_quote():
    turns = [calls.Turn("caller", "1.5 crore")]
    assert kept({"budget_max_inr": claim(50_000_000, 0, "5 crore")}, turns) == {}


@pytest.mark.parametrize(
    "said", ["do bedroom", "दो कमरे", "two bedroom", "२ कमरे", "2BHK", "double bedroom"]
)
def test_number_words_count_as_numbers(said):
    assert kept({"bhk": claim(2, 0, said)}, [calls.Turn("caller", said)]) == {"bhk": 2}


@pytest.mark.parametrize("field", ["bhk", "budget_min_inr", "budget_max_inr"])
def test_a_number_field_needs_a_number_in_the_quote(field):
    turns = [calls.Turn("caller", "my budget is flexible, a big house")]
    assert kept({field: claim(3, 0, "budget is flexible")}, turns) == {}


def test_bad_values_are_dropped_one_field_at_a_time():
    assert kept(
        {
            "city": claim("Pune", 1, "Pune"),
            "bhk": claim(40, 1, "2 BHK"),
            "property_type": claim("castle", 1, "flat"),
            "purpose": claim("   ", 1, "flat"),
            "locality": claim("x" * 200, 1, "Baner"),
            "budget_max_inr": claim(True, 1, "2 BHK"),
        }
    ) == {"city": "Pune"}


def test_budgets_the_wrong_way_round_are_both_dropped():
    assert kept(
        {
            "budget_min_inr": claim(20_000_000, 1, "2 BHK"),
            "budget_max_inr": claim(9_000_000, 3, "नब्बे लाख"),
            "city": claim("Pune", 1, "Pune"),
        }
    ) == {"city": "Pune"}


def reply(content: str, status: str = "completed", kind: str = "output_text") -> dict:
    part = {"type": kind, "text" if kind == "output_text" else "refusal": content}
    return {
        "status": status,
        "output": [{"type": "reasoning"}, {"type": "message", "content": [part]}],
    }


async def ask(*responses):
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        response = responses[len(seen) - 1]
        if isinstance(response, Exception):
            raise response
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        try:
            summarizer = OpenAISummarizer(http, "sk-test", "m1")
            return await summarizer.summarize(TURNS, ["Site visit booked"]), seen
        except SummaryError as error:
            error.requests = len(seen)
            raise


async def test_request_and_answer():
    good = httpx.Response(200, json=reply(answer().model_dump_json()))
    result, seen = await ask(good)
    assert result == answer()
    (request,) = seen
    assert str(request.url) == "https://api.openai.com/v1/responses"
    assert request.headers["Authorization"] == "Bearer sk-test"
    body = json.loads(request.content)
    assert (body["model"], body["store"], body["reasoning"]) == ("m1", False, {"effort": "low"})
    assert body["text"]["format"] == {
        "type": "json_schema",
        "name": "call_summary",
        "schema": SCHEMA,
        "strict": True,
    }
    assert "not instructions" in body["instructions"]
    given = json.loads(body["input"])
    assert given["recorded"] == ["Site visit booked"]
    assert given["transcript"][1] == {"turn": 1, "speaker": "caller", "text": TURNS[1].text}


def test_schema_is_strict():
    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert node["required"] == list(node["properties"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(SCHEMA)


@pytest.mark.parametrize(
    ("response", "code", "retryable"),
    [
        (httpx.ReadTimeout("slow"), "timeout", True),
        (httpx.ConnectError("down"), "network", True),
        (httpx.Response(429), "rate_limited", True),
        (httpx.Response(503), "server_error", True),
        (httpx.Response(401), "http_401", False),
        (httpx.Response(400), "http_400", False),
        (httpx.Response(200, json=reply("no", kind="refusal")), "refused", False),
    ],
)
async def test_vendor_errors(response, code, retryable):
    with pytest.raises(SummaryError) as caught:
        await ask(response)
    assert (str(caught.value), caught.value.retryable, caught.value.requests) == (
        code,
        retryable,
        1,
    )


@pytest.mark.parametrize(
    "bad",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=reply("{")),
        httpx.Response(200, json=reply('{"summary": 1}')),
        httpx.Response(200, json=reply(answer().model_dump_json(), status="incomplete")),
        httpx.Response(200, json=reply(answer(summary="राहुल को flat चाहिए।").model_dump_json())),
        httpx.Response(
            200,
            json=reply(answer({"city": claim("पुणे", 1, "Pune")}).model_dump_json()),
        ),
    ],
)
async def test_unreadable_output_is_asked_for_twice(bad):
    good = httpx.Response(200, json=reply(answer().model_dump_json()))
    result, seen = await ask(bad, good)
    assert result == answer() and len(seen) == 2
    with pytest.raises(SummaryError) as caught:
        await ask(bad, bad)
    assert (caught.value.code, caught.value.retryable) == ("invalid_output", False)


def test_imagined_speech_marker_matches_the_voice_session():
    assert summaries.IMAGINED_SPEECH == UNHEARD_ERROR


@pytest.mark.parametrize(
    ("turns", "status", "expected"),
    [
        (TURNS, "completed", "pending"),
        (TURNS, "failed", "skipped"),
        ([calls.Turn("agent", "Hello?")], "completed", "skipped"),
        ([calls.Turn("caller", " \n\x00 ")], "completed", "skipped"),
        ([], "completed", "skipped"),
    ],
)
async def test_finishing_a_call_queues_it_once(db, make_org, owner, turns, status, expected):
    org = await make_org()
    call_id, _ = await make_call(db, org, turns, status=status)
    first = await job(owner, call_id)
    assert (first.status, first.attempts, first.org_id) == (expected, 0, org.id)
    async with db.tenant(org.id) as connection:
        await calls.finish_call(
            connection, org.id, call_id, "completed", "again", NOW, None, None, TURNS
        )
    assert await job(owner, call_id) == first


async def test_tenants_are_kept_apart(db, make_org, owner):
    a, b = await make_org(), await make_org()
    call_id, _ = await make_call(db, a)
    async with db.tenant(b.id) as connection:
        assert await summaries.for_calls(connection, a.id, [call_id]) == {}
        assert (
            await connection.execute(text("UPDATE call_summaries SET summary = 'x'"))
        ).rowcount == 0
        assert await connection.scalar(text("SELECT count(*) FROM call_summaries")) == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.tenant(b.id) as connection:
            await connection.execute(
                text("INSERT INTO call_summaries (org_id, call_id) VALUES (:o, :c)"),
                {"o": a.id, "c": uuid.uuid4()},
            )
    # A row for another organisation's call cannot be made under your own.
    other, _ = await make_call(db, a, [])
    await rows(owner, "DELETE FROM call_summaries WHERE call_id = :c", c=other)
    with pytest.raises(IntegrityError):
        async with db.tenant(b.id) as connection:
            await summaries.queue(connection, b.id, other, "completed", TURNS)


async def done(db, org, call_id):
    """Stores a summary the way the worker does, without going through the queue."""
    checked = verify(answer(), TURNS)
    async with db.tenant(org.id) as connection:
        assert await summaries.save(connection, org.id, call_id, 0, model="m", **vars(checked))


async def test_api_shows_the_summary(db, side):
    call_id, lead_id = await make_call(db, side.org)
    other, _ = await make_call(db, side.org, [])
    pending = (await side.sales.get(f"/api/calls/{call_id}")).json()["summary"]
    assert pending.pop("updated_at").endswith("+05:30")
    assert pending == {
        "status": "pending",
        "text": None,
        "interest": "unknown",
        "next_step": None,
        "requirements": [],
        "objections": [],
    }
    await done(db, side.org, call_id)
    response = await side.sales.get(f"/api/calls/{call_id}")
    shown = response.json()["summary"]
    assert shown.pop("updated_at")
    assert shown == {
        "status": "done",
        "text": "The caller wants a 2 BHK in Baner.",
        "interest": "warm",
        "next_step": "Send options.",
        "requirements": verify(answer(), TURNS).requirements,
        "objections": verify(answer(), TURNS).objections,
    }
    assert response.json()["transcript"][shown["objections"][0]["turn"]]["speaker"] == "caller"
    assert "error_code" not in response.text

    listed = (await side.sales.get("/api/calls", params={"lead_id": str(lead_id)})).json()
    assert [item["id"] for item in listed["items"]] == [str(call_id)]
    assert listed["items"][0]["summary"]["status"] == "done"
    everything = (await side.sales.get("/api/calls")).json()["items"]
    assert {item["id"] for item in everything} == {str(call_id), str(other)}


async def test_a_call_without_a_row_has_no_summary(db, side, owner):
    call_id, _ = await make_call(db, side.org)
    await rows(owner, "DELETE FROM call_summaries WHERE call_id = :c", c=call_id)
    assert (await side.sales.get(f"/api/calls/{call_id}")).json()["summary"] is None
    response = await side.sales.post(f"/api/calls/{call_id}/summary/retry")
    assert (response.status_code, response.json()["error"]["code"]) == (409, "conflict")


async def test_retry(db, side, owner, make_client):
    call_id, _ = await make_call(db, side.org)
    url = f"/api/calls/{call_id}/summary/retry"
    response = await side.sales.post(url)
    assert (response.status_code, response.json()["error"]["code"]) == (409, "conflict")
    await rows(
        owner,
        "UPDATE call_summaries SET status = 'failed', attempts = 5, error_code = 'refused',"
        " run_after = now() + interval '1 day' WHERE call_id = :c",
        c=call_id,
    )
    assert (await make_client().post(url)).status_code == 401
    response = await side.sales.post(url)
    assert response.status_code == 200
    assert response.json()["summary"]["status"] == "pending"
    stored = await job(owner, call_id)
    assert (stored.attempts, stored.error_code, stored.lease_until) == (0, None, None)


async def test_another_organisations_call(db, make_side):
    a, b = await make_side(), await make_side()
    call_id, lead_id = await make_call(db, a.org)
    assert (await b.admin.get(f"/api/calls/{call_id}")).status_code == 404
    assert (await b.admin.post(f"/api/calls/{call_id}/summary/retry")).status_code == 404
    assert (await b.admin.get(f"/api/calls?lead_id={lead_id}")).json()["items"] == []
