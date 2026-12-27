"""Where each call's recording is stored."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    # A path relative to DATA_DIR. NULL means the call has no recording.
    op.execute("ALTER TABLE calls ADD COLUMN recording_path text")


def downgrade() -> None:
    op.execute("ALTER TABLE calls DROP COLUMN recording_path")
