"""What downsizing and saving files need to remember, and runs that carry on the next day

Revision ID: d3a86f5b0e12
Revises: b7d4e90c1f36
Create Date: 2026-12-22 15:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from gmail_attachment_cleaner.database import UtcDateTime

revision: str = "d3a86f5b0e12"
down_revision: str | None = "b7d4e90c1f36"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ADDED = {
    "runs": [
        ("options", sa.String()),
        ("confirmed_at", UtcDateTime()),
        ("carry_on_at", UtcDateTime()),
    ],
    "cleaned": [("saved", sa.String())],
    "file_facts": [
        ("megapixels", sa.Integer()),
        ("quality", sa.Integer()),
        ("new_size", sa.Integer()),
        ("why", sa.String()),
        ("seconds", sa.Double()),
    ],
}


def upgrade() -> None:
    for table, columns in ADDED.items():
        for name, kind in columns:
            op.add_column(table, sa.Column(name, kind, nullable=True))
    # Until now, cleaning only removed files.
    op.add_column("cleaned", sa.Column("action", sa.String(), nullable=False, server_default="remove"))


def downgrade() -> None:
    op.drop_column("cleaned", "action")
    for table, columns in ADDED.items():
        for name, _ in columns:
            op.drop_column(table, name)
