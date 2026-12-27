"""Shared by the summary, worker and dashboard tests."""

import secrets
from datetime import UTC, datetime
from typing import Any

from fakes import rows

from app.domain import calls, leads
from app.domain.common import Actor
from app.summaries.client import ModelSummary

NOW = datetime(2030, 1, 7, 5, 30, tzinfo=UTC)
TURNS = [
    calls.Turn("agent", "Namaste. Is your budget 2 crore?"),
    calls.Turn("caller", "I want a 2 BHK flat in Baner, Pune."),
    calls.Turn("agent", "What budget?"),
    calls.Turn("caller", "मेरा बजट नब्बे लाख है, रहने के लिए। Price is high."),
]
NO_REQUIREMENTS = dict.fromkeys(
    ("city", "locality", "property_type", "bhk", "budget_min_inr", "budget_max_inr", "purpose",
     "timeline")
)  # fmt: skip


def claim(value: Any, turn: int, quote: str) -> dict:
    return {"value": value, "turn": turn, "quote": quote}


def answer(requirements: dict | None = None, **changes: Any) -> ModelSummary:
    given = {
        "city": claim("Pune", 1, "Pune"),
        "locality": claim("Baner", 1, "in Baner"),
        "bhk": claim(2, 1, "2 BHK"),
        "budget_max_inr": claim(9_000_000, 3, "नब्बे लाख"),
    }
    return ModelSummary.model_validate(
        {
            "summary": "The caller wants a 2 BHK in Baner.",
            "interest": "warm",
            "requirements": NO_REQUIREMENTS | (given if requirements is None else requirements),
            "objections": [{"text": "Finds it costly.", "turn": 3, "quote": "price is HIGH"}],
            "next_step": "Send options.",
            **changes,
        }
    )


async def make_call(
    db, org, turns=TURNS, *, lead: bool = True, status: str = "completed", metrics=None
):
    """A finished call. Returns (call id, lead id or None)."""
    async with db.tenant(org.id) as connection:
        lead_id = None
        if lead:
            phone = "+9198" + "".join(secrets.choice("0123456789") for _ in range(8))
            opened, _ = await leads.open_lead(
                connection, org.id, Actor("ai"), phone, "inbound_call"
            )
            lead_id = opened.id
        call = await calls.start_call(
            connection,
            org.id,
            "exotel",
            secrets.token_hex(12),
            "inbound",
            "fake",
            "model-1",
            lead_id=lead_id,
            started_at=NOW,
        )
        await calls.finish_call(
            connection, org.id, call.id, status, "hangup", NOW, metrics, None, turns
        )
    return call.id, lead_id


async def job(owner, call_id):
    (row,) = await rows(owner, "SELECT * FROM call_summaries WHERE call_id = :c", c=call_id)
    return row


async def queue_first(owner, *call_ids) -> None:
    """Makes these the next jobs claimed, ahead of anything other tests have left queued."""
    for call_id in call_ids:
        # Minus the time since 1970: a date far in the past, earlier for every later use.
        await rows(
            owner,
            "UPDATE call_summaries SET lease_until = NULL,"
            " run_after = to_timestamp(-extract(epoch FROM clock_timestamp())) WHERE call_id = :c",
            c=call_id,
        )
