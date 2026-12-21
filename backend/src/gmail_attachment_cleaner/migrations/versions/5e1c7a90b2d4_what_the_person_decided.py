"""What the person decided about each email

Not linked to the messages table: a scan deletes and adds those rows, and the decisions must outlive that.
From here on, a migration must never drop what a person has decided.

Revision ID: 5e1c7a90b2d4
Revises: 683a4edd62be
Create Date: 2026-12-21 19:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import gmail_attachment_cleaner.database

revision: str = "5e1c7a90b2d4"
down_revision: str | None = "683a4edd62be"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "decisions",
        sa.Column("message_id", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("marked_at", gmail_attachment_cleaner.database.UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("message_id"),
    )
    op.create_index(op.f("ix_decisions_status"), "decisions", ["status"])


def downgrade() -> None:
    op.drop_table("decisions")
