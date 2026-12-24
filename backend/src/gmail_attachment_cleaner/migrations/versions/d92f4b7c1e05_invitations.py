"""Meeting invitations are neither files nor the message's text

They were listed as files if they had a name, and as text otherwise. The index already says which parts they
are, so they are taken out of it here, and no email has to be read from Gmail again. An email whose only file
was an invitation stays in the index without files, as a scan would leave it, so it is no longer listed.

Revision ID: d92f4b7c1e05
Revises: a1b6d9305c7e
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d92f4b7c1e05"
down_revision: str | None = "a1b6d9305c7e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The same as imap.is_invitation then. SQLite's LIKE ignores capitals.
    op.execute(
        "DELETE FROM attachments "
        "WHERE content_type IN ('text/calendar', 'application/ics') OR name LIKE '%.ics'"
    )
    # The start of the text came from the plain version, or else from the first part. Where that was an
    # invitation, it is read again when the email is next on the screen.
    op.execute(
        "UPDATE messages SET text_start = NULL WHERE id IN ("
        "SELECT i.message_id FROM text_parts i WHERE i.subtype = 'calendar' AND NOT EXISTS ("
        "SELECT 1 FROM text_parts t WHERE t.message_id = i.message_id "
        "AND (t.id < i.id OR t.subtype = 'plain')))"
    )
    op.execute("DELETE FROM text_parts WHERE subtype = 'calendar'")


def downgrade() -> None:
    pass  # an earlier version leaves an email alone if Gmail lists a file that the index doesn't
