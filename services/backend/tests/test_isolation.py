"""One organisation must never see or touch another's data, whatever the app code does."""

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

ADD_CUSTOMER = text(
    "INSERT INTO customers (org_id, phone_e164) VALUES (:org, '+919800000001') RETURNING id"
)


async def test_every_tenant_table_has_a_policy(owner):
    async with owner.connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT c.relname FROM pg_class c WHERE c.relkind = 'r'"
                " AND c.relnamespace = 'public'::regnamespace AND c.relname <> 'alembic_version'"
                " AND NOT (c.relrowsecurity AND EXISTS"
                " (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid))"
            )
        )
        assert rows.scalars().all() == []


async def test_app_role_cannot_bypass_row_security(owner):
    async with owner.connect() as connection:
        row = await connection.execute(
            text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'app_user'")
        )
        assert row.one() == (False, False)


async def test_no_tenant_means_no_rows(db, make_org):
    org = await make_org()
    async with db.tenant(org.id) as connection:
        await connection.execute(ADD_CUSTOMER, {"org": org.id})
    async with db.anonymous() as connection:
        for table in ("organizations", "users", "customers", "phone_lines", "sessions"):
            assert await connection.scalar(text(f"SELECT count(*) FROM {table}")) == 0


async def test_other_tenant_cannot_read_update_or_insert(db, make_org):
    a, b = await make_org(), await make_org()
    async with db.tenant(a.id) as connection:
        customer = await connection.scalar(ADD_CUSTOMER, {"org": a.id})
    async with db.tenant(b.id) as connection:
        assert await connection.scalar(text("SELECT count(*) FROM customers")) == 0
        changed = await connection.execute(
            text("UPDATE customers SET name = 'x' WHERE id = :id"), {"id": customer}
        )
        assert changed.rowcount == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.tenant(b.id) as connection:
            await connection.execute(ADD_CUSTOMER, {"org": a.id})


async def test_cannot_link_to_another_tenants_row(db, make_org):
    a, b = await make_org(), await make_org()
    async with db.tenant(a.id) as connection:
        customer = await connection.scalar(ADD_CUSTOMER, {"org": a.id})
    with pytest.raises(IntegrityError):
        async with db.tenant(b.id) as connection:
            await connection.execute(
                text("INSERT INTO leads (org_id, customer_id, source) VALUES (:org, :c, 'manual')"),
                {"org": b.id, "c": customer},
            )


async def test_tenant_does_not_leak_between_pooled_connections(db, make_org):
    orgs = [await make_org() for _ in range(4)]

    async def visible(org) -> list:
        async with db.tenant(org.id) as connection:
            await asyncio.sleep(0)
            return (await connection.execute(text("SELECT id FROM organizations"))).scalars().all()

    seen = await asyncio.gather(*(visible(org) for org in orgs * 10))
    assert seen == [[org.id] for org in orgs * 10]
    async with db.anonymous() as connection:
        assert await connection.scalar(text("SELECT count(*) FROM organizations")) == 0


@pytest.mark.parametrize("table", ["activities", "audit_logs", "transcript_turns"])
async def test_history_cannot_be_rewritten(db, make_org, table):
    org = await make_org()
    for statement in (f"UPDATE {table} SET org_id = org_id", f"DELETE FROM {table}"):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with db.tenant(org.id) as connection:
                await connection.execute(text(statement))


async def test_org_is_found_from_the_dialled_number(db, make_org):
    org = await make_org()
    async with db.anonymous() as connection:
        find = text("SELECT org_for_line(:line)")
        assert await connection.scalar(find, {"line": org.phone_line}) == org.id
        assert await connection.scalar(find, {"line": "+911111111111"}) is None
