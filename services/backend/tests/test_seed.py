"""The seed-demo and import-properties commands.

The test database is kept between runs, so each test seeds under its own slug, line and emails.
"""

import io
import json
import re
import secrets

import pytest
from sqlalchemy import text

from app import cli
from app.domain import auth
from tests.conftest import OWNER_URL

HEADER = "external_ref,name,city,locality,property_type,price\n"


async def run(args: list[str]) -> int:
    return await cli.run(args, owner_url=OWNER_URL, stdin=io.StringIO())


def test_demo_identity():
    assert (cli.DEMO_NAME, cli.DEMO_SLUG, cli.DEMO_AGENT, cli.DEMO_LINE) == (
        "Demo Realty",
        "demo-realty",
        "Nira",
        "+918000000000",
    )
    assert [(email, role, visits) for email, _, role, visits in cli.DEMO_USERS] == [
        ("demo-admin@demo.example", "admin", False),
        ("demo-sales@demo.example", "sales", True),
    ]


@pytest.fixture
def demo(monkeypatch) -> str:
    tag = secrets.token_hex(6)
    monkeypatch.setattr(cli, "DEMO_SLUG", f"demo-{tag}")
    monkeypatch.setattr(
        cli, "DEMO_LINE", "+9182" + "".join(secrets.choice("0123456789") for _ in range(8))
    )
    monkeypatch.setattr(
        cli,
        "DEMO_USERS",
        (
            (f"admin-{tag}@demo.example", "Demo Admin", "admin", False),
            (f"sales-{tag}@demo.example", "Demo Salesperson", "sales", True),
        ),
    )
    return f"demo-{tag}"


async def snapshot(owner, slug: str) -> list:
    """Everything seed-demo writes, to show whether anything changed."""
    queries = [
        "SELECT o::text FROM organizations o WHERE id = :org",
        "SELECT t::text FROM phone_lines t WHERE org_id = :org",
        "SELECT t::text FROM visit_hours t WHERE org_id = :org ORDER BY weekday",
        "SELECT t::text FROM users t WHERE org_id = :org ORDER BY email",
        "SELECT t::text FROM properties t WHERE org_id = :org ORDER BY external_ref",
        "SELECT t::text FROM audit_logs t WHERE org_id = :org ORDER BY id",
    ]
    async with owner.connect() as connection:
        org = await connection.scalar(
            text("SELECT id FROM organizations WHERE slug = :s"), {"s": slug}
        )
        return [(await connection.scalars(text(q), {"org": org})).all() for q in queries]


async def test_seed_demo_twice(db, owner, demo, capsys):
    assert await run(["seed-demo"]) == 0
    printed = capsys.readouterr().out
    passwords = dict(re.findall(r"(\S+@demo\.example)  password: (\S+)", printed))
    assert len(passwords) == 2 and len(set(passwords.values())) == 2
    for email, _, role, _ in cli.DEMO_USERS:
        _, user = await auth.login(db, email, passwords[email], 1)
        assert user.role == role

    before = await snapshot(owner, demo)
    assert await run(["seed-demo"]) == 0
    again = capsys.readouterr().out
    assert "Nothing was changed" in again and "password" not in again
    assert await snapshot(owner, demo) == before

    listings = json.loads(cli.SAMPLE_PROPERTIES.read_text(encoding="utf-8"))
    async with owner.connect() as connection:
        org = (
            await connection.execute(
                text("SELECT id, name, agent_name FROM organizations WHERE slug = :s"), {"s": demo}
            )
        ).one()
        assert (org.name, org.agent_name) == ("Demo Realty", "Nira")
        line = text("SELECT org_for_line(:line)")
        assert await connection.scalar(line, {"line": cli.DEMO_LINE}) == org.id
        rows = await connection.execute(
            text(
                "SELECT external_ref, published, available, price_inr,"
                " price_verified_at > now() - interval '5 minutes' AS fresh"
                " FROM properties WHERE org_id = :org ORDER BY external_ref"
            ),
            {"org": org.id},
        )
        stored = [tuple(row) for row in rows]
        visitors = await connection.scalars(
            text("SELECT role FROM users WHERE org_id = :org AND takes_visits"), {"org": org.id}
        )
        assert visitors.all() == ["sales"]
    assert stored == sorted(
        (
            item["property_id"],
            True,
            item["available"],
            item["price_inr"],
            True if item["price_verified"] else None,
        )
        for item in listings
    )


async def test_seed_demo_leaves_nothing_behind_when_the_line_is_taken(owner, demo, capsys):
    assert await run(["create-org", "--name", "X", "--slug", f"x-{demo}", "--line",
                      cli.DEMO_LINE]) == 0  # fmt: skip
    assert await run(["seed-demo"]) == 1
    assert "already in use" in capsys.readouterr().err
    async with owner.connect() as connection:
        count = text("SELECT count(*) FROM organizations WHERE slug = :s")
        assert await connection.scalar(count, {"s": demo}) == 0


async def test_import_properties(owner, make_org, tmp_path, capsys):
    org = await make_org()
    good = tmp_path / "good.csv"
    good.write_text(HEADER + "A1,One,Pune,Wakad,apartment,85 lakh\n", encoding="utf-8")
    args = ["import-properties", "--org", org.slug, "--file", str(good)]
    count = text("SELECT count(*) FROM properties WHERE org_id = :org")

    assert await run([*args, "--dry-run"]) == 0
    assert "1 rows are valid" in capsys.readouterr().out
    async with owner.connect() as connection:
        assert await connection.scalar(count, {"org": org.id}) == 0

    assert await run([*args, "--publish"]) == 0
    assert "1 created, 0 updated" in capsys.readouterr().out
    assert await run(args) == 0
    assert "0 created, 1 updated" in capsys.readouterr().out
    async with owner.connect() as connection:
        published = text("SELECT published FROM properties WHERE org_id = :org")
        assert await connection.scalar(published, {"org": org.id}) is True
        audits = text(
            "SELECT count(*) FROM audit_logs WHERE org_id = :org AND action = 'properties.imported'"
        )
        assert await connection.scalar(audits, {"org": org.id}) == 2


async def test_import_errors_are_listed_and_import_nothing(owner, make_org, tmp_path, capsys):
    org = await make_org()
    bad = tmp_path / "bad.csv"
    bad.write_text(
        HEADER + "A1,One,Pune,Wakad,apartment,85 lakh\nA2,Two,Pune,Wakad,castle,9\n",
        encoding="utf-8",
    )
    assert await run(["import-properties", "--org", org.slug, "--file", str(bad)]) == 1
    error = capsys.readouterr().err
    assert "Row 3, property_type:" in error and "Row 3, price:" in error
    assert "Nothing was imported" in error
    async with owner.connect() as connection:
        count = text("SELECT count(*) FROM properties WHERE org_id = :org")
        assert await connection.scalar(count, {"org": org.id}) == 0


async def test_import_explains_a_missing_file_or_organisation(make_org, tmp_path, capsys):
    org = await make_org()
    missing = str(tmp_path / "no.csv")
    assert await run(["import-properties", "--org", org.slug, "--file", missing]) == 1
    assert "Could not read that file" in capsys.readouterr().err
    assert await run(["import-properties", "--org", "no-such-org", "--file", missing]) == 1
    assert "not found" in capsys.readouterr().err
