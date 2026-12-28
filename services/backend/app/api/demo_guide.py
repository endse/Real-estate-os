"""Where the web's demo guide points, in a demo company."""

from fastapi import APIRouter

from app.api.deps import Db, SignedIn
from app.domain import demo_company

router = APIRouter(prefix="/api/demo-guide")


@router.get("")
async def get_demo_guide(user: SignedIn, db: Db) -> dict:
    async with db.tenant(user.org_id) as connection:
        return await demo_company.guide(connection, user.org_id)
