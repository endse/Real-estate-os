"""Property images and demo listings."""

from pathlib import Path

from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    # The file holds many statements, which only the raw driver connection accepts in one call.
    op.get_bind().connection.dbapi_connection.run_async(lambda driver: driver.execute(sql))


def downgrade() -> None:
    op.execute("DROP TABLE property_images")
    op.execute("ALTER TABLE properties DROP COLUMN is_demo")
