"""Admin command line: uv run python -m app.cli <command> --help.

Uses DATABASE_OWNER_URL, because the app's role cannot create organisations. The owner role is
not limited by row-level security, so every query here must say which organisation it means.
"""

import argparse
import asyncio
import getpass
import json
import re
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db import Database
from app.domain import auth, properties
from app.domain.common import Actor, DomainError, NotFound, record_audit
from app.settings import get_settings

SYSTEM = Actor("system")
SLUG_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{1,60}")
LINE_PATTERN = re.compile(r"\+[1-9][0-9]{7,14}")

SAMPLE_PROPERTIES = Path(__file__).parent / "tools" / "sample_properties.json"
DEMO_NAME = "Demo Realty"
DEMO_SLUG = "demo-realty"
DEMO_AGENT = "Nira"
DEMO_LINE = "+918000000000"
# (email, full name, role, takes visits)
DEMO_USERS = (
    ("demo-admin@demo.example", "Demo Admin", "admin", False),
    ("demo-sales@demo.example", "Demo Salesperson", "sales", True),
)


async def create_org(db: Database, args: argparse.Namespace, stdin: TextIO) -> str:
    name, agent_name = args.name.strip(), args.agent_name.strip()
    lines = list(dict.fromkeys(args.line))
    if not name or not agent_name:
        raise DomainError("invalid", "The names must not be empty.")
    if not SLUG_PATTERN.fullmatch(args.slug):
        raise DomainError("invalid", "The slug needs 2 to 61 of a-z, 0-9 and -, not starting -.")
    if not all(LINE_PATTERN.fullmatch(line) for line in lines):
        raise DomainError("invalid", "Each line must be in E.164 form, such as +918000000000.")
    async with db.anonymous() as connection:
        org_id = await _insert_org(connection, name, args.slug, agent_name, lines)
        if org_id is None:
            raise DomainError("conflict", f"An organisation with slug {args.slug} already exists.")
    return f"Created organisation {args.slug}."


async def _insert_org(
    connection: AsyncConnection, name: str, slug: str, agent_name: str, lines: list[str]
) -> UUID | None:
    """The organisation with its lines and visit hours, or None if the slug is taken."""
    org_id = await connection.scalar(
        text(
            "INSERT INTO organizations (name, slug, agent_name) VALUES (:name, :slug, :agent)"
            " ON CONFLICT (slug) DO NOTHING RETURNING id"
        ),
        {"name": name, "slug": slug, "agent": agent_name},
    )
    if org_id is None:
        return None
    for line in lines:
        added = await connection.scalar(
            text(
                "INSERT INTO phone_lines (e164, org_id) VALUES (:line, :org)"
                " ON CONFLICT (e164) DO NOTHING RETURNING e164"
            ),
            {"line": line, "org": org_id},
        )
        if added is None:
            raise DomainError("conflict", f"The line ending {line[-4:]} is already in use.")
    await connection.execute(
        text(
            "INSERT INTO visit_hours (org_id, weekday, opens, closes)"
            " SELECT :org, day, '10:00', '18:00' FROM generate_series(0, 6) day"
        ),
        {"org": org_id},
    )
    await record_audit(connection, org_id, SYSTEM, "org.created", "organization", org_id)
    return org_id


def _read_password(args: argparse.Namespace, stdin: TextIO) -> str:
    if args.password_stdin:
        # Windows shells may put a byte order mark before piped text.
        return stdin.readline().removeprefix("\ufeff").rstrip("\r\n")
    password = getpass.getpass("Password: ")
    if getpass.getpass("Password again: ") != password:
        raise DomainError("invalid", "The passwords do not match.")
    return password


async def _org_id(db: Database, slug: str) -> UUID:
    async with db.anonymous() as connection:
        org_id = await connection.scalar(
            text("SELECT id FROM organizations WHERE slug = :slug"), {"slug": slug}
        )
    if org_id is None:
        raise NotFound(f"Organisation {slug}")
    return org_id


async def create_user(db: Database, args: argparse.Namespace, stdin: TextIO) -> str:
    org_id = await _org_id(db, args.org)
    password = _read_password(args, stdin)
    async with db.tenant(org_id) as connection:
        user = await auth.create_user(
            connection,
            org_id,
            SYSTEM,
            email=args.email,
            full_name=args.name,
            password=password,
            role=args.role,
            takes_visits=not args.no_visits,
        )
    return f"Created {user.role} user in {args.org}."


def _read_csv(path: str) -> bytes:
    try:
        with open(path, "rb") as file:
            # One byte over the limit is enough for the parser to refuse it.
            return file.read(properties.MAX_BYTES + 1)
    except OSError:
        raise DomainError("invalid", "Could not read that file.") from None


async def import_properties(db: Database, args: argparse.Namespace, stdin: TextIO) -> str:
    org_id = await _org_id(db, args.org)
    data = _read_csv(args.file)
    async with db.tenant(org_id) as connection:
        zone = await connection.scalar(
            text("SELECT timezone FROM organizations WHERE id = :org"), {"org": org_id}
        )
        parsed = properties.parse_csv(data, today=datetime.now(ZoneInfo(zone)).date())
        if parsed.errors:
            problems = "\n".join(
                f"Row {error.row}, {error.field}: {error.message}" for error in parsed.errors
            )
            raise DomainError("invalid_csv", f"Nothing was imported.\n{problems}")
        if args.dry_run:
            return f"{len(parsed.rows)} rows are valid. Dry run: nothing was imported."
        result = await properties.import_properties(
            connection, org_id, SYSTEM, parsed, args.publish
        )
    return f"Imported into {args.org}: {result.created} created, {result.updated} updated."


async def seed_demo(db: Database, args: argparse.Namespace, stdin: TextIO) -> str:
    """Everything in one transaction, so a failed run leaves nothing half made."""
    listings = json.loads(SAMPLE_PROPERTIES.read_text(encoding="utf-8"))
    rows = [
        properties.PropertyRow(
            external_ref=item["property_id"],
            name=item["name"],
            city=item["city"],
            locality=item["locality"],
            property_type=item["property_type"],
            price_inr=item["price_inr"],
            bhk=item["bhk"],
            carpet_area_sqft=item["carpet_area_sqft"],
            possession=item["possession"],
            amenities=tuple(item["amenities"]),
            purposes=tuple(item["purposes"]),
            available=item["available"],
        )
        for item in listings
    ]
    verified = [item["property_id"] for item in listings if item["price_verified"]]
    created = []
    async with db.anonymous() as connection:
        org_id = await _insert_org(connection, DEMO_NAME, DEMO_SLUG, DEMO_AGENT, [DEMO_LINE])
        if org_id is None:
            return f"Organisation {DEMO_SLUG} already exists. Nothing was changed."
        await properties.import_properties(connection, org_id, SYSTEM, rows, publish=True)
        ids = await connection.scalars(
            text(
                "SELECT id FROM properties WHERE org_id = :org AND external_ref = ANY(:refs)"
                " ORDER BY external_ref"
            ),
            {"org": org_id, "refs": verified},
        )
        now = datetime.now(UTC)
        for property_id in ids.all():
            await properties.verify_price(connection, org_id, SYSTEM, property_id, now=now)
        for email, full_name, role, takes_visits in DEMO_USERS:
            password = secrets.token_urlsafe(18)
            await auth.create_user(
                connection,
                org_id,
                SYSTEM,
                email=email,
                full_name=full_name,
                password=password,
                role=role,
                takes_visits=takes_visits,
            )
            created.append(f"  {role}: {email}  password: {password}")
    return "\n".join(
        [
            f"Created organisation {DEMO_SLUG} with {len(rows)} listings.",
            "These passwords are shown only now:",
            *created,
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)

    org = commands.add_parser("create-org", help="add an organisation and its phone lines")
    org.add_argument("--name", required=True)
    org.add_argument("--slug", required=True)
    org.add_argument("--agent-name", default="Nira")
    org.add_argument("--line", required=True, action="append", help="E.164 number; repeatable")
    org.set_defaults(handler=create_org)

    user = commands.add_parser("create-user", help="add a user to an organisation")
    user.add_argument("--org", required=True, help="the organisation's slug")
    user.add_argument("--email", required=True)
    user.add_argument("--name", required=True)
    user.add_argument("--role", required=True, choices=["admin", "sales"])
    user.add_argument("--no-visits", action="store_true", help="never assigned site visits")
    user.add_argument("--password-stdin", action="store_true", help="read the password from stdin")
    user.set_defaults(handler=create_user)

    imports = commands.add_parser("import-properties", help="add or update listings from a CSV")
    imports.add_argument("--org", required=True, help="the organisation's slug")
    imports.add_argument("--file", required=True, help="path to a UTF-8 CSV file")
    imports.add_argument("--publish", action="store_true", help="show the listings to callers")
    imports.add_argument("--dry-run", action="store_true", help="check the file only")
    imports.set_defaults(handler=import_properties)

    demo = commands.add_parser("seed-demo", help="create the Demo Realty organisation")
    demo.set_defaults(handler=seed_demo)

    # Add further subcommands here, each with set_defaults(handler=...).
    return parser


async def run(
    argv: list[str] | None = None, *, owner_url: str | None = None, stdin: TextIO | None = None
) -> int:
    """Runs one command and returns the exit status."""
    args = build_parser().parse_args(argv)
    if owner_url is None:
        secret = get_settings().database_owner_url
        owner_url = secret.get_secret_value() if secret else ""
    if not owner_url:
        print("Error: DATABASE_OWNER_URL is not set.", file=sys.stderr)
        return 1
    try:
        db = Database(owner_url)
        try:
            print(await args.handler(db, args, stdin or sys.stdin))
        finally:
            await db.dispose()
    except DomainError as error:
        print(f"Error: {error.message}", file=sys.stderr)
        return 1
    except IntegrityError:
        print("Error: that conflicts with something already stored.", file=sys.stderr)
        return 1
    except (OSError, SQLAlchemyError) as error:
        # Only the type: the text can contain the database address and stored values.
        print(f"Error: database problem ({type(error).__name__}).", file=sys.stderr)
        return 1
    return 0


def main() -> None:
    try:
        sys.exit(asyncio.run(run()))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
