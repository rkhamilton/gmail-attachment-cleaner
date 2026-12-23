"""Never reuse attachment IDs

The browser keeps thumbnails by attachment ID for a year. SQLite reuses the highest IDs after rows are
deleted unless the table uses AUTOINCREMENT, so a new attachment could show an old one's thumbnail.
The table is rebuilt with AUTOINCREMENT, keeping its rows.

Revision ID: 683a4edd62be
Revises: 8b009420ccab
Create Date: 2026-12-21 14:55:56.254687
"""

from collections.abc import Sequence

from alembic import op

revision: str = "683a4edd62be"
down_revision: str | None = "8b009420ccab"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("attachments", recreate="always", table_kwargs={"sqlite_autoincrement": True}):
        pass


def downgrade() -> None:
    with op.batch_alter_table("attachments", recreate="always"):
        pass
