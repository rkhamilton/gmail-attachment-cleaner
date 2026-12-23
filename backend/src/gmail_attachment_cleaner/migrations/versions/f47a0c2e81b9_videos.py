"""What became of videos made smaller

Revision ID: f47a0c2e81b9
Revises: e92b41c7d6a8
Create Date: 2026-12-22 23:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f47a0c2e81b9"
down_revision: str | None = "e92b41c7d6a8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = {"length": sa.Double(), "video_size": sa.String(), "video_quality": sa.String()}


def upgrade() -> None:
    for name, kind in COLUMNS.items():
        op.add_column("file_facts", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    for name in COLUMNS:
        op.drop_column("file_facts", name)
