"""Call summaries, which are also the queue of calls waiting to be summarised."""

from pathlib import Path

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    # The file holds many statements, which only the raw driver connection accepts in one call.
    op.get_bind().connection.dbapi_connection.run_async(lambda driver: driver.execute(sql))


def downgrade() -> None:
    op.execute("DROP FUNCTION claim_summary_job(int, int)")
    op.execute("DROP TABLE call_summaries")
