"""What routes depend on: the database and who is signed in."""

from typing import Annotated

from fastapi import Depends, Request

from app.db import Database
from app.domain import auth
from app.domain.common import DomainError

SESSION_COOKIE = "session"


def get_db(request: Request) -> Database:
    return request.app.state.database


Db = Annotated[Database, Depends(get_db)]


async def current_user(request: Request, db: Db) -> auth.CurrentUser:
    token = request.cookies.get(SESSION_COOKIE)
    user = await auth.resolve_session(db, token) if token else None
    if user is None:
        raise DomainError("bad_credentials", "Please sign in.")
    return user


SignedIn = Annotated[auth.CurrentUser, Depends(current_user)]


def require_admin(user: SignedIn) -> auth.CurrentUser:
    if user.role != "admin":
        raise DomainError("forbidden", "Only an admin can do that.")
    return user


Admin = Annotated[auth.CurrentUser, Depends(require_admin)]
