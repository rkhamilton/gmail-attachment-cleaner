"""Which emails were chosen because an earlier one has the same files

Revision ID: a1b6d9305c7e
Revises: c3d15e7a9b24
Create Date: 2026-12-24 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1b6d9305c7e"
down_revision: str | None = "c3d15e7a9b24"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "decisions", sa.Column("repeated", sa.Boolean(), server_default=sa.false(), nullable=False)
    )


def downgrade() -> None:
    op.drop_column("decisions", "repeated")
