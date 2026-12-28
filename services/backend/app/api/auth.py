"""Login, logout and user management routes."""

import time
from collections import OrderedDict
from collections.abc import Callable
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import text

from app.api.deps import SESSION_COOKIE, Admin, Db, SignedIn
from app.db import Database
from app.domain import auth, callback_settings
from app.domain.common import Actor, DomainError

router = APIRouter(prefix="/api")


class LoginThrottle:
    """Limits failed logins per email and per client IP within a sliding window.

    The counts live in this process's memory: each worker process has its own, and a restart
    forgets them. More than one process needs a shared store instead.
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        max_per_email: int = 5,
        max_per_ip: int = 20,
        window_seconds: float = 900,
        max_keys: int = 10_000,
        message: str = "Too many failed logins. Try again later.",
    ) -> None:
        self._message = message
        self._clock = clock
        self._limits = {"email": max_per_email, "ip": max_per_ip}
        self._window = window_seconds
        self._max_keys = max_keys
        # Least recently used first, so that is what is dropped when full.
        self._attempts: OrderedDict[tuple[str, str], list[float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._attempts)

    def _recent(self, key: tuple[str, str], now: float) -> list[float]:
        return [at for at in self._attempts.get(key, []) if now - at < self._window]

    def start(self, email: str, ip: str) -> float:
        """Counts an attempt before the slow password check, so parallel guesses cannot all pass.

        Raises when either limit is reached. Call succeeded() with the result if the login works.
        """
        now = self._clock()
        keys = (("email", email), ("ip", ip))
        recent = [self._recent(key, now) for key in keys]
        for key, attempts in zip(keys, recent, strict=True):
            if len(attempts) >= self._limits[key[0]]:
                raise DomainError("rate_limited", self._message)
        for key, attempts in zip(keys, recent, strict=True):
            self._attempts[key] = [*attempts, now]
            self._attempts.move_to_end(key)
        while len(self._attempts) > self._max_keys:
            self._attempts.popitem(last=False)
        return now

    def succeeded(self, email: str, ip: str, started: float) -> None:
        """Takes back the attempt: only failures count."""
        for key in (("email", email), ("ip", ip)):
            attempts = self._attempts.get(key)
            if attempts and started in attempts:
                attempts.remove(started)
                if not attempts:
                    del self._attempts[key]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginBody(_Body):
    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=auth.MAX_PASSWORD_LENGTH)


class NewUserBody(_Body):
    email: str = Field(max_length=254)
    full_name: str = Field(max_length=200)
    password: str = Field(max_length=auth.MAX_PASSWORD_LENGTH)
    role: auth.Role
    takes_visits: StrictBool = True


class UserPatch(_Body):
    active: StrictBool


class PasswordReset(_Body):
    password: str = Field(max_length=auth.MAX_PASSWORD_LENGTH)


class PasswordChange(_Body):
    current_password: str = Field(min_length=1, max_length=auth.MAX_PASSWORD_LENGTH)
    new_password: str = Field(max_length=auth.MAX_PASSWORD_LENGTH)


async def _me(db: Database, user: auth.CurrentUser, mode: str) -> dict:
    async with db.tenant(user.org_id) as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT u.email, u.full_name, o.name, o.timezone, o.is_demo FROM users u"
                    " JOIN organizations o ON o.id = u.org_id WHERE u.id = :user"
                ),
                {"user": user.user_id},
            )
        ).one()
        ai_calls = await callback_settings.ai_calls_on(connection, user.org_id, mode)
    return {
        "ai_calls": ai_calls,
        "demo": row.is_demo,
        "user": {"id": user.user_id, "email": row.email, "full_name": row.full_name},
        "role": user.role,
        "org_name": row.name,
        "timezone": row.timezone,
    }


@router.post("/auth/login")
async def login(body: LoginBody, request: Request, response: Response, db: Db) -> dict:
    settings = request.app.state.settings
    throttle: LoginThrottle = request.app.state.login_throttle
    email = auth.normalise_email(body.email)
    # The socket's address. X-Forwarded-For is not read, because a caller can put anything in it.
    ip = request.client.host if request.client else "unknown"
    started = throttle.start(email, ip)
    token, user = await auth.login(db, email, body.password, settings.session_hours)
    throttle.succeeded(email, ip, started)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_hours * 3600,
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    return await _me(db, user, settings.outbound_mode)


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, response: Response, db: Db) -> None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        await auth.logout(db, token)
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        secure=request.app.state.settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


@router.get("/auth/me")
async def me(request: Request, user: SignedIn, db: Db) -> dict:
    return await _me(db, user, request.app.state.settings.outbound_mode)


@router.post("/auth/password", status_code=204)
async def change_password(body: PasswordChange, request: Request, user: SignedIn, db: Db) -> None:
    # Checked first, so that a new password that will be refused costs no attempt.
    auth.check_password(body.new_password)
    throttle: LoginThrottle = request.app.state.password_throttle
    ip = request.client.host if request.client else "unknown"
    started = throttle.start(str(user.user_id), ip)
    await auth.change_password(
        db,
        user,
        request.cookies[SESSION_COOKIE],
        body.current_password,
        body.new_password,
    )
    throttle.succeeded(str(user.user_id), ip, started)


@router.get("/users")
async def list_users(admin: Admin, db: Db) -> list[auth.User]:
    async with db.tenant(admin.org_id) as connection:
        return await auth.list_users(connection, admin.org_id)


@router.post("/users", status_code=201)
async def create_user(body: NewUserBody, admin: Admin, db: Db) -> auth.User:
    async with db.tenant(admin.org_id) as connection:
        return await auth.create_user(
            connection,
            admin.org_id,
            Actor("user", user_id=admin.user_id),
            **body.model_dump(),
        )


@router.patch("/users/{user_id}")
async def update_user(user_id: UUID, body: UserPatch, admin: Admin, db: Db) -> auth.User:
    async with db.tenant(admin.org_id) as connection:
        return await auth.set_user_active(
            connection,
            admin.org_id,
            Actor("user", user_id=admin.user_id),
            user_id,
            body.active,
        )


@router.post("/users/{user_id}/password", status_code=204)
async def reset_password(user_id: UUID, body: PasswordReset, admin: Admin, db: Db) -> None:
    async with db.tenant(admin.org_id) as connection:
        await auth.reset_password(
            connection,
            admin.org_id,
            Actor("user", user_id=admin.user_id),
            user_id,
            body.password,
        )
