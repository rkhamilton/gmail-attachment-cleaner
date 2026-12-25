"""Emails that the app left alone on purpose are Skipped, not Failed

Revision ID: a4c8e1f39d57
Revises: d92f4b7c1e05
Create Date: 2026-12-25 18:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a4c8e1f39d57"
down_revision: str | None = "d92f4b7c1e05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The reasons that stay failures. One without a reason stays too.
FAULTS = "('unreadable', 'refused', 'check', 'unexpected')"


def upgrade() -> None:
    op.execute(f"UPDATE decisions SET status = 'skipped' WHERE status = 'failed' AND reason NOT IN {FAULTS}")
    op.execute(f"UPDATE cleaned SET state = 'skipped' WHERE state = 'failed' AND reason NOT IN {FAULTS}")


def downgrade() -> None:
    op.execute("UPDATE decisions SET status = 'failed' WHERE status = 'skipped'")
    op.execute("UPDATE cleaned SET state = 'failed' WHERE state = 'skipped'")
