"""Passwords, login sessions and user management."""

import asyncio
import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db import Database
from app.domain.common import Actor, DomainError, NotFound, record_audit

Role = Literal["admin", "sales"]

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 1024
EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

_hasher = PasswordHasher()  # argon2id
# Verified when there is no real hash, so an unknown email costs the same as a wrong password.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(32))


@dataclass(frozen=True)
class CurrentUser:
    user_id: UUID
    org_id: UUID
    role: Role


@dataclass(frozen=True)
class User:
    """What may be shown about a user. There is deliberately no password hash here."""

    id: UUID
    email: str
    full_name: str
    role: Role
    takes_visits: bool
    active: bool
    created_at: datetime


_USER_COLUMNS = "id, email, full_name, role, takes_visits, active, created_at"


def normalise_email(email: str) -> str:
    return email.strip().lower()


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def _verify(stored: str, password: str) -> bool:
    try:
        return _hasher.verify(stored, password)
    except VerificationError:
        return False
    except InvalidHashError:
        _verify(_DUMMY_HASH, password)
        return False


def check_password(password: str) -> None:
    """The rules for every new password."""
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise DomainError(
            "invalid",
            f"Password must be {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters.",
        )


async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_hasher.hash, password)


def _bad_credentials() -> DomainError:
    return DomainError("bad_credentials", "Wrong email or password.")


async def login(db: Database, email: str, password: str, hours: int) -> tuple[str, CurrentUser]:
    """Returns a new session token, which is stored only as a hash, and whose it is."""
    async with db.anonymous() as connection:
        found = (
            await connection.execute(
                text("SELECT user_id, org_id, password_hash FROM auth_user_by_email(:email)"),
                {"email": normalise_email(email)},
            )
        ).one_or_none()

    stored = found.password_hash if found else _DUMMY_HASH
    matches = await asyncio.to_thread(_verify, stored, password)
    if found is None:
        raise _bad_credentials()
    actor = Actor("user", user_id=found.user_id)
    if not matches:
        async with db.tenant(found.org_id) as connection:
            await record_audit(
                connection, found.org_id, actor, "login_failed", "user", found.user_id
            )
        raise _bad_credentials()

    new_hash = await hash_password(password) if _hasher.check_needs_rehash(stored) else None
    token = secrets.token_urlsafe(32)
    async with db.tenant(found.org_id) as connection:
        # The lock makes a concurrent deactivation either wait for this session and revoke it,
        # or finish first so that no session is made.
        now_stored = (
            await connection.execute(
                text("SELECT role, password_hash FROM users WHERE id = :user AND active FOR SHARE"),
                {"user": found.user_id},
            )
        ).one_or_none()
        if now_stored is None:
            raise _bad_credentials()
        role = now_stored.role
        # The password may have been changed while it was being checked. That ends old sessions,
        # so none may be made with the old password. Another login may also just have rehashed it.
        if now_stored.password_hash != stored:
            if not await asyncio.to_thread(_verify, now_stored.password_hash, password):
                raise _bad_credentials()
            new_hash = None
        if new_hash is not None:
            await connection.execute(
                text("UPDATE users SET password_hash = :new WHERE id = :user"),
                {"new": new_hash, "user": found.user_id},
            )
        await connection.execute(
            text(
                "INSERT INTO sessions (token_hash, org_id, user_id, expires_at)"
                " VALUES (:hash, :org, :user, now() + make_interval(hours => :hours))"
            ),
            {
                "hash": _token_hash(token),
                "org": found.org_id,
                "user": found.user_id,
                "hours": hours,
            },
        )
        await record_audit(connection, found.org_id, actor, "login", "user", found.user_id)
    return token, CurrentUser(found.user_id, found.org_id, role)


async def resolve_session(db: Database, token: str) -> CurrentUser | None:
    """None if the token is unknown, expired or revoked, or its user is inactive."""
    async with db.anonymous() as connection:
        row = (
            await connection.execute(
                text("SELECT user_id, org_id, role FROM auth_session(:hash)"),
                {"hash": _token_hash(token)},
            )
        ).one_or_none()
    return None if row is None else CurrentUser(row.user_id, row.org_id, row.role)


async def logout(db: Database, token: str) -> None:
    user = await resolve_session(db, token)
    if user is None:
        return
    async with db.tenant(user.org_id) as connection:
        await connection.execute(
            text(
                "UPDATE sessions SET revoked_at = now()"
                " WHERE token_hash = :hash AND revoked_at IS NULL"
            ),
            {"hash": _token_hash(token)},
        )
        await record_audit(
            connection,
            user.org_id,
            Actor("user", user_id=user.user_id),
            "logout",
            "user",
            user.user_id,
        )


async def _require_admin_actor(connection: AsyncConnection, org_id: UUID, actor: Actor) -> None:
    """The command line acts as the system. A logged-in user must be an active admin here."""
    if actor.type == "system":
        return
    if actor.type == "user":
        found = await connection.scalar(
            text(
                "SELECT 1 FROM users WHERE org_id = :org AND id = :user"
                " AND role = 'admin' AND active"
            ),
            {"org": org_id, "user": actor.user_id},
        )
        if found:
            return
    raise DomainError("forbidden", "Only an admin can manage users.")


async def create_user(
    connection: AsyncConnection,
    org_id: UUID,
    actor: Actor,
    *,
    email: str,
    full_name: str,
    password: str,
    role: str,
    takes_visits: bool = True,
) -> User:
    await _require_admin_actor(connection, org_id, actor)
    email = normalise_email(email)
    full_name = full_name.strip()
    if not EMAIL_PATTERN.fullmatch(email):
        raise DomainError("invalid", "Enter a valid email address.")
    if not full_name:
        raise DomainError("invalid", "Enter the user's name.")
    if role not in ("admin", "sales"):
        raise DomainError("invalid", "Role must be admin or sales.")
    check_password(password)
    row = (
        await connection.execute(
            text(
                "INSERT INTO users (org_id, email, full_name, role, password_hash, takes_visits)"
                " VALUES (:org, :email, :name, :role, :hash, :visits)"
                f" ON CONFLICT (email) DO NOTHING RETURNING {_USER_COLUMNS}"
            ),
            {
                "org": org_id,
                "email": email,
                "name": full_name,
                "role": role,
                "hash": await hash_password(password),
                "visits": takes_visits,
            },
        )
    ).one_or_none()
    if row is None:
        raise DomainError("conflict", "A user with this email already exists.")
    user = User(**row._mapping)
    await record_audit(
        connection, org_id, actor, "user.created", "user", user.id, {"role": user.role}
    )
    return user


async def list_users(connection: AsyncConnection, org_id: UUID) -> list[User]:
    rows = await connection.execute(
        text(f"SELECT {_USER_COLUMNS} FROM users WHERE org_id = :org ORDER BY created_at, email"),
        {"org": org_id},
    )
    return [User(**row._mapping) for row in rows]


async def set_user_active(
    connection: AsyncConnection, org_id: UUID, actor: Actor, user_id: UUID, active: bool
) -> User:
    # One change at a time per organisation, so two admins cannot deactivate each other at once.
    await connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"users:{org_id}"},
    )
    await _require_admin_actor(connection, org_id, actor)
    if not active and user_id == actor.user_id:
        raise DomainError("forbidden", "You cannot deactivate yourself.")
    row = (
        await connection.execute(
            text(
                "UPDATE users SET active = :active WHERE org_id = :org AND id = :user"
                f" RETURNING {_USER_COLUMNS}"
            ),
            {"active": active, "org": org_id, "user": user_id},
        )
    ).one_or_none()
    if row is None:
        raise NotFound("User")
    if not active:
        await connection.execute(
            text(
                "UPDATE sessions SET revoked_at = now()"
                " WHERE org_id = :org AND user_id = :user AND revoked_at IS NULL"
            ),
            {"org": org_id, "user": user_id},
        )
    action = "user.activated" if active else "user.deactivated"
    await record_audit(connection, org_id, actor, action, "user", user_id)
    return User(**row._mapping)


async def reset_password(
    connection: AsyncConnection, org_id: UUID, actor: Actor, user_id: UUID, password: str
) -> None:
    """An admin sets someone else's password, which signs that person out everywhere."""
    await _require_admin_actor(connection, org_id, actor)
    if user_id == actor.user_id:
        raise DomainError("invalid", "Change your own password from your account.")
    check_password(password)
    result = await connection.execute(
        text("UPDATE users SET password_hash = :hash WHERE org_id = :org AND id = :user"),
        {"hash": await hash_password(password), "org": org_id, "user": user_id},
    )
    if result.rowcount == 0:
        raise NotFound("User")
    await connection.execute(
        text(
            "UPDATE sessions SET revoked_at = now()"
            " WHERE org_id = :org AND user_id = :user AND revoked_at IS NULL"
        ),
        {"org": org_id, "user": user_id},
    )
    await record_audit(connection, org_id, actor, "user.password_reset", "user", user_id)


def _wrong_password() -> DomainError:
    return DomainError("wrong_password", "The current password is wrong.")


async def change_password(
    db: Database, user: CurrentUser, token: str, current: str, new: str
) -> None:
    """Keeps the session `token` and ends the user's others.

    Takes the database rather than a connection: none is held while the hashes are worked out,
    and a failed attempt is recorded although the change is refused.
    """
    check_password(new)
    who = Actor("user", user_id=user.user_id)
    mine = {"org": user.org_id, "user": user.user_id}
    async with db.tenant(user.org_id) as connection:
        stored = await connection.scalar(
            text("SELECT password_hash FROM users WHERE org_id = :org AND id = :user"), mine
        )
    if stored is None or not await asyncio.to_thread(_verify, stored, current):
        async with db.tenant(user.org_id) as connection:
            await record_audit(
                connection, user.org_id, who, "password_change_failed", "user", user.user_id
            )
        raise _wrong_password()
    new_hash = await hash_password(new)
    async with db.tenant(user.org_id) as connection:
        # Not if it was changed or reset while we were working.
        result = await connection.execute(
            text(
                "UPDATE users SET password_hash = :new"
                " WHERE org_id = :org AND id = :user AND active AND password_hash = :old"
            ),
            {**mine, "new": new_hash, "old": stored},
        )
        if result.rowcount == 0:
            raise _wrong_password()
        await connection.execute(
            text(
                "UPDATE sessions SET revoked_at = now() WHERE org_id = :org AND user_id = :user"
                " AND token_hash <> :keep AND revoked_at IS NULL"
            ),
            {**mine, "keep": _token_hash(token)},
        )
        await record_audit(
            connection, user.org_id, who, "user.password_changed", "user", user.user_id
        )
