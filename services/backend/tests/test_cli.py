"""The admin command line creates organisations and users that can then log in."""

import io
import secrets

import pytest
from sqlalchemy import text

from app import cli
from app.domain import auth
from tests.conftest import OWNER_URL

PASSWORD = "correct-horse-battery"


def new_org_args() -> tuple[str, list[str], list[str]]:
    slug = f"cli-{secrets.token_hex(6)}"
    lines = ["+9181" + "".join(secrets.choice("0123456789") for _ in range(8)) for _ in range(2)]
    args = ["create-org", "--name", "Cli Realty", "--slug", slug, "--agent-name", "Asha"]
    for line in lines:
        args += ["--line", line]
    return slug, lines, args


def user_args(slug: str, email: str, *extra: str) -> list[str]:
    return [
        "create-user",
        "--org",
        slug,
        "--email",
        email,
        "--name",
        "First Admin",
        "--role",
        "admin",
        *extra,
    ]


async def run(args: list[str], stdin: str = "") -> int:
    return await cli.run(args, owner_url=OWNER_URL, stdin=io.StringIO(stdin))


async def test_create_org_and_user_then_log_in(db, owner):
    slug, lines, args = new_org_args()
    assert await run(args) == 0
    email = f"{slug}@Example.test"
    assert (
        await run(user_args(slug, email, "--password-stdin", "--no-visits"), PASSWORD + "\n") == 0
    )

    _, user = await auth.login(db, email, PASSWORD, 1)
    assert user.role == "admin"
    async with owner.connect() as connection:
        org = (
            await connection.execute(
                text("SELECT id, name, agent_name FROM organizations WHERE slug = :s"), {"s": slug}
            )
        ).one()
        assert (org.name, org.agent_name, org.id) == ("Cli Realty", "Asha", user.org_id)
        for line in lines:
            found = text("SELECT org_for_line(:line)")
            assert await connection.scalar(found, {"line": line}) == org.id
        hours = await connection.execute(
            text(
                "SELECT weekday, opens::text, closes::text FROM visit_hours"
                " WHERE org_id = :org ORDER BY weekday"
            ),
            {"org": org.id},
        )
        assert hours.all() == [(day, "10:00:00", "18:00:00") for day in range(7)]
        visits = text("SELECT takes_visits FROM users WHERE id = :id")
        assert await connection.scalar(visits, {"id": user.user_id}) is False


async def test_password_can_be_typed_at_a_prompt(db, monkeypatch):
    slug, _, args = new_org_args()
    await run(args)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: PASSWORD)
    assert await run(user_args(slug, f"{slug}@example.test")) == 0
    await auth.login(db, f"{slug}@example.test", PASSWORD, 1)


async def test_duplicates_are_friendly(owner, capsys):
    slug, lines, args = new_org_args()
    assert await run(args) == 0
    assert await run(args) == 1
    assert "already exists" in capsys.readouterr().err

    other, _, other_args = new_org_args()
    other_args += ["--line", lines[0]]
    assert await run(other_args) == 1
    error = capsys.readouterr().err
    assert "already in use" in error and lines[0] not in error
    async with owner.connect() as connection:
        count = text("SELECT count(*) FROM organizations WHERE slug = :s")
        assert await connection.scalar(count, {"s": other}) == 0

    create = user_args(slug, f"{slug}@example.test", "--password-stdin")
    assert await run(create, PASSWORD) == 0
    assert await run(create, PASSWORD) == 1
    error = capsys.readouterr().err
    assert "already exists" in error and "Traceback" not in error


@pytest.mark.parametrize(
    ("args", "stdin", "message"),
    [
        (user_args("no-such-org", "a@example.test", "--password-stdin"), PASSWORD, "not found"),
        (
            ["create-org", "--name", "X", "--slug", "Bad Slug", "--line", "+918000000000"],
            "",
            "slug",
        ),
        (["create-org", "--name", "X", "--slug", "fine", "--line", "98000"], "", "E.164"),
    ],
)
async def test_bad_input_is_explained(migrated, capsys, args, stdin, message):
    assert await run(args, stdin) == 1
    assert message in capsys.readouterr().err


async def test_short_password_is_refused(migrated, capsys):
    slug, _, args = new_org_args()
    await run(args)
    assert await run(user_args(slug, f"{slug}@example.test", "--password-stdin"), "short") == 1
    assert "12" in capsys.readouterr().err


def test_password_is_never_an_argument():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(user_args("s", "a@example.test", "--password", PASSWORD))


async def test_unreachable_database_is_friendly(capsys):
    url = "postgresql+asyncpg://u:hidden-password@127.0.0.1:1/x"
    _, _, args = new_org_args()
    assert await cli.run(args, owner_url=url) == 1
    error = capsys.readouterr().err
    assert "database problem" in error and "hidden-password" not in error


async def test_record_approval_stores_it_and_sets_the_caller_id(owner, capsys):
    slug, _, args = new_org_args()
    assert await run(args) == 0
    approval = [
        "record-approval",
        "--org",
        slug,
        "--caller-id",
        "080 4711 1222",
        "--reference",
        "OP-7",
        "--approved-by",
        "Asha",
        "--valid-until",
    ]
    assert await run([*approval, "2999-12-31"]) == 0
    assert await run([*approval, "2999-12-31", "--kind", "dev"]) == 0
    async with owner.connect() as connection:
        found = await connection.execute(
            text(
                "SELECT a.kind, a.caller_id, a.valid_until, s.caller_id, s.enabled"
                " FROM callback_approvals a JOIN callback_settings s USING (org_id)"
                " JOIN organizations o ON o.id = a.org_id WHERE o.slug = :s ORDER BY a.kind"
            ),
            {"s": slug},
        )
        dev, operator = found.all()
    assert (dev[0], operator[0]) == ("dev", "operator")
    assert operator[1] == operator[3] == "+918047111222" and operator[4] is False
    assert operator[2].isoformat() == "2999-12-31T18:30:00+00:00"  # midnight in India
    for bad, message in (("2001-01-01", "past"), ("soon", "YYYY-MM-DD")):
        assert await run([*approval, bad]) == 1
        assert message in capsys.readouterr().err
