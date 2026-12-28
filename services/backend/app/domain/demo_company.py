"""A company made to be handed to a reviewer (docs/demo-pack.md): listings, logins and samples.

The samples are written in app/demo/samples.json. Their times are relative to the moment of the
run, and homes, prices and visit times in their words are filled from the rows just made, so they
cannot drift. Sample numbers do not exist: the callback check refuses them.
"""

import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db import Database
from app.domain import auth, callback_settings, demo_listings, followups, property_images
from app.domain.calls import SAMPLE_PROVIDER
from app.domain.common import Actor, DomainError, NotFound, record_audit
from app.domain.visits import require_aware

ZONE = ZoneInfo("Asia/Kolkata")
SYSTEM = Actor("system")
# Today's calls are squeezed into the day so far if it has been at least this long.
_SHORTEST_DAY = timedelta(minutes=8)
_USUAL_DAY = timedelta(minutes=240)
# Easy to read out and copy: no look-alikes, and nothing at the ends that copying can lose.
_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"
_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9-]+)(?:\.([a-z_]+))?\}")


@dataclass(frozen=True)
class Made:
    org_id: UUID
    slug: str
    name: str
    admin_email: str
    sales_email: str
    admin_password: str = field(repr=False)
    sales_password: str = field(repr=False)
    listings: int
    leads: int
    calls: int
    moved_from: str | None
    """The slug of the company that had the line."""


@dataclass
class _Run:
    connection: AsyncConnection
    org_id: UUID
    now: datetime
    """In the organisation's timezone."""
    values: dict[str, dict[str, Any]]
    """What fills the placeholders: by home reference, visit key and follow-up key."""

    def at(self, moment: dict[str, Any]) -> datetime:
        """A day relative to today and a local time."""
        day = self.now.date() + timedelta(days=moment["day"])
        return datetime.combine(day, time.fromisoformat(moment["time"]), ZONE)

    def ago(self, minutes: int) -> datetime:
        """A moment earlier today; just after midnight, the same spacing within today."""
        since_midnight = self.now - datetime.combine(self.now.date(), time(), ZONE)
        factor = 1.0
        if since_midnight >= _SHORTEST_DAY:
            factor = min(1.0, since_midnight / _USUAL_DAY)
        return self.now - timedelta(minutes=minutes) * factor

    def fill(self, value: Any) -> Any:
        if isinstance(value, str):
            return _PLACEHOLDER.sub(self._word, value)
        if isinstance(value, dict):
            return {key: self.fill(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.fill(item) for item in value]
        return value

    def _word(self, found: re.Match) -> str:
        key, name = found.groups()
        return self.values[key][name] if name else self.values[key][""]


def _word(length: int) -> str:
    return "".join(secrets.choice(_LETTERS) for _ in range(length))


def _password() -> str:
    """About 79 bits, as abcd-efgh-jkmn-pqrs."""
    return "-".join(_word(4) for _ in range(4))


def _money(rupees: int, lakh: str = "lakh", crore: str = "crore") -> str:
    if rupees >= 10_000_000:
        return f"{rupees / 10_000_000:g} {crore}"
    return f"{rupees / 100_000:g} {lakh}"


def _clock(moment: datetime, minutes: bool = False) -> str:
    hour, half = moment.hour % 12 or 12, "AM" if moment.hour < 12 else "PM"
    return f"{hour}:{moment:%M} {half}" if minutes or moment.minute else f"{hour} {half}"


def _times(moment: datetime) -> dict[str, str]:
    day = f"{moment:%A} {moment.day} {moment:%B}"
    return {"day": day, "time": _clock(moment), "when": f"{day} at {_clock(moment, True)}"}


def _turn_times(turns: list[list[str]]) -> tuple[list[int], timedelta]:
    """When each turn starts, in milliseconds, and how long the call ran."""
    starts, at = [], 0
    for _, words in turns:
        starts.append(at)
        at += max(1200, len(words) * 55)
    return starts, timedelta(milliseconds=at)


async def create(
    db: Database,
    *,
    now: datetime,
    data_dir: str,
    folder: Path,
    line: str | None = None,
) -> Made:
    """Makes a new company in one transaction, with the owner role's database. Deletes nothing.

    `folder` holds properties.json, the pictures and samples.json.
    """
    now = require_aware(now).astimezone(ZONE).replace(microsecond=0)
    listings = demo_listings.load_listings(folder)
    samples = json.loads((folder / "samples.json").read_text(encoding="utf-8"))
    slug = f"demo-{now:%Y%m%d-%H%M%S}"
    async with property_images.removed_on_failure() as written:
        async with db.anonymous() as connection:
            org_id = await connection.scalar(
                text(
                    "INSERT INTO organizations (name, slug, agent_name, timezone, is_demo)"
                    " VALUES (:name, :slug, :agent, :zone, true)"
                    " ON CONFLICT (slug) DO NOTHING RETURNING id"
                ),
                {
                    "name": samples["company"],
                    "slug": slug,
                    "agent": samples["agent_name"],
                    "zone": ZONE.key,
                },
            )
            if org_id is None:
                raise DomainError("conflict", f"{slug} already exists. Run it again in a moment.")
            await connection.execute(
                text(
                    "INSERT INTO visit_hours (org_id, weekday, opens, closes)"
                    " SELECT :org, day, '10:00', '18:00' FROM generate_series(0, 6) day"
                ),
                {"org": org_id},
            )
            await record_audit(connection, org_id, SYSTEM, "org.created", "organization", org_id)
            moved_from = await _give_line(connection, org_id, slug, line) if line else None
            result, _ = await demo_listings.add_listings(
                connection,
                org_id,
                SYSTEM,
                listings,
                data_dir=data_dir,
                now=now,
                written=written,
            )
            users, passwords, tag = {}, {}, _word(5)
            for role in ("admin", "sales"):
                passwords[role] = _password()
                users[role] = await auth.create_user(
                    connection,
                    org_id,
                    SYSTEM,
                    email=f"{role}-{tag}@demo.example",
                    full_name=samples["users"][role],
                    password=passwords[role],
                    role=role,
                    takes_visits=role == "sales",
                )
            await callback_settings.create_form(
                connection, org_id, SYSTEM, samples["form_name"], samples["consent_text"]
            )
            run = _Run(connection, org_id, now, {"company": {"": samples["company"]}})
            await _add_samples(run, samples, users["sales"])
    return Made(
        org_id=org_id,
        slug=slug,
        name=samples["company"],
        admin_email=users["admin"].email,
        sales_email=users["sales"].email,
        admin_password=passwords["admin"],
        sales_password=passwords["sales"],
        listings=result.created,
        leads=len(samples["leads"]),
        calls=len(samples["calls"]),
        moved_from=moved_from,
    )


async def _give_line(connection: AsyncConnection, org_id: UUID, slug: str, line: str) -> str | None:
    """Adds the line, or moves it from the company that has it and returns that one's slug."""
    had = (
        await connection.execute(
            text(
                "SELECT p.org_id, o.slug FROM phone_lines p JOIN organizations o ON o.id = p.org_id"
                " WHERE p.e164 = :line FOR UPDATE OF p"
            ),
            {"line": line},
        )
    ).one_or_none()
    await connection.execute(
        text(
            "INSERT INTO phone_lines (e164, org_id) VALUES (:line, :org)"
            " ON CONFLICT (e164) DO UPDATE SET org_id = excluded.org_id"
        ),
        {"line": line, "org": org_id},
    )
    if had is None:
        return None
    for owner_id in (had.org_id, org_id):
        await record_audit(
            connection,
            owner_id,
            SYSTEM,
            "phone_line.moved",
            "phone_line",
            data={"ending": line[-4:], "from": had.slug, "to": slug},
        )
    return had.slug


async def _add_samples(run: _Run, samples: dict, sales: auth.User) -> None:
    await _home_values(run)

    # Visit and follow-up times first: the words of the calls name them.
    for visit in samples["visits"]:
        visit["starts"] = run.at(visit)
    taken: set[int] = set()
    for visit in samples["visits"]:
        number = 1000 + secrets.randbelow(9000)
        while number in taken:
            number = 1000 + secrets.randbelow(9000)
        taken.add(number)
        visit["reference"] = f"V-{number}"
        run.values[visit["key"]] = {
            **_times(visit["starts"]),
            "ref": visit["reference"],
            "ref_spoken": " ".join(f"V{number}"),
        }

    calls = {call["key"]: call for call in samples["calls"]}
    for call in calls.values():
        when = call["when"]
        call["started"] = run.ago(when["minutes_ago"]) if "minutes_ago" in when else run.at(when)
    for followup in samples["followups"]:
        if followup["due"] != "call_end":
            followup["due_at"] = run.at(followup["due"])
            run.values[followup["key"]] = _times(followup["due_at"])

    for call in calls.values():
        call["turns"] = run.fill(call["turns"])
        call["summary"] = run.fill(call["summary"])
        call["starts_ms"], length = _turn_times(call["turns"])
        call["ended"] = min(call["started"] + length, run.now)

    leads = {lead["key"]: lead for lead in samples["leads"]}
    for lead in leads.values():
        await _add_lead(run, lead, calls, sales)
    for call in calls.values():
        await _add_call(run, call, leads[call["lead"]])
    for visit in samples["visits"]:
        await _add_visit(run, visit, leads[visit["lead"]], calls.get(visit.get("call")), sales)
    for followup in samples["followups"]:
        await _add_followup(run, followup, leads[followup["lead"]], calls[followup["call"]])
    for lead in leads.values():
        await _finish_lead(run, lead)


async def _home_values(run: _Run) -> None:
    rows = await run.connection.execute(
        text(
            "SELECT id, external_ref, name, locality, price_inr, carpet_area_sqft, possession,"
            " available FROM properties WHERE org_id = :org"
        ),
        {"org": run.org_id},
    )
    for row in rows:
        run.values[row.external_ref] = {
            "id": row.id,
            "name": row.name,
            "locality": row.locality,
            "price": _money(row.price_inr),
            "price_hi": _money(row.price_inr, "लाख", "करोड़"),
            "area": f"{row.carpet_area_sqft} square feet",
            "possession": row.possession or "",
        }


async def _activity(
    run: _Run,
    lead: dict,
    kind: str,
    summary: str,
    at: datetime,
    data: dict[str, Any] | None = None,
    actor: Actor = SYSTEM,
) -> None:
    await run.connection.execute(
        text(
            "INSERT INTO activities (org_id, lead_id, actor_type, actor_user_id, kind, summary,"
            " data, created_at) VALUES (:org, :lead, :type, :user, :kind, :summary,"
            " CAST(:data AS jsonb), :at)"
        ),
        {
            "org": run.org_id,
            "lead": lead["id"],
            "type": actor.type,
            "user": actor.user_id,
            "kind": kind,
            "summary": summary,
            "data": json.dumps(data or {}, default=str),
            "at": min(at, run.now),
        },
    )
    lead["updated"] = max(lead["updated"], min(at, run.now))


async def _add_lead(run: _Run, lead: dict, calls: dict[str, dict], sales: auth.User) -> None:
    moment = lead["created"]
    created = calls[moment["call"]]["started"] if "call" in moment else run.at(moment)
    customer_id = await run.connection.scalar(
        text(
            "INSERT INTO customers (org_id, phone_e164, name, created_at)"
            " VALUES (:org, :phone, :name, :at) RETURNING id"
        ),
        {"org": run.org_id, "phone": lead["phone"], "name": lead["name"], "at": created},
    )
    lead["customer_id"] = customer_id
    lead["id"] = await run.connection.scalar(
        text(
            "INSERT INTO leads (org_id, customer_id, assigned_user_id, source, status,"
            " created_at, updated_at) VALUES (:org, :customer, :user, :source, :status, :at, :at)"
            " RETURNING id"
        ),
        {
            "org": run.org_id,
            "customer": customer_id,
            "user": sales.id if lead["assigned"] else None,
            "source": lead["source"],
            "status": lead["status"],
            "at": created,
        },
    )
    lead["updated"] = created
    await _activity(
        run,
        lead,
        "lead_created",
        "Lead created.",
        created,
        {"source": lead["source"], "status": "new"},
    )


async def _add_call(run: _Run, call: dict, lead: dict) -> None:
    started, ended = call["started"], call["ended"]
    direction = call["direction"]
    call["id"] = await run.connection.scalar(
        text(
            "INSERT INTO calls (org_id, customer_id, lead_id, telephony_provider,"
            " provider_call_id, direction, voice_provider, voice_model, status, end_reason,"
            " started_at, ended_at) VALUES (:org, :customer, :lead, :sample, :external,"
            " :direction, :sample, :sample, 'completed', :reason, :started, :ended) RETURNING id"
        ),
        {
            "org": run.org_id,
            "customer": lead["customer_id"],
            "lead": lead["id"],
            "sample": SAMPLE_PROVIDER,
            "external": uuid4().hex,
            "direction": direction,
            "reason": call["end_reason"],
            "started": started,
            "ended": ended,
        },
    )
    await run.connection.execute(
        text(
            "INSERT INTO transcript_turns (org_id, call_id, seq, speaker, text, start_ms)"
            " VALUES (:org, :call, :seq, :speaker, :text, :start)"
        ),
        [
            {
                "org": run.org_id,
                "call": call["id"],
                "seq": seq,
                "speaker": speaker,
                "text": words,
                "start": start,
            }
            for seq, ((speaker, words), start) in enumerate(
                zip(call["turns"], call["starts_ms"], strict=True)
            )
        ],
    )
    seconds = round((ended - started).total_seconds())
    actor = Actor("ai", call_id=call["id"])
    await _activity(
        run,
        lead,
        "call",
        f"{direction.title()} call completed, {seconds // 60} min {seconds % 60} s.",
        ended,
        {"call_id": call["id"], "status": "completed", "end_reason": call["end_reason"]},
        actor,
    )
    await _add_summary(run, call, lead, actor)


async def _add_summary(run: _Run, call: dict, lead: dict, actor: Actor) -> None:
    """Saved as the worker saves one, and fills the lead's requirements as it does."""
    summary = call["summary"]
    at = min(call["ended"] + timedelta(seconds=20), run.now)
    requirements = [
        {"field": name, "value": claim["value"], "quote": claim["quote"], "turn": claim["turn"]}
        for name, claim in summary["requirements"].items()
    ]
    await run.connection.execute(
        text(
            "INSERT INTO call_summaries (org_id, call_id, status, attempts, run_after, summary,"
            " interest, requirements, objections, next_step, model, created_at, updated_at)"
            " VALUES (:org, :call, 'done', 1, :at, :summary, :interest,"
            " CAST(:requirements AS jsonb), CAST(:objections AS jsonb), :next, :model, :at, :at)"
        ),
        {
            "org": run.org_id,
            "call": call["id"],
            "at": at,
            "summary": summary["summary"],
            "interest": summary["interest"],
            "requirements": json.dumps(requirements),
            "objections": json.dumps(summary["objections"]),
            "next": summary["next_step"],
            "model": SAMPLE_PROVIDER,
        },
    )
    # A later call's word replaces an earlier one's. The calls are not listed in time order.
    known = lead.setdefault("known", {})
    for item in requirements:
        if item["field"] not in known or known[item["field"]][1] < at:
            known[item["field"]] = (item["value"], at, call["id"])
    await _activity(
        run,
        lead,
        "call_summary",
        f"Call summary: {summary['summary']}",
        at,
        {"call_id": call["id"], "interest": summary["interest"]},
        actor,
    )


async def _add_visit(
    run: _Run, visit: dict, lead: dict, call: dict | None, sales: auth.User
) -> None:
    starts = visit["starts"]
    home = run.values[visit["home"]]
    who = Actor("ai", call_id=call["id"]) if call else Actor("user", user_id=sales.id)
    booked = call["ended"] if call else run.at(visit["booked"])
    visit_id = await run.connection.scalar(
        text(
            "INSERT INTO visits (org_id, lead_id, property_id, assigned_user_id, call_id,"
            " starts_at, ends_at, status, reference, idempotency_key, created_at)"
            " SELECT :org, :lead, :property, :user, :call, :starts,"
            " CAST(:starts AS timestamptz) + make_interval(mins => o.visit_minutes), :status,"
            " :reference, :key, :at FROM organizations o WHERE o.id = :org RETURNING id"
        ),
        {
            "org": run.org_id,
            "lead": lead["id"],
            "property": home["id"],
            "user": sales.id,
            "call": who.call_id,
            "starts": starts,
            "status": visit["status"],
            "reference": visit["reference"],
            "key": f"sample-{uuid4().hex}",
            "at": booked,
        },
    )
    said = f"{starts:%a} {starts.day} {starts:%b} at {starts:%H:%M}"
    data = {"visit_id": visit_id, "property_id": home["id"], "starts_at": starts.isoformat()}
    await _activity(
        run,
        lead,
        "visit_booked",
        f"Visit to {home['name']} booked for {said} with {sales.full_name} ({visit['reference']}).",
        booked,
        data,
        who,
    )
    by_sales = Actor("user", user_id=sales.id)
    if visit["status"] == "cancelled":
        await _activity(
            run,
            lead,
            "visit_cancelled",
            f"Visit to {home['name']} on {said} cancelled ({visit['reference']}).",
            run.at(visit["cancelled"]),
            {"visit_id": visit_id},
            by_sales,
        )
    elif visit["status"] == "attended":
        await _activity(
            run,
            lead,
            "visit_attended",
            f"Visit to {home['name']} on {said} attended.",
            starts + timedelta(hours=1),
            {"visit_id": visit_id},
            by_sales,
        )


async def _add_followup(run: _Run, followup: dict, lead: dict, call: dict) -> None:
    created = call["ended"]
    due = followup.get("due_at", created)
    followup_id = await run.connection.scalar(
        text(
            "INSERT INTO followups (org_id, lead_id, call_id, kind, reason, due_at, handler,"
            " created_at) VALUES (:org, :lead, :call, :kind, :reason, :due, 'person', :at)"
            " RETURNING id"
        ),
        {
            "org": run.org_id,
            "lead": lead["id"],
            "call": call["id"],
            "kind": followup["kind"],
            "reason": followup["reason"],
            "due": due,
            "at": created,
        },
    )
    await _activity(
        run,
        lead,
        "followup_created",
        f"{followups.KINDS[followup['kind']]}: follow-up added, due {due.day} {due:%b %H:%M}."
        f" {followup['reason']}",
        created,
        {"followup_id": followup_id, "kind": followup["kind"], "due_at": due.isoformat()},
        Actor("ai", call_id=call["id"]),
    )


async def _finish_lead(run: _Run, lead: dict) -> None:
    """The requirements the calls left on the lead, its last change and a later status change."""
    if "status_changed" in lead:
        await _activity(
            run,
            lead,
            "status_changed",
            f"Status changed from visit_scheduled to {lead['status']}.",
            run.at(lead["status_changed"]),
            {"old": {"status": "visit_scheduled"}, "new": {"status": lead["status"]}},
        )
    known = lead.get("known", {})
    sources = {
        name: {"source": "ai_call", "call_id": str(call_id), "at": at.isoformat()}
        for name, (_, at, call_id) in known.items()
    }
    # Column names come from the fixed list below, never from the file.
    columns = (
        "city",
        "locality",
        "property_type",
        "bhk",
        "budget_min_inr",
        "budget_max_inr",
        "purpose",
        "timeline",
    )
    values = {name: known[name][0] if name in known else None for name in columns}
    await run.connection.execute(
        text(
            "UPDATE leads SET city = :city, locality = :locality, property_type = :property_type,"
            " bhk = :bhk, budget_min_inr = :budget_min_inr, budget_max_inr = :budget_max_inr,"
            " purpose = :purpose, timeline = :timeline, field_sources = CAST(:sources AS jsonb),"
            " updated_at = :updated WHERE org_id = :org AND id = :id"
        ),
        {
            **values,
            "sources": json.dumps(sources),
            "updated": lead["updated"],
            "org": run.org_id,
            "id": lead["id"],
        },
    )


async def guide(connection: AsyncConnection, org_id: UUID) -> dict[str, str | None]:
    """Where the demo guide's buttons go. Not found for a company that is not a demo."""
    params = {"org": org_id, "sample": SAMPLE_PROVIDER}
    if not await connection.scalar(
        text("SELECT is_demo FROM organizations WHERE id = :org"), params
    ):
        raise NotFound("Demo guide")
    forms = await callback_settings.list_forms(connection, org_id)
    # The most to show: a visit booked on it, then the most noted, then the longest.
    call_id = await connection.scalar(
        text(
            "SELECT c.id FROM calls c JOIN call_summaries s ON s.call_id = c.id"
            " WHERE c.org_id = :org AND c.telephony_provider = :sample AND s.status = 'done'"
            " ORDER BY EXISTS (SELECT 1 FROM visits v WHERE v.org_id = c.org_id"
            "  AND v.call_id = c.id AND v.status = 'booked') DESC,"
            " jsonb_array_length(s.requirements) + jsonb_array_length(s.objections) DESC,"
            " (SELECT count(*) FROM transcript_turns t WHERE t.call_id = c.id) DESC,"
            " c.started_at DESC, c.id LIMIT 1"
        ),
        params,
    )
    return {
        "enquiry_key": next((form.key for form in forms if form.active), None),
        "call_id": None if call_id is None else str(call_id),
    }
