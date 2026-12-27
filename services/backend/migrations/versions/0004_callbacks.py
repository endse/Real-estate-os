"""Enquiry forms, enquiries and the callbacks made for them."""

from pathlib import Path

from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    # The file holds many statements, which only the raw driver connection accepts in one call.
    op.get_bind().connection.dbapi_connection.run_async(lambda driver: driver.execute(sql))


def downgrade() -> None:
    op.execute("DROP FUNCTION find_enquiry_form(text)")
    op.execute("DROP FUNCTION find_callback_token(bytea)")
    op.execute("DROP FUNCTION claim_callback(timestamptz, int)")
    op.execute("DROP FUNCTION claim_callback_attempt(timestamptz, int)")
    op.execute(
        "DROP TABLE callback_attempts, callbacks, callback_approvals, callback_settings,"
        " enquiries, enquiry_forms"
    )
    op.execute("DROP FUNCTION keep_revocation()")
