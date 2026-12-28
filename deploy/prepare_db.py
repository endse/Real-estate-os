"""Makes the database ready before the servers start, as the owner role.

Creates app_user if it is missing, refuses one that row-level security would not limit, runs the
migrations and checks that app_user can log in. It never prints a URL or a password, and of an
error only its type and SQLSTATE, because the text can quote both.
"""

import asyncio
import os
import sys

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

APP_ROLE = "app_user"
# Membership in one of these undoes the tenant limits, whatever app_user's own attributes say.
FORBIDDEN_ROLES = {"neon_superuser", "pg_write_all_data"}
CONNECT_ATTEMPTS = 10
CONNECT_WAIT_S = 3

# app_user and every role it is a member of, directly or not.
MEMBERSHIPS = """
WITH RECURSIVE held(oid) AS (
    SELECT oid FROM pg_roles WHERE rolname = 'app_user'
    UNION
    SELECT m.roleid FROM pg_auth_members m JOIN held ON m.member = held.oid
)
"""


class Refused(Exception):
    """A message of our own, safe to print."""


def parse(name: str) -> URL:
    try:
        url = make_url(os.environ.get(name, "").strip())
    except Exception:
        raise Refused(f"{name} is not a database URL.") from None
    if url.drivername != "postgresql+asyncpg":
        raise Refused(f"{name} must start with postgresql+asyncpg://")
    if {"sslmode", "channel_binding"} & set(url.query):
        raise Refused(f"{name}: write ?ssl=require, without sslmode or channel_binding.")
    if not url.username or not url.database:
        raise Refused(f"{name} needs a user and a database name.")
    return url


async def connect(url: URL):
    """A connection in a transaction. Waits for a database that is still waking up."""
    engine = create_async_engine(url, poolclass=NullPool)
    for attempt in range(1, CONNECT_ATTEMPTS + 1):
        try:
            return engine, await engine.connect()
        except (OSError, TimeoutError):
            if attempt == CONNECT_ATTEMPTS:
                raise
            await asyncio.sleep(CONNECT_WAIT_S)


async def check_role(connection) -> None:
    roles = (
        await connection.execute(
            text(
                MEMBERSHIPS + "SELECT r.rolname, r.rolsuper, r.rolbypassrls"
                " FROM pg_roles r JOIN held USING (oid)"
            )
        )
    ).all()
    problems = []
    for role in roles:
        through = "" if role.rolname == APP_ROLE else f" (through the role {role.rolname})"
        if role.rolsuper:
            problems.append(f"is a superuser{through}")
        if role.rolbypassrls:
            problems.append(f"can bypass row-level security{through}")
        if role.rolname in FORBIDDEN_ROLES:
            problems.append(f"is a member of {role.rolname}")
    owned = await connection.scalar(
        text(
            MEMBERSHIPS + "SELECT count(*) FROM pg_class c"
            " WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND c.relowner IN (SELECT oid FROM held)"
        )
    )
    if owned:
        problems.append("owns tables, or is a member of a role that does")
    if problems:
        raise Refused(
            f"{APP_ROLE} {'; '.join(problems)}. Row-level security would not keep organisations"
            " apart. Drop this role and let this start create it (not the database console)."
        )


async def ensure_role(owner: URL, password: str) -> None:
    engine, connection = await connect(owner)
    try:
        exists = await connection.scalar(
            text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": APP_ROLE}
        )
        if not exists:
            # CREATE ROLE takes no parameters, so the server quotes the password. The attributes
            # are left at their defaults (no superuser, no bypass), which any CREATEROLE may do.
            statement = await connection.scalar(
                text("SELECT format('CREATE ROLE app_user LOGIN PASSWORD %L', CAST(:p AS text))"),
                {"p": password},
            )
            raw = await connection.get_raw_connection()
            await raw.driver_connection.execute(statement)
            print("prepare_db: created the role app_user", flush=True)
        await check_role(connection)
        await connection.commit()
    finally:
        await connection.close()
        await engine.dispose()


async def verify(owner: URL, app: URL) -> None:
    for url, as_app in ((owner, False), (app, True)):
        engine, connection = await connect(url)
        try:
            if not as_app:
                await check_role(connection)
            elif await connection.scalar(text("SELECT current_user")) != APP_ROLE:
                raise Refused("DATABASE_URL does not log in as app_user.")
        finally:
            await connection.close()
            await engine.dispose()


def migrate(owner: URL) -> None:
    os.chdir("/app/backend")
    sys.path.insert(0, os.getcwd())
    config = Config("alembic.ini")
    config.attributes["url"] = owner.render_as_string(hide_password=False)
    command.upgrade(config, "head")


def main() -> int:
    step = "reading the settings"
    try:
        owner = parse("DATABASE_OWNER_URL")
        app = parse("DATABASE_URL")
        if app.username != APP_ROLE:
            raise Refused("DATABASE_URL must log in as app_user.")
        if not app.password:
            raise Refused("DATABASE_URL needs a password.")
        if owner.username == APP_ROLE:
            raise Refused("DATABASE_OWNER_URL must be the owner role, not app_user.")
        if owner.database != app.database:
            raise Refused("The two database URLs name different databases.")
        step = "setting up the role app_user"
        asyncio.run(ensure_role(owner, str(app.password)))
        step = "running the migrations"
        migrate(owner)
        step = "checking the login of app_user (is the password in DATABASE_URL right?)"
        asyncio.run(verify(owner, app))
    except Refused as error:
        print(f"prepare_db: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        cause = getattr(error, "orig", error)
        state = getattr(cause, "sqlstate", None)
        print(
            f"prepare_db: failed while {step}: {type(cause).__name__}"
            f"{f', SQLSTATE {state}' if state else ''}",
            file=sys.stderr,
        )
        return 1
    print("prepare_db: the database is ready", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
