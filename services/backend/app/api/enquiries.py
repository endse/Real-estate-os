"""The public enquiry form. No login, and the same answer whatever we know about the number."""

import ipaddress
import time
from collections import OrderedDict
from collections.abc import Callable

from fastapi import APIRouter, Request
from pydantic import Field, StrictBool, field_validator
from sqlalchemy import text

from app.api.deps import Db
from app.api.leads import Body, Now
from app.db import Database
from app.domain import callbacks, leads
from app.domain.common import DomainError, NotFound

router = APIRouter(prefix="/api/public")


class Window:
    """At most `limit` hits per key in a sliding window, in this process's memory only."""

    def __init__(
        self,
        limit: int,
        seconds: float,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = 10_000,
    ) -> None:
        self._limit = limit
        self._seconds = seconds
        self._clock = clock
        self._max_keys = max_keys
        self._hits: OrderedDict[str, list[float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._hits)

    def hit(self, key: str) -> None:
        now = self._clock()
        recent = [at for at in self._hits.get(key, []) if now - at < self._seconds]
        if len(recent) >= self._limit:
            raise DomainError("rate_limited", "Too many enquiries. Please try again later.")
        self._hits[key] = [*recent, now]
        self._hits.move_to_end(key)
        while len(self._hits) > self._max_keys:
            self._hits.popitem(last=False)


class EnquiryLimits:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.address = Window(5, 600, clock)
        self.form = Window(60, 3600, clock)


def client_address(request: Request) -> str:
    """X-Forwarded-For counts only from our own proxy on this machine, and only its last entry."""
    direct = request.client.host if request.client else "unknown"
    try:
        address = ipaddress.ip_address(direct)
        if not (getattr(address, "ipv4_mapped", None) or address).is_loopback:
            return direct
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
        return str(ipaddress.ip_address(forwarded))
    except ValueError:
        return direct


class EnquiryBody(Body):
    name: str = Field(min_length=1, max_length=leads.MAX_NAME)
    phone: str = Field(min_length=1, max_length=24)
    message: str | None = Field(None, max_length=1000)
    city: str | None = Field(None, max_length=60)
    bhk: int | None = Field(None, ge=1, le=10)
    budget_max_inr: int | None = Field(None, gt=0, le=leads.MAX_MONEY)
    consent: StrictBool
    page_url: str | None = Field(None, max_length=500)
    website: str | None = Field(None, max_length=500)

    @field_validator("name", "message", "city", "page_url")
    @classmethod
    def _clean(cls, value: str | None) -> str | None:
        return value.replace("\x00", "").strip() or None if value else None

    @field_validator("name")
    @classmethod
    def _named(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("A name is required.")
        return value

    @field_validator("consent")
    @classmethod
    def _agreed(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Consent is needed before we can call.")
        return value


async def _find(db: Database, key: str) -> tuple:
    async with db.anonymous() as connection:
        row = (
            await connection.execute(
                text("SELECT org_id, form_id FROM find_enquiry_form(:key)"),
                {"key": key.replace("\x00", "")},
            )
        ).one_or_none()
    if row is None:
        raise NotFound("Form")
    return row.org_id, row.form_id


@router.get("/enquiry-forms/{key}")
async def read_form(key: str, db: Db) -> dict:
    org_id, form_id = await _find(db, key)
    async with db.tenant(org_id) as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT o.name, f.consent_text FROM enquiry_forms f"
                    " JOIN organizations o ON o.id = f.org_id WHERE f.id = :id"
                ),
                {"id": form_id},
            )
        ).one()
    return {"org_name": row.name, "consent_text": row.consent_text}


@router.post("/enquiries/{key}", status_code=202)
async def submit(
    key: str, body: EnquiryBody, request: Request, db: Db, now: Now
) -> dict[str, bool]:
    limits: EnquiryLimits = request.app.state.enquiry_limits
    limits.address.hit(client_address(request))
    org_id, form_id = await _find(db, key)
    limits.form.hit(key)
    if body.website:
        return {"received": True}  # the hidden trap field: only a bot fills it
    settings = request.app.state.settings
    config = callbacks.CallbackConfig(settings.outbound_mode, settings.test_numbers)
    enquiry = callbacks.Enquiry(**body.model_dump(exclude={"consent", "website"}))
    async with db.tenant(org_id) as connection:
        await callbacks.submit(connection, org_id, form_id, enquiry, config, now)
    return {"received": True}
