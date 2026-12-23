"""Large pictures wait for their thumbnails

Large pictures with no preview in their first bytes were marked "none", like those that no thumbnail can be
made of. Now they are "large", and get their thumbnail once they are on screen.

Revision ID: c3d15e7a9b24
Revises: f47a0c2e81b9
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c3d15e7a9b24"
down_revision: str | Sequence[str] | None = "f47a0c2e81b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE attachments SET thumbnail = 'large' "
        "WHERE kind = 'picture' AND thumbnail = 'none' AND size > 1000000"
    )


def downgrade() -> None:
    op.execute("UPDATE attachments SET thumbnail = 'none' WHERE thumbnail = 'large'")
