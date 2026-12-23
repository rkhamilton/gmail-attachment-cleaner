"""Downsize settings for each email, instead of one choice for a whole run

Revision ID: e92b41c7d6a8
Revises: d3a86f5b0e12
Create Date: 2026-12-22 21:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e92b41c7d6a8"
down_revision: str | None = "d3a86f5b0e12"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# From the choices for a run, as JSON in {0}. The defaults of then stand in for what is missing.
SETTINGS = (
    "json_object('megapixels', coalesce(json_extract({0}, '$.megapixels'), 2),"
    " 'quality', coalesce(json_extract({0}, '$.quality'), 80))"
)
CHOSEN = "(SELECT value FROM remembered WHERE key = 'cleaning')"
OF_ITS_RUN = "(SELECT options FROM runs WHERE runs.id = cleaned.run_id)"


def upgrade() -> None:
    op.add_column("decisions", sa.Column("settings", sa.String(), nullable=True))
    op.add_column("cleaned", sa.Column("settings", sa.String(), nullable=True))
    # Emails keep the settings they would have been, or were, cleaned with.
    op.execute(f"UPDATE decisions SET settings = {SETTINGS.format(CHOSEN)} WHERE status = 'downsize'")
    op.execute(f"UPDATE cleaned SET settings = {SETTINGS.format(OF_ITS_RUN)} WHERE action = 'downsize'")
    op.execute(
        f"INSERT OR REPLACE INTO remembered (key, value) SELECT 'downsize', {SETTINGS.format('value')}"
        " FROM remembered WHERE key = 'cleaning'"
    )


def downgrade() -> None:
    op.execute("DELETE FROM remembered WHERE key = 'downsize'")
    op.drop_column("cleaned", "settings")
    op.drop_column("decisions", "settings")
