"""Admin command line: uv run python -m app.cli <command> --help.

Uses DATABASE_OWNER_URL, because the app's role cannot create organisations. The owner role is
not limited by row-level security, so every query here must say which organisation it means.
"""

import argparse
import asyncio
import getpass
import json
import os
import re
import secrets
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TextIO
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db import Database
from app.domain import auth, demo_company, demo_listings, properties
from app.domain.common import Actor, DomainError, NotFound, record_audit
from app.domain.phones import mask_phone
from app.settings import get_settings
from app.voice.call_store import dialled_line

SYSTEM = Actor("system")
SLUG_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{1,60}")
LINE_PATTERN = re.compile(r"\+[1-9][0-9]{7,14}")

SAMPLE_PROPERTIES = Path(__file__).parent / "tools" / "sample_properties.json"
DEMO_FOLDER = Path(__file__).parent / "demo"
DEMO_NAME = "Demo Realty"
DEMO_SLUG = "demo-realty"
DEMO_AGENT = "Nira"
DEMO_LINE = "+918000000000"
LOGINS_FILE = "reviewer-logins.txt"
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


async def add_demo_properties(db: Database, args: argparse.Namespace, stdin: TextIO) -> str:
    org_id = await _org_id(db, args.org)
    if args.unpublish:
        count = await demo_listings.unpublish_demo_properties(db, org_id, SYSTEM)
        return f"Unpublished {count} demo listings in {args.org}."
    result = await demo_listings.add_demo_properties(
        db, org_id, SYSTEM, DEMO_FOLDER, data_dir=get_settings().data_dir
    )
    message = (
        f"Demo listings in {args.org}: {result.created} created, {result.refreshed} refreshed."
    )
    if result.left_alone:
        refs = ", ".join(result.left_alone)
        message += f"\nLeft alone, because other listings use these references: {refs}"
    return message


def _now() -> datetime:
    return datetime.now(UTC)


def _write_logins(path: Path, content: str) -> None:
    """Replaces the file, readable by its owner only where the system can say so."""
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8") as file:
        file.write(content)


async def prepare_demo(db: Database, args: argparse.Namespace, stdin: TextIO) -> str:
    """A new company for a reviewer (docs/demo-pack.md). Passwords go to a file, never out."""
    if args.line is not None and not LINE_PATTERN.fullmatch(args.line):
        raise DomainError("invalid", "The line must be in E.164 form, such as +918000000000.")
    settings = get_settings()
    address = settings.web_origins.split(",")[0].strip().rstrip("/")
    made = await demo_company.create(
        db, now=_now(), data_dir=settings.data_dir, folder=DEMO_FOLDER, line=args.line
    )
    path = (Path(settings.data_dir) / LOGINS_FILE).resolve()
    content = "\n".join(
        [
            f"{made.name} (demo company with sample data)",
            f"Address: {address}",
            f"Company: {made.slug}",
            "",
            f"Admin:       {made.admin_email}",
            f"Password:    {made.admin_password}",
            "",
            f"Salesperson: {made.sales_email}",
            f"Password:    {made.sales_password}",
            "",
        ]
    )
    try:
        _write_logins(path, content)
    except OSError as error:
        raise DomainError(
            "unavailable",
            f"The company {made.slug} was made, but {path} could not be written"
            f" ({type(error).__name__}), so its passwords are lost. Make yourself a new admin,"
            " which asks for a password, then reset the other logins from that account:\n"
            f"uv run python -m app.cli create-user --org {made.slug} --email NAME@demo.example"
            ' --name "NAME" --role admin',
        ) from None
    lines = [
        f"Created the demo company {made.name} ({made.slug}).",
        f"It has {made.listings} demo listings, {made.leads} sample leads and"
        f" {made.calls} sample calls.",
    ]
    if args.line is None:
        lines.append("No phone line was changed.")
    elif made.moved_from:
        lines.append(f"The line {mask_phone(args.line)} was moved from {made.moved_from} to it.")
    else:
        lines.append(f"The line {mask_phone(args.line)} was added to it.")
    lines += [
        f"The logins for the reviewer are in {path}",
        "Callbacks are off and no approval is recorded. To allow them, a person runs the command"
        " below with the true details, then switches callbacks on in Settings:",
        f"uv run python -m app.cli record-approval --org {made.slug} --caller-id NUMBER"
        ' --reference "REFERENCE" --approved-by "NAME" --valid-until YYYY-MM-DD',
    ]
    return "\n".join(lines)


async def record_approval(db: Database, args: argparse.Namespace, stdin: TextIO) -> str:
    """The only way an approval is made: the app's own role cannot insert one."""
    org_id = await _org_id(db, args.org)
    caller_id = dialled_line(args.caller_id)
    reference, approved_by = args.reference.strip(), args.approved_by.strip()
    if caller_id is None:
        raise DomainError("invalid", "The caller ID must be an Indian number.")
    if not reference or not approved_by:
        raise DomainError("invalid", "The reference and approver must not be empty.")
    try:
        last_day = date.fromisoformat(args.valid_until)
    except ValueError:
        raise DomainError("invalid", "Give the date as YYYY-MM-DD.") from None
    async with db.tenant(org_id) as connection:
        zone = await connection.scalar(
            text("SELECT timezone FROM organizations WHERE id = :org"), {"org": org_id}
        )
        # Valid to the end of that day, where the organisation is.
        until = datetime.combine(last_day + timedelta(days=1), time(), ZoneInfo(zone))
        if until <= datetime.now(UTC):
            raise DomainError("invalid", "That date is in the past.")
        approval_id = await connection.scalar(
            text(
                "INSERT INTO callback_approvals (org_id, caller_id, kind, reference, approved_by,"
                " valid_until) VALUES (:org, :caller, :kind, :reference, :by, :until)"
                " RETURNING id"
            ),
            {
                "org": org_id,
                "caller": caller_id,
                "kind": args.kind,
                "reference": reference,
                "by": approved_by,
                "until": until,
            },
        )
        await connection.execute(
            text(
                "INSERT INTO callback_settings (org_id, caller_id) VALUES (:org, :caller)"
                " ON CONFLICT (org_id) DO UPDATE SET caller_id = excluded.caller_id"
            ),
            {"org": org_id, "caller": caller_id},
        )
        await record_audit(
            connection,
            org_id,
            SYSTEM,
            "callback_approval.recorded",
            "callback_approval",
            approval_id,
            {"kind": args.kind, "reference": reference, "valid_until": args.valid_until},
        )
    return f"Recorded a {args.kind} approval for {args.org}, valid until {args.valid_until}."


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

    prepare = commands.add_parser("prepare-demo", help="create a new demo company for a reviewer")
    prepare.add_argument("--line", help="E.164 number to give it; moved if another company has it")
    prepare.set_defaults(handler=prepare_demo)

    listings = commands.add_parser(
        "add-demo-properties", help="add or refresh the drawn demo listings"
    )
    listings.add_argument("--org", required=True, help="the organisation's slug")
    listings.add_argument("--unpublish", action="store_true", help="hide every demo listing")
    listings.set_defaults(handler=add_demo_properties)

    approval = commands.add_parser("record-approval", help="allow callbacks from a caller ID")
    approval.add_argument("--org", required=True, help="the organisation's slug")
    approval.add_argument("--caller-id", required=True, help="the number calls come from")
    approval.add_argument("--reference", required=True, help="the written approval's reference")
    approval.add_argument("--approved-by", required=True)
    approval.add_argument("--valid-until", required=True, help="last valid day, YYYY-MM-DD")
    approval.add_argument("--kind", choices=["operator", "dev"], default="operator")
    approval.set_defaults(handler=record_approval)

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
