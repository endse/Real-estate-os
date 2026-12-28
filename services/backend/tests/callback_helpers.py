"""An organisation that may call back, and enquiries from made-up numbers."""

import secrets
from datetime import UTC, datetime, timedelta

from fakes import rows

from app.domain import callbacks
from app.voice.dialler import DialResult

# A Monday, 11:00 in India. Far in the past, so that a worker on this clock claims only rows made
# by these tests: everything else in the shared database is due later.
NOW = datetime(2001, 3, 5, 5, 30, tzinfo=UTC)
CALLER_ID = "+918047111222"
LIVE = callbacks.CallbackConfig("live")


def phone() -> str:
    return "+9198" + "".join(secrets.choice("0123456789") for _ in range(8))


async def clear_leftovers(owner) -> None:
    await rows(
        owner,
        "UPDATE followups SET handler = 'person' WHERE due_at < '2002-01-01' AND handler = 'ai'",
    )
    await rows(
        owner,
        "UPDATE callbacks SET status = 'cancelled' WHERE created_at < '2002-01-01'"
        " AND status IN ('queued', 'dialing', 'in_call')",
    )
    await rows(
        owner,
        "UPDATE callback_attempts SET status = 'failed' WHERE started_at < '2002-01-01'"
        " AND status IN ('dialing', 'answered')",
    )


async def approve(owner, org, kind="operator", caller_id=CALLER_ID, start=-30, end=30):
    ((approval_id,),) = await rows(
        owner,
        "INSERT INTO callback_approvals (org_id, caller_id, kind, reference, approved_by,"
        " valid_from, valid_until) VALUES (:org, :caller, :kind, 'REF-1', 'Operator', :start,"
        " :end) RETURNING id",
        org=org.id,
        caller=caller_id,
        kind=kind,
        start=NOW + timedelta(days=start),
        end=NOW + timedelta(days=end),
    )
    return approval_id


async def enable(owner, org, **columns) -> None:
    values = {"enabled": True, "caller_id": CALLER_ID, **columns}
    names = ", ".join(values)
    updates = ", ".join(f"{name} = excluded.{name}" for name in values)
    await rows(
        owner,
        f"INSERT INTO callback_settings (org_id, {names}) VALUES (:org,"
        f" {', '.join(f':{name}' for name in values)})"
        f" ON CONFLICT (org_id) DO UPDATE SET {updates}",
        org=org.id,
        **values,
    )


async def add_form(owner, org) -> tuple:
    key = secrets.token_urlsafe(16)
    ((form_id,),) = await rows(
        owner,
        "INSERT INTO enquiry_forms (org_id, key, name, consent_text)"
        " VALUES (:org, :key, 'Website', 'Call me about my enquiry.') RETURNING id",
        org=org.id,
        key=key,
    )
    return key, form_id


async def enquire(db, org, form_id, number=None, config=LIVE, now=NOW, **fields) -> str:
    number = number or phone()
    enquiry = callbacks.Enquiry(**{"name": "Meera", "phone": number, **fields})
    async with db.tenant(org.id) as connection:
        await callbacks.submit(connection, org.id, form_id, enquiry, config, now)
    return number


async def stored(owner, org) -> list:
    """The organisation's callbacks, oldest first."""
    return await rows(
        owner,
        "SELECT * FROM callbacks WHERE org_id = :o ORDER BY created_at, id",
        o=org.id,
    )


async def attempts(owner, org) -> list:
    return await rows(
        owner,
        "SELECT * FROM callback_attempts WHERE org_id = :o ORDER BY started_at, id",
        o=org.id,
    )


async def followups(owner, org) -> list:
    return await rows(owner, "SELECT * FROM followups WHERE org_id = :o", o=org.id)


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class FakeDialler:
    def __init__(self, outcome: str = "placed") -> None:
        self.outcome = outcome
        self.placed: list[tuple[str, str, str]] = []
        self.answers: dict[str, str] = {}

    async def place(self, number: str, caller_id: str, token: str) -> DialResult:
        self.placed.append((number, caller_id, token))
        sid = f"sid-{secrets.token_hex(12)}" if self.outcome == "placed" else None
        return DialResult(self.outcome, sid)

    async def status(self, provider_call_id: str) -> str | None:
        return self.answers.get(provider_call_id)
