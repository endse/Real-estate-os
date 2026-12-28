"""Lets an admin talk to the agent from the CRM. The gateway takes the call."""

from fastapi import APIRouter, Request
from pydantic import Field

from app.api.deps import Admin, Db
from app.api.leads import Body, Now, in_org_time
from app.domain import browser_calls
from app.domain.common import DomainError

router = APIRouter(prefix="/api/browser-calls")


class NewBrowserCall(Body):
    phone: str | None = Field(None, max_length=40)


@router.post("", status_code=201)
async def create(body: NewBrowserCall, admin: Admin, db: Db, request: Request, now: Now) -> dict:
    url = request.app.state.settings.browser_call_url
    if url is None:
        raise DomainError("unavailable", "Calls from the CRM are not set up on this server.")
    async with db.tenant(admin.org_id) as connection:
        made = await browser_calls.create_token(
            connection, admin.org_id, admin.user_id, body.phone, now
        )
        expires_at = await in_org_time(connection, admin.org_id, made.expires_at)
    return {"url": url, "token": made.token, "expires_at": expires_at}
