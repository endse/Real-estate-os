"""Follow-ups the AI agent handles by ringing the customer."""

from pathlib import Path

from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade() -> None:
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    # The file holds many statements, which only the raw driver connection accepts in one call.
    op.get_bind().connection.dbapi_connection.run_async(lambda driver: driver.execute(sql))


def downgrade() -> None:
    op.execute("DROP FUNCTION claim_ai_followup(timestamptz, int, boolean)")
    # Callbacks made for follow-ups cannot exist in the older tables.
    op.execute(
        "DELETE FROM callback_attempts WHERE callback_id IN"
        " (SELECT id FROM callbacks WHERE followup_id IS NOT NULL)"
    )
    op.execute("DELETE FROM callbacks WHERE followup_id IS NOT NULL")
    op.execute("ALTER TABLE callbacks DROP COLUMN followup_id CASCADE")
    op.execute("ALTER TABLE callbacks ALTER COLUMN enquiry_id SET NOT NULL")
    op.execute("REVOKE UPDATE ON followups FROM app_user")
    op.execute(
        "ALTER TABLE followups DROP COLUMN handler CASCADE, DROP COLUMN consent_basis CASCADE,"
        " DROP COLUMN consent_at CASCADE, DROP COLUMN consent_by CASCADE,"
        " DROP COLUMN ai_claimed_until, DROP CONSTRAINT followups_org_id_id_key"
    )
    op.execute("GRANT UPDATE ON followups TO app_user")
