"""Calls from the CRM, and finding calls whose gateway was lost."""

from pathlib import Path

from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade() -> None:
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    # The file holds many statements, which only the raw driver connection accepts in one call.
    op.get_bind().connection.dbapi_connection.run_async(lambda driver: driver.execute(sql))


def downgrade() -> None:
    op.execute("DROP FUNCTION find_lost_calls(timestamptz)")
    op.execute("DROP FUNCTION find_browser_call_token(bytea)")
    op.execute("DROP INDEX calls_in_progress")
    op.execute("DROP TABLE browser_call_tokens")
