"""Call records and their recordings, read only."""

from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api.deps import Db, SignedIn
from app.api.leads import PageSize, actor, in_org_time
from app.domain import calls
from app.domain.common import NotFound, record_audit

router = APIRouter(prefix="/api/calls")


async def _with_customers(
    connection: AsyncConnection, org_id: UUID, found: list[calls.Call]
) -> list[dict]:
    """The calls as dicts, with the customer's name and number and whether there is a recording."""
    rows = await connection.execute(
        text("SELECT id, name, phone_e164 FROM customers WHERE org_id = :org AND id = ANY(:ids)"),
        {"org": org_id, "ids": [call.customer_id for call in found if call.customer_id]},
    )
    customers = {row.id: row for row in rows}
    recorded = set(
        await connection.scalars(
            text(
                "SELECT id FROM calls WHERE org_id = :org AND id = ANY(:ids)"
                " AND recording_path IS NOT NULL"
            ),
            {"org": org_id, "ids": [call.id for call in found]},
        )
    )
    items = []
    for call in found:
        customer = customers.get(call.customer_id)
        data = await in_org_time(connection, org_id, call)
        # Where the file is stored stays on the server.
        data.pop("recording_path", None)
        items.append(
            {
                **data,
                "has_recording": call.id in recorded,
                "customer_name": customer.name if customer else None,
                "customer_phone": customer.phone_e164 if customer else None,
            }
        )
    return items


@router.get("")
async def list_calls(
    user: SignedIn,
    db: Db,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: PageSize = 50,
) -> dict:
    async with db.tenant(user.org_id) as connection:
        page = await calls.list_calls(connection, user.org_id, limit=limit, cursor=cursor)
        items = await _with_customers(connection, user.org_id, page.items)
    for item in items:
        # Only a single call carries its transcript.
        del item["transcript"]
    return {"items": items, "next_cursor": page.next_cursor}


@router.get("/{call_id}")
async def get_call(call_id: UUID, user: SignedIn, db: Db) -> dict:
    async with db.tenant(user.org_id) as connection:
        call = await calls.get_call(connection, user.org_id, call_id)
        return (await _with_customers(connection, user.org_id, [call]))[0]


def _file_inside(data_dir: str, relative: str) -> Path | None:
    """The file, or None if it is missing or the path leads outside data_dir."""
    base = Path(data_dir).resolve()
    path = (base / relative).resolve()
    return path if path.is_relative_to(base) and path.is_file() else None


@router.get("/{call_id}/recording")
async def get_recording(call_id: UUID, request: Request, user: SignedIn, db: Db) -> FileResponse:
    # The audit row is committed when this block ends, before any of the file is sent.
    async with db.tenant(user.org_id) as connection:
        stored = await connection.scalar(
            text("SELECT recording_path FROM calls WHERE org_id = :org AND id = :id"),
            {"org": user.org_id, "id": call_id},
        )
        path = _file_inside(request.app.state.settings.data_dir, stored) if stored else None
        if path is None:
            raise NotFound("Recording")
        # A player asks for many parts of one file, so an opening is recorded once an hour.
        recent = await connection.scalar(
            text(
                "SELECT 1 FROM audit_logs WHERE org_id = :org AND actor_user_id = :user"
                " AND action = 'recording.opened' AND target_id = :call"
                " AND created_at > now() - interval '1 hour' LIMIT 1"
            ),
            {"org": user.org_id, "user": user.user_id, "call": str(call_id)},
        )
        if recent is None:
            await record_audit(
                connection, user.org_id, actor(user), "recording.opened", "call", call_id
            )
    return FileResponse(
        path, media_type="audio/wav", headers={"Cache-Control": "private, no-store"}
    )
