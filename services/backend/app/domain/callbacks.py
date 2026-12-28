"""Callbacks (docs/callbacks.md): whether to call, and what became of each attempt.

A callback comes from an enquiry form or from a follow-up given to the AI (docs/ai-followups.md).
Anything unknown means no call. Lock order is customer, then lead, then callback (and its
follow-up), then the organisation's callback settings.
"""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import phonenumbers
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain import callback_settings, followups, leads
from app.domain.callback_settings import OrgSettings
from app.domain.common import (
    Actor,
    DomainError,
    NotFound,
    record_activity,
    record_audit,
)
from app.domain.phones import normalize_phone
from app.domain.visits import org_timezone

SYSTEM = Actor("system")
TOKEN_TTL = timedelta(minutes=3)
RETRY_AFTER = (timedelta(hours=1), timedelta(hours=4))
BUSY_WAIT = timedelta(seconds=15)
CUSTOMER_WINDOW = timedelta(days=7)
# How long a follow-up waits while its customer has another callback active.
FOLLOWUP_WAIT = timedelta(minutes=1)
# How long a callback waits while its customer is on a call with us.
ON_CALL_WAIT = timedelta(minutes=1)
# How long after the longest possible call an answered attempt is given up.
ANSWERED_GRACE = timedelta(minutes=2)
CLOSED_BY_PROVIDER = ("busy", "no_answer", "failed")
_CLOSED_LEADS = ("converted", "lost", "do_not_contact")

_WHY = {
    "mode_off": "automatic calls are off",
    "not_enabled": "callbacks are not switched on",
    "no_approval": "there is no current approval to call",
    "no_consent": "no consent is recorded",
    "not_test_number": "only test numbers are being called",
    "foreign_number": "not an Indian mobile or landline",
    "consent_expired": "the consent is too old",
    "lead_closed": "the lead is closed",
    "already_spoken": "they have been spoken to since",
    "attempts_used": "no attempts are left",
}


@dataclass(frozen=True)
class CallbackConfig:
    """The server's own switches."""

    mode: Literal["off", "dev", "test", "live"] = "off"
    test_numbers: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Facts:
    """Everything the check looks at, already loaded."""

    mode: str
    test_numbers: frozenset[str]
    settings: OrgSettings
    zone: ZoneInfo
    approved: bool
    consented_at: datetime | None
    opted_out: bool
    phone: str
    lead_status: str
    spoken_since: bool
    callback_attempts: int
    customer_attempts: int
    """In the last 7 days, across callbacks. Counted in live mode only."""
    active_attempts: int
    on_call: bool
    """A call with this customer is in progress. One whose gateway died counts until the worker
    closes it, at most the longest call plus LOST_GRACE later."""


@dataclass(frozen=True)
class Decision:
    action: Literal["call", "wait", "block"]
    reason: str | None = None
    until: datetime | None = None


@dataclass(frozen=True)
class Enquiry:
    """What the public form sent. Unverified: anyone can type any number."""

    name: str
    phone: str
    message: str | None = None
    city: str | None = None
    bhk: int | None = None
    budget_max_inr: int | None = None
    page_url: str | None = None


@dataclass(frozen=True)
class Dial:
    attempt_id: UUID
    phone: str
    caller_id: str
    token: str

    def __repr__(self) -> str:  # never the number or the token
        return f"Dial({self.attempt_id})"


@dataclass(frozen=True)
class Attempt:
    status: str
    started_at: datetime
    call_id: UUID | None


@dataclass(frozen=True)
class Callback:
    id: UUID
    status: str
    reason: str | None
    enquired_at: datetime | None
    next_attempt_at: datetime | None
    attempts: list[Attempt]
    followup_id: UUID | None = None
    purpose: str | None = None
    """The follow-up's reason."""


@dataclass(frozen=True)
class Locked:
    id: UUID
    customer_id: UUID
    lead_id: UUID
    enquiry_id: UUID | None
    """One of enquiry_id and followup_id is set."""
    followup_id: UUID | None
    status: str
    next_attempt_at: datetime | None
    phone: str
    opted_out: bool
    lead_status: str


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).digest()


def _indian(phone: str) -> bool:
    try:
        number = phonenumbers.parse(phone, None)
    except phonenumbers.NumberParseException:
        return False
    kinds = phonenumbers.PhoneNumberType
    return (
        number.country_code == 91
        and phonenumbers.is_valid_number(number)
        and phonenumbers.number_type(number)
        in (kinds.MOBILE, kinds.FIXED_LINE, kinds.FIXED_LINE_OR_MOBILE)
    )


def _opening(now: datetime, zone: ZoneInfo, settings: OrgSettings) -> datetime | None:
    """`now` if calling is open, else when it next opens."""
    local = now.astimezone(zone)
    for ahead in range(8):
        day = local.date() + timedelta(days=ahead)
        if day.weekday() not in settings.weekdays:
            continue
        opens = datetime.combine(day, settings.opens, zone)
        if local < opens:
            return opens
        if ahead == 0 and local < datetime.combine(day, settings.closes, zone):
            return now
    return None


def decide(facts: Facts, now: datetime) -> Decision:
    """Call, wait or block, in the order of docs/callbacks.md."""

    def block(reason: str) -> Decision:
        return Decision("block", reason)

    settings = facts.settings
    if facts.mode not in ("dev", "test", "live"):
        return block("mode_off")
    if not settings.enabled or not settings.caller_id:
        return block("not_enabled")
    if not facts.approved:
        return block("no_approval")
    if facts.consented_at is None:
        return block("no_consent")
    if facts.opted_out:
        return block("do_not_contact")
    if facts.mode == "test" and facts.phone not in facts.test_numbers:
        return block("not_test_number")
    if not _indian(facts.phone):
        return block("foreign_number")
    consent_ends = facts.consented_at + timedelta(days=settings.consent_days)
    if now >= consent_ends:
        return block("consent_expired")
    if facts.lead_status in _CLOSED_LEADS:
        return block("lead_closed")
    if facts.spoken_since:
        return block("already_spoken")
    if max(facts.callback_attempts, facts.customer_attempts) >= settings.max_attempts:
        return block("attempts_used")
    opening = _opening(now, facts.zone, settings)
    if opening is None or opening >= consent_ends:
        return block("consent_expired")
    if opening > now:
        return Decision("wait", until=opening)
    if facts.on_call:
        return Decision("wait", until=now + ON_CALL_WAIT)
    if facts.active_attempts >= settings.max_concurrent:
        return Decision("wait", until=now + BUSY_WAIT)
    return Decision("call")


async def _lock(connection: AsyncConnection, org_id: UUID, callback_id: UUID) -> Locked:
    """Locks the customer, the lead and the callback, in that order."""
    params = {"org": org_id, "id": callback_id}
    customer_id = await connection.scalar(
        text("SELECT customer_id FROM callbacks WHERE org_id = :org AND id = :id"), params
    )
    if customer_id is None:
        raise NotFound("Callback")
    customer = (
        await connection.execute(
            text(
                "SELECT phone_e164, do_not_contact_at FROM customers"
                " WHERE org_id = :org AND id = :customer FOR UPDATE"
            ),
            {"org": org_id, "customer": customer_id},
        )
    ).one()
    # Only now is the lead fixed: moving a callback to another lead needs the customer lock.
    lead_id = await connection.scalar(
        text("SELECT lead_id FROM callbacks WHERE org_id = :org AND id = :id"), params
    )
    lead = await leads.get_lead(connection, org_id, lead_id, for_update=True)
    row = (
        await connection.execute(
            text(
                "SELECT enquiry_id, followup_id, status, next_attempt_at FROM callbacks"
                " WHERE org_id = :org AND id = :id FOR UPDATE"
            ),
            params,
        )
    ).one()
    return Locked(
        callback_id,
        customer_id,
        lead_id,
        row.enquiry_id,
        row.followup_id,
        row.status,
        row.next_attempt_at,
        customer.phone_e164,
        customer.do_not_contact_at is not None,
        lead.status,
    )


async def _facts(
    connection: AsyncConnection,
    org_id: UUID,
    callback: Locked,
    settings: OrgSettings,
    config: CallbackConfig,
    now: datetime,
) -> tuple[Facts, UUID | None]:
    """The facts and the approval an attempt would rest on."""
    approval = await callback_settings.valid_approval(
        connection, org_id, settings.caller_id, config.mode, now
    )
    params = {
        "org": org_id,
        "callback": callback.id,
        "customer": callback.customer_id,
        "enquiry": callback.enquiry_id,
        "followup": callback.followup_id,
        "since": now - CUSTOMER_WINDOW,
    }
    if callback.followup_id is None:
        consent_query = (
            "SELECT submitted_at FROM enquiries WHERE org_id = :org AND id = :enquiry"
            " AND consent_text ~ '\\S'"
        )
        # A call that started at or after the enquiry counts.
        after = ">="
    else:
        consent_query = (
            "SELECT consent_at FROM followups WHERE org_id = :org AND id = :followup"
            " AND consent_basis IS NOT NULL"
        )
        # The call in which they asked started before they did, and does not count.
        after = ">"
    consented_at = await connection.scalar(text(consent_query), params)
    spoken = await connection.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM calls c JOIN transcript_turns t ON t.call_id = c.id"
            " WHERE c.org_id = :org AND c.customer_id = :customer AND c.status = 'completed'"
            f" AND c.started_at {after} :enquired AND t.speaker = 'caller' AND t.text ~ '\\S')"
        ),
        {**params, "enquired": consented_at},
    )
    counts = (
        await connection.execute(
            text(
                "SELECT count(*) FILTER (WHERE a.callback_id = :callback) AS this_one,"
                " count(*) FILTER (WHERE a.started_at > :since) AS recent"
                " FROM callback_attempts a JOIN callbacks b ON b.id = a.callback_id"
                " WHERE a.org_id = :org AND b.customer_id = :customer"
            ),
            params,
        )
    ).one()
    active = await connection.scalar(
        text(
            "SELECT count(*) FROM callback_attempts WHERE org_id = :org"
            " AND status IN ('dialing', 'answered')"
        ),
        params,
    )
    on_call = await connection.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM calls WHERE org_id = :org AND customer_id = :customer"
            " AND status = 'in_progress')"
        ),
        params,
    )
    facts = Facts(
        mode=config.mode,
        test_numbers=config.test_numbers,
        settings=settings,
        zone=await org_timezone(connection, org_id),
        approved=approval is not None,
        consented_at=consented_at,
        opted_out=callback.opted_out,
        phone=callback.phone,
        lead_status=callback.lead_status,
        spoken_since=spoken,
        callback_attempts=counts.this_one,
        # In test and dev the numbers are the owner's own: rehearsing uses up nothing.
        customer_attempts=counts.recent if config.mode == "live" else 0,
        active_attempts=active,
        on_call=on_call,
    )
    return facts, approval.id if approval else None


async def _set(
    connection: AsyncConnection,
    org_id: UUID,
    callback_id: UUID,
    status: str,
    now: datetime,
    *,
    reason: str | None = None,
    next_attempt_at: datetime | None = None,
) -> None:
    await connection.execute(
        text(
            "UPDATE callbacks SET status = :status, reason = :reason, next_attempt_at = :next,"
            " claimed_until = NULL, updated_at = :now WHERE org_id = :org AND id = :id"
        ),
        {
            "status": status,
            "reason": reason,
            "next": next_attempt_at,
            "now": now,
            "org": org_id,
            "id": callback_id,
        },
    )


async def _give_to_a_person(
    connection: AsyncConnection, org_id: UUID, lead_id: UUID, reason: str, now: datetime
) -> None:
    """A lead is never lost: when the AI will not call, a person is asked to."""
    try:
        await followups.create_followup(
            connection,
            org_id,
            SYSTEM,
            lead_id,
            "callback",
            f"Enquiry callback not made: {_WHY.get(reason, reason)}.",
            now,
        )
    except DomainError as error:
        if error.code != "do_not_contact":
            raise  # an opted-out customer is left alone


async def _block(
    connection: AsyncConnection, org_id: UUID, callback: Locked, reason: str, now: datetime
) -> None:
    await _set(connection, org_id, callback.id, "blocked", now, reason=reason)
    await _hand_over(connection, org_id, callback, reason, now)


async def _hand_over(
    connection: AsyncConnection, org_id: UUID, callback: Locked, reason: str, now: datetime
) -> None:
    """A follow-up's callback gives back that follow-up; an enquiry's makes one."""
    if callback.followup_id is None:
        await _give_to_a_person(connection, org_id, callback.lead_id, reason, now)
    elif callback.opted_out:
        await followups.suppress(connection, org_id, callback.followup_id)
    else:
        why = _WHY.get(reason, reason)
        await followups.hand_back(connection, org_id, callback.followup_id, why, now)


async def submit(
    connection: AsyncConnection,
    org_id: UUID,
    form_id: UUID,
    enquiry: Enquiry,
    config: CallbackConfig,
    now: datetime,
) -> None:
    """Saves the enquiry and queues or blocks its callback. Says nothing about the number."""
    consent_text = await connection.scalar(
        text("SELECT consent_text FROM enquiry_forms WHERE org_id = :org AND id = :id AND active"),
        {"org": org_id, "id": form_id},
    )
    if consent_text is None:
        raise NotFound("Form")
    phone = normalize_phone(enquiry.phone)
    lead, _ = await leads.open_lead(connection, org_id, SYSTEM, phone, "web")
    # Fill blanks only: the sender has not shown that the number is theirs.
    customer = await leads.get_or_create_customer(
        connection, org_id, phone, enquiry.name, replace_name=False
    )
    lead = await leads.get_lead(connection, org_id, lead.id, for_update=True)
    if customer.do_not_contact_at is None:
        asked = {"city": enquiry.city, "bhk": enquiry.bhk}
        if lead.budget_min_inr is None:
            asked["budget_max_inr"] = enquiry.budget_max_inr
        blanks = {
            name: value
            for name, value in asked.items()
            if value not in (None, "") and getattr(lead, name) is None
        }
        if blanks:
            await leads.update_requirements(
                connection, org_id, lead.id, SYSTEM, leads.Requirements(**blanks), now=now
            )

    enquiry_id = await connection.scalar(
        text(
            "INSERT INTO enquiries (org_id, form_id, lead_id, consent_text, page_url, message,"
            " submitted_at) VALUES (:org, :form, :lead, :consent, :page, :message, :now)"
            " RETURNING id"
        ),
        {
            "org": org_id,
            "form": form_id,
            "lead": lead.id,
            "consent": consent_text,
            "page": enquiry.page_url,
            "message": enquiry.message,
            "now": now,
        },
    )
    summary = "Sent an enquiry form and asked for a call."
    if enquiry.message:
        summary += f" They wrote: “{enquiry.message}”"
    await record_activity(connection, org_id, lead.id, SYSTEM, "enquiry", summary)

    active = (
        await connection.execute(
            text(
                "SELECT id, status FROM callbacks WHERE org_id = :org AND customer_id = :customer"
                " AND status IN ('queued', 'dialing', 'in_call') FOR UPDATE"
            ),
            {"org": org_id, "customer": customer.id},
        )
    ).one_or_none()
    if active and active.status != "queued":
        return  # a call is under way; it covers this enquiry too
    if active:
        # The newer consent takes over. The attempts and the waiting time stay, so sending the
        # form again never brings a call forward.
        callback_id = active.id
        await connection.execute(
            text(
                "UPDATE callbacks SET lead_id = :lead, enquiry_id = :enquiry, followup_id = NULL,"
                " updated_at = :now WHERE org_id = :org AND id = :id"
            ),
            {
                "lead": lead.id,
                "enquiry": enquiry_id,
                "now": now,
                "org": org_id,
                "id": callback_id,
            },
        )
    else:
        callback_id = await connection.scalar(
            text(
                "INSERT INTO callbacks (org_id, lead_id, customer_id, enquiry_id, status,"
                " next_attempt_at, created_at, updated_at) VALUES (:org, :lead, :customer,"
                " :enquiry, 'queued', :now, :now, :now) RETURNING id"
            ),
            {
                "org": org_id,
                "lead": lead.id,
                "customer": customer.id,
                "enquiry": enquiry_id,
                "now": now,
            },
        )
    callback = await _lock(connection, org_id, callback_id)
    settings = await callback_settings.read(connection, org_id)
    facts, _ = await _facts(connection, org_id, callback, settings, config, now)
    decision = decide(facts, now)
    if decision.action == "block":
        await _block(connection, org_id, callback, decision.reason, now)
    elif decision.action == "wait" and not active:
        await _set(connection, org_id, callback_id, "queued", now, next_attempt_at=decision.until)


async def claim(connection: AsyncConnection, now: datetime, lease_s: int) -> tuple | None:
    """(org_id, callback_id) of a due callback, across organisations."""
    row = (
        await connection.execute(
            text("SELECT org_id, callback_id FROM claim_callback(:now, :lease)"),
            {"now": now, "lease": lease_s},
        )
    ).one_or_none()
    return None if row is None else (row.org_id, row.callback_id)


async def claim_followup(
    connection: AsyncConnection, now: datetime, lease_s: int, *, calls_off: bool = False
) -> tuple | None:
    """(org_id, followup_id) of a due AI follow-up, across organisations."""
    row = (
        await connection.execute(
            text("SELECT org_id, followup_id FROM claim_ai_followup(:now, :lease, :off)"),
            {"now": now, "lease": lease_s, "off": calls_off},
        )
    ).one_or_none()
    return None if row is None else (row.org_id, row.followup_id)


async def queue_followup(
    connection: AsyncConnection,
    org_id: UUID,
    followup_id: UUID,
    now: datetime,
    *,
    calls_off: bool = False,
) -> None:
    """Makes the callback of a due AI follow-up. Whether to dial is decided by start_attempt.

    With calls off nothing will dial it, so it goes to a person instead.
    """
    params = {"org": org_id, "id": followup_id}
    found = (
        await connection.execute(
            text(
                "SELECT f.lead_id, l.customer_id FROM followups f JOIN leads l ON l.id = f.lead_id"
                " WHERE f.org_id = :org AND f.id = :id"
            ),
            params,
        )
    ).one_or_none()
    if found is None:
        return
    params |= {"lead": found.lead_id, "customer": found.customer_id, "now": now}
    opted_out_at = await connection.scalar(
        text(
            "SELECT do_not_contact_at FROM customers WHERE org_id = :org AND id = :customer"
            " FOR UPDATE"
        ),
        params,
    )
    await leads.get_lead(connection, org_id, found.lead_id, for_update=True)
    due = await connection.scalar(
        text(
            "SELECT 1 FROM followups WHERE org_id = :org AND id = :id AND status = 'open'"
            " AND handler = 'ai' AND due_at <= :now FOR UPDATE"
        ),
        params,
    )
    if not due:
        return  # changed since it was claimed
    if opted_out_at is not None:
        await followups.suppress(connection, org_id, followup_id)
        return
    if calls_off:
        await _switch_off(connection, org_id, followup_id, now)
        return
    active = (
        await connection.execute(
            text(
                "SELECT followup_id FROM callbacks WHERE org_id = :org"
                " AND customer_id = :customer AND status IN ('queued', 'dialing', 'in_call')"
            ),
            params,
        )
    ).one_or_none()
    if active:
        if active.followup_id != followup_id:
            await connection.execute(
                text(
                    "UPDATE followups SET ai_claimed_until = :until"
                    " WHERE org_id = :org AND id = :id"
                ),
                {**params, "until": now + FOLLOWUP_WAIT},
            )
        return
    await connection.execute(
        text(
            "INSERT INTO callbacks (org_id, lead_id, customer_id, followup_id, status,"
            " next_attempt_at, created_at, updated_at) VALUES (:org, :lead, :customer, :id,"
            " 'queued', :now, :now, :now)"
        ),
        params,
    )


async def _switch_off(
    connection: AsyncConnection, org_id: UUID, followup_id: UUID, now: datetime
) -> None:
    """A due follow-up while calls are off. A call already under way is left to finish."""
    params = {"org": org_id, "id": followup_id, "now": now}
    under_way = await connection.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM callbacks WHERE org_id = :org AND followup_id = :id"
            " AND status IN ('dialing', 'in_call'))"
        ),
        params,
    )
    if under_way:
        return
    await connection.execute(
        text(
            "UPDATE callbacks SET status = 'blocked', reason = 'mode_off', next_attempt_at = NULL,"
            " claimed_until = NULL, updated_at = :now"
            " WHERE org_id = :org AND followup_id = :id AND status = 'queued'"
        ),
        params,
    )
    await followups.hand_back(connection, org_id, followup_id, _WHY["mode_off"], now)


async def _still_wanted(
    connection: AsyncConnection, org_id: UUID, followup_id: UUID, now: datetime
) -> bool:
    return await connection.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM followups WHERE org_id = :org AND id = :id"
            " AND status = 'open' AND handler = 'ai' AND due_at <= :now)"
        ),
        {"org": org_id, "id": followup_id, "now": now},
    )


async def start_attempt(
    connection: AsyncConnection,
    org_id: UUID,
    callback_id: UUID,
    config: CallbackConfig,
    now: datetime,
) -> Dial | None:
    """The full check again. The caller must commit before dialling what this returns."""
    callback = await _lock(connection, org_id, callback_id)
    if callback.status != "queued" or callback.next_attempt_at > now:
        return None
    if callback.followup_id and not await _still_wanted(
        connection, org_id, callback.followup_id, now
    ):
        # Completing, moving or handing over cancels the callback, so this should not happen.
        await _set(connection, org_id, callback_id, "cancelled", now, reason="follow_up_changed")
        return None
    settings = await callback_settings.read(connection, org_id, lock=True)
    facts, approval_id = await _facts(connection, org_id, callback, settings, config, now)
    decision = decide(facts, now)
    if decision.action == "block":
        await _block(connection, org_id, callback, decision.reason, now)
        return None
    if decision.action == "wait":
        await _set(connection, org_id, callback_id, "queued", now, next_attempt_at=decision.until)
        return None
    token = secrets.token_urlsafe(32)
    attempt_id = await connection.scalar(
        text(
            "INSERT INTO callback_attempts (org_id, callback_id, approval_id, token_hash,"
            " token_expires_at, started_at, next_check_at) VALUES (:org, :callback, :approval,"
            " :hash, :expires, :now, :now) RETURNING id"
        ),
        {
            "org": org_id,
            "callback": callback_id,
            "approval": approval_id,
            "hash": token_hash(token),
            "expires": now + TOKEN_TTL,
            "now": now,
        },
    )
    await _set(connection, org_id, callback_id, "dialing", now)
    return Dial(attempt_id, callback.phone, settings.caller_id, token)


async def _attempt(connection: AsyncConnection, org_id: UUID, attempt_id: UUID, lock: bool):
    suffix = " FOR UPDATE OF a" if lock else ""
    return (
        await connection.execute(
            text(
                "SELECT a.callback_id, a.status, a.provider_call_id, a.token_expires_at,"
                " a.token_used_at, p.kind AS approval_kind FROM callback_attempts a"
                " JOIN callback_approvals p ON p.id = a.approval_id"
                f" WHERE a.org_id = :org AND a.id = :id{suffix}"
            ),
            {"org": org_id, "id": attempt_id},
        )
    ).one_or_none()


async def _lock_attempt(connection: AsyncConnection, org_id: UUID, attempt_id: UUID):
    """(callback, attempt), both locked, or None if there is no such attempt here."""
    found = await _attempt(connection, org_id, attempt_id, lock=False)
    if found is None:
        return None
    callback = await _lock(connection, org_id, found.callback_id)
    return callback, await _attempt(connection, org_id, attempt_id, lock=True)


async def _end_attempt(
    connection: AsyncConnection, org_id: UUID, attempt_id: UUID, status: str, now: datetime
) -> None:
    await connection.execute(
        text(
            "UPDATE callback_attempts SET status = :status, ended_at = :now"
            " WHERE org_id = :org AND id = :id"
        ),
        {"status": status, "now": now, "org": org_id, "id": attempt_id},
    )


async def _retry_or_give_up(
    connection: AsyncConnection, org_id: UUID, callback: Locked, now: datetime
) -> None:
    if callback.status not in ("dialing", "in_call"):
        return  # cancelled or finished meanwhile
    if callback.opted_out:
        await _set(connection, org_id, callback.id, "cancelled", now, reason="do_not_contact")
        return
    made = await connection.scalar(
        text(
            "SELECT count(*) FROM callback_attempts WHERE org_id = :org AND callback_id = :callback"
        ),
        {"org": org_id, "callback": callback.id},
    )
    settings = await callback_settings.read(connection, org_id)
    if made >= settings.max_attempts:
        await _set(connection, org_id, callback.id, "unreached", now, reason="attempts_used")
        await _hand_over(connection, org_id, callback, "attempts_used", now)
        return
    wait = RETRY_AFTER[min(made, len(RETRY_AFTER)) - 1]
    await _set(connection, org_id, callback.id, "queued", now, next_attempt_at=now + wait)


async def record_dial(
    connection: AsyncConnection,
    org_id: UUID,
    attempt_id: UUID,
    outcome: Literal["placed", "refused", "unknown"],
    provider_call_id: str | None,
    now: datetime,
) -> None:
    """A dial that may or may not have worked counts as used."""
    locked = await _lock_attempt(connection, org_id, attempt_id)
    if locked is None:
        return
    callback, attempt = locked
    if outcome == "placed":
        await connection.execute(
            text(
                "UPDATE callback_attempts SET provider_call_id = COALESCE(provider_call_id, :sid)"
                " WHERE org_id = :org AND id = :id"
            ),
            {"sid": provider_call_id, "org": org_id, "id": attempt_id},
        )
    elif attempt.status == "dialing":
        status = "failed" if outcome == "refused" else "unknown"
        await _end_attempt(connection, org_id, attempt_id, status, now)
        await _retry_or_give_up(connection, org_id, callback, now)


async def claim_open_attempt(
    connection: AsyncConnection, now: datetime, interval_s: int
) -> tuple | None:
    """(org_id, attempt_id) of an open attempt due for a look, across organisations."""
    row = (
        await connection.execute(
            text("SELECT org_id, attempt_id FROM claim_callback_attempt(:now, :interval)"),
            {"now": now, "interval": interval_s},
        )
    ).one_or_none()
    return None if row is None else (row.org_id, row.attempt_id)


async def provider_call_to_check(
    connection: AsyncConnection, org_id: UUID, attempt_id: UUID
) -> str | None:
    """The phone company's id, if asking it can still tell us something."""
    attempt = await _attempt(connection, org_id, attempt_id, lock=False)
    return attempt.provider_call_id if attempt and attempt.status == "dialing" else None


async def settle(
    connection: AsyncConnection,
    org_id: UUID,
    attempt_id: UUID,
    provider_status: str | None,
    now: datetime,
    max_call: timedelta,
) -> None:
    """Closes an open attempt if the phone company or the clock says it is over."""
    locked = await _lock_attempt(connection, org_id, attempt_id)
    if locked is None:
        return
    callback, attempt = locked
    status = None
    if attempt.status == "dialing":
        if provider_status in CLOSED_BY_PROVIDER:
            status = provider_status
        elif now >= attempt.token_expires_at:
            # Without the phone company's id we cannot tell whether it was ever dialled.
            status = "no_answer" if attempt.provider_call_id else "unknown"
    elif attempt.status == "answered" and now >= attempt.token_used_at + max_call + ANSWERED_GRACE:
        status = "unknown"  # the call was never saved
    if status:
        await _end_attempt(connection, org_id, attempt_id, status, now)
        await _retry_or_give_up(connection, org_id, callback, now)


async def find_token(connection: AsyncConnection, token: str) -> tuple | None:
    """(org_id, attempt_id), before the organisation is known."""
    row = (
        await connection.execute(
            text("SELECT org_id, attempt_id FROM find_callback_token(:hash)"),
            {"hash": token_hash(token)},
        )
    ).one_or_none()
    return None if row is None else (row.org_id, row.attempt_id)


async def ringing_attempt(connection: AsyncConnection, org_id: UUID, now: datetime) -> UUID | None:
    """For the dev phone: the newest dev attempt still waiting to be answered."""
    return await connection.scalar(
        text(
            "SELECT a.id FROM callback_attempts a"
            " JOIN callbacks b ON b.id = a.callback_id"
            " JOIN callback_approvals p ON p.id = a.approval_id"
            " WHERE a.org_id = :org AND p.kind = 'dev' AND a.status = 'dialing'"
            " AND b.status = 'dialing' AND a.token_used_at IS NULL AND a.token_expires_at > :now"
            " ORDER BY a.started_at DESC, a.id LIMIT 1"
        ),
        {"org": org_id, "now": now},
    )


async def redeem(
    connection: AsyncConnection,
    org_id: UUID,
    attempt_id: UUID,
    now: datetime,
    *,
    dev_only: bool = False,
) -> Locked | None:
    """Uses an attempt once, for the call that has connected. None means refuse the call."""
    locked = await _lock_attempt(connection, org_id, attempt_id)
    if locked is None:
        return None
    callback, attempt = locked
    if (
        attempt.token_used_at is not None
        or attempt.token_expires_at <= now
        # "unknown": the dial reply was lost, yet the phone rang.
        or attempt.status not in ("dialing", "unknown")
        or callback.status not in ("dialing", "queued")
        or callback.opted_out
        or (dev_only and attempt.approval_kind != "dev")
    ):
        return None
    await connection.execute(
        text(
            "UPDATE callback_attempts SET status = 'answered', token_used_at = :now,"
            " ended_at = NULL, next_check_at = :now WHERE org_id = :org AND id = :id"
        ),
        {"now": now, "org": org_id, "id": attempt_id},
    )
    await _set(connection, org_id, callback.id, "in_call", now)
    return callback


async def link_call(
    connection: AsyncConnection,
    org_id: UUID,
    attempt_id: UUID,
    call_id: UUID,
    provider_call_id: str,
) -> None:
    await connection.execute(
        text(
            "UPDATE callback_attempts SET call_id = :call,"
            " provider_call_id = COALESCE(provider_call_id, :sid) WHERE org_id = :org AND id = :id"
        ),
        {"call": call_id, "sid": provider_call_id, "org": org_id, "id": attempt_id},
    )


async def is_outbound_call(
    connection: AsyncConnection, org_id: UUID, provider_call_id: str
) -> bool:
    """Whether we dialled this telephony call ourselves."""
    return await connection.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM callback_attempts"
            " WHERE org_id = :org AND provider_call_id = :sid)"
        ),
        {"org": org_id, "sid": provider_call_id},
    )


async def lock_for_call(
    connection: AsyncConnection, org_id: UUID, call_id: UUID
) -> tuple[UUID, Locked] | None:
    """Before a finished call is written, so that the lock order holds."""
    attempt_id = await connection.scalar(
        text("SELECT id FROM callback_attempts WHERE org_id = :org AND call_id = :call"),
        {"org": org_id, "call": call_id},
    )
    if attempt_id is None:
        return None
    callback, _ = await _lock_attempt(connection, org_id, attempt_id)
    return attempt_id, callback


async def call_finished(
    connection: AsyncConnection,
    org_id: UUID,
    attempt_id: UUID,
    callback: Locked,
    spoke: bool,
    now: datetime,
) -> None:
    await _end_attempt(connection, org_id, attempt_id, "completed", now)
    if callback.status not in ("queued", "dialing", "in_call"):
        return
    if callback.opted_out:
        await _set(connection, org_id, callback.id, "cancelled", now, reason="do_not_contact")
    elif spoke:
        await _set(connection, org_id, callback.id, "done", now)
        if callback.followup_id:
            await followups.spoken(connection, org_id, callback.followup_id)
    else:
        await _retry_or_give_up(connection, org_id, callback, now)


async def _views(
    connection: AsyncConnection, org_id: UUID, *, lead_id=None, callback_id=None
) -> list[Callback]:
    zone = await org_timezone(connection, org_id)
    rows = (
        await connection.execute(
            text(
                "SELECT b.id, b.status, b.reason, e.submitted_at, b.next_attempt_at,"
                " b.followup_id, f.reason AS purpose"
                " FROM callbacks b LEFT JOIN enquiries e ON e.id = b.enquiry_id"
                " LEFT JOIN followups f ON f.id = b.followup_id"
                " WHERE b.org_id = :org"
                " AND (CAST(:lead AS uuid) IS NULL OR b.lead_id = CAST(:lead AS uuid))"
                " AND (CAST(:id AS uuid) IS NULL OR b.id = CAST(:id AS uuid))"
                " ORDER BY b.created_at DESC, b.id DESC LIMIT 100"
            ),
            {"org": org_id, "lead": lead_id, "id": callback_id},
        )
    ).all()
    attempts = (
        await connection.execute(
            text(
                "SELECT callback_id, status, started_at, call_id FROM callback_attempts"
                " WHERE org_id = :org AND callback_id = ANY(:ids) ORDER BY started_at, id"
            ),
            {"org": org_id, "ids": [row.id for row in rows]},
        )
    ).all()
    return [
        Callback(
            row.id,
            row.status,
            row.reason,
            row.submitted_at.astimezone(zone) if row.submitted_at else None,
            row.next_attempt_at.astimezone(zone) if row.next_attempt_at else None,
            [
                Attempt(a.status, a.started_at.astimezone(zone), a.call_id)
                for a in attempts
                if a.callback_id == row.id
            ],
            row.followup_id,
            row.purpose,
        )
        for row in rows
    ]


async def list_for_lead(connection: AsyncConnection, org_id: UUID, lead_id: UUID) -> list[Callback]:
    """Newest first."""
    await leads.get_lead(connection, org_id, lead_id)
    return await _views(connection, org_id, lead_id=lead_id)


async def cancel(
    connection: AsyncConnection, org_id: UUID, actor: Actor, callback_id: UUID, now: datetime
) -> Callback:
    callback = await _lock(connection, org_id, callback_id)
    if callback.status != "queued":
        raise DomainError("not_open", "Only a waiting callback can be cancelled.")
    await _set(connection, org_id, callback_id, "cancelled", now, reason="cancelled_by_team")
    if callback.followup_id:
        await followups.give_to_person(connection, org_id, callback.followup_id)
    await record_activity(
        connection,
        org_id,
        callback.lead_id,
        actor,
        "callback_cancelled",
        "Cancelled the automatic callback.",
        {"callback_id": callback_id},
    )
    await record_audit(connection, org_id, actor, "callback.cancelled", "callback", callback_id)
    (view,) = await _views(connection, org_id, callback_id=callback_id)
    return view
