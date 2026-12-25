"""The written record of every email that is cleaned: which step it reached, and how it ended.

cleaner.py writes each step here before it takes it, so that after any interruption the app knows what was in
progress. History shows the same records. Never touches Gmail.
"""

import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import Engine, delete, select, update
from sqlalchemy.orm import Session, aliased

from .database import Cleaned, Decision, Message, Run
from .marks import Reason, outcome
from .options import Options
from .plan import Work
from .records import note_files

# Where an email is. The first group is in progress; each names the step to take next, or to check on.
type State = Literal[
    "adding",  # its copy is about to be added, or may have been
    "added",  # its copy is there, not checked yet
    "checked",  # its copy matches: the original can go to Trash
    "rejected",  # its copy doesn't match, and is to go to Trash
    "undoing",
    "taken_out",  # being undone too, but the person took the original out of Trash: only the copy is to go
    "cleaned",  # done, with the original in Trash
    "failed",  # something went wrong, and the original wasn't touched
    "skipped",  # nor here: the app couldn't be sure to lose nothing, or the person had changed it in Gmail
    "kept",  # nor here: none of its photos and videos came out smaller
    "freed",  # the original is gone from Trash, so its space is free
    "undone",
    "restored",  # the person took the original out of Trash in Gmail
]
UNDOING = ("undoing", "taken_out")
IN_PROGRESS = ("adding", "added", "checked", "rejected", *UNDOING)

KEPT_IN_TRASH = timedelta(days=30)  # then Gmail deletes it for good
CAN_UNDO = KEPT_IN_TRASH - timedelta(days=1)  # because it may do so at any time on that day


class Moved(Exception):
    """The email is no longer at the step this was about to take."""


class Cleanings:
    def __init__(self, engine: Engine):
        self.engine = engine

    def unfinished(self) -> int | None:
        """The email in progress, if there is one. There is never more than one."""
        with Session(self.engine) as session:
            return session.scalar(select(Cleaned.id).where(Cleaned.state.in_(IN_PROGRESS)).limit(1))

    def row(self, row_id: int) -> Cleaned:
        with Session(self.engine) as session:
            return session.get_one(Cleaned, row_id)

    def in_trash(self) -> list[tuple[int, str, datetime]]:
        """The emails whose originals should be in Trash: the record's ID, the original's, and since when."""
        with Session(self.engine) as session:
            columns = Cleaned.id, Cleaned.message_id, Cleaned.cleaned_at
            return [tuple(row) for row in session.execute(select(*columns).where(Cleaned.state == "cleaned"))]

    def options(self, row: Cleaned) -> Options:
        """The choices for the run that it was cleaned in."""
        with Session(self.engine) as session:
            return options_of(session.get_one(Run, row.run_id))

    # Before anything changes in Gmail

    def new(self, run_id: int, work: Work) -> Cleaned | None:
        """A record of an email about to be cleaned, not written down yet. None if it has left the index."""
        with Session(self.engine) as session:
            message = session.get(Message, work.id)
        if message is None:
            return None
        return Cleaned(
            run_id=run_id,
            state="adding",
            mark=secrets.token_hex(16),
            message_id=message.id,
            thread_id=message.thread_id,
            labels="[]",
            date=message.date,
            sender_name=message.sender_name,
            sender_address=message.sender_address,
            subject=message.subject,
            size=message.size,
            copy_size=0,
            files="[]",
            action=work.action,
            settings=work.settings,
        )

    def add(self, row: Cleaned) -> int:
        """Write down a new record: from here on, the email is in progress."""
        message_id = row.message_id
        with Session(self.engine) as session:
            session.add(row)
            note_files(session, message_id)
            session.commit()
            return row.id

    def add_unchanged(self, row: Cleaned, reason: Reason, keep: bool = False) -> None:
        """Write down a new record of an email that leaves the queue as it was. With `keep`, the person needs
        to do no more about it: it becomes Keep."""
        row.state, row.reason = "kept" if keep else outcome(reason), reason
        message_id = row.message_id
        with Session(self.engine) as session:
            session.add(row)
            session.merge(_decision(message_id, "keep" if keep else outcome(reason), reason))
            session.commit()

    def forget(self, message_id: str) -> None:
        """An email that Gmail says is gone or in Trash leaves the index, with its mark."""
        with Session(self.engine) as session:
            session.execute(delete(Decision).where(Decision.message_id == message_id))
            session.execute(delete(Message).where(Message.id == message_id))
            session.commit()

    # From one step to the next. Each raises Moved, and changes nothing, if the email isn't at the step that
    # `row` says.

    def advance(self, row: Cleaned, state: State, **changes) -> None:
        with Session(self.engine) as session:
            _change(session, row, state=state, **changes)
            session.commit()

    def fail(self, row: Cleaned, reason: Reason) -> None:
        """The email leaves the queue, marked Failed or Skipped."""
        with Session(self.engine) as session:
            _change(session, row, state=outcome(reason), reason=reason)
            session.merge(_decision(row.message_id, outcome(reason), reason))
            session.commit()

    def finish(
        self, row: Cleaned, in_trash: bool, reason: Reason | None = None, just_now: bool = False
    ) -> None:
        """The copy has taken the original's place. Unless that went to Trash `just_now`, nobody knows when
        it did, only that it was after the run began."""
        with Session(self.engine) as session:
            state = "cleaned" if in_trash else "freed"
            when = datetime.now(UTC) if just_now else session.get_one(Run, row.run_id).started_at
            _change(session, row, state=state, reason=reason, cleaned_at=when, copy_id=row.copy_id)
            session.execute(delete(Decision).where(Decision.message_id == row.message_id))
            session.execute(delete(Message).where(Message.id == row.message_id))
            if row.action == "downsize" and row.copy_id:
                # The copy still has files, so the next scan finds it, but it has been decided on.
                session.merge(_decision(row.copy_id, "keep"))
            session.commit()

    def finish_undo(self, row: Cleaned) -> None:
        """The original is back in the copy's place."""
        with Session(self.engine) as session:
            _change(session, row, state="undone")
            session.execute(delete(Decision).where(Decision.message_id == row.copy_id))
            session.commit()

    def remove(self, row: Cleaned) -> None:
        """As if it was never started, so it stays in the queue."""
        with Session(self.engine) as session:
            session.execute(delete(Cleaned).where(Cleaned.id == row.id))
            session.commit()


def _change(session: Session, row: Cleaned, **changes) -> None:
    done = session.execute(
        update(Cleaned).where(Cleaned.id == row.id, Cleaned.state == row.state).values(**changes)
    )
    if done.rowcount != 1:
        raise Moved()


def _decision(
    message_id: str, status: Literal["keep", "skipped", "failed"], reason: Reason | None = None
) -> Decision:
    now = datetime.now(UTC)
    return Decision(
        message_id=message_id, status=status, marked_at=now, reason=reason, settings=None, repeated=False
    )


def options_of(run: Run) -> Options:
    return Options.model_validate_json(run.options) if run.options else Options()


def changed_since():
    """Whether an email's copy was itself cleaned later, which has to be undone first."""
    later = aliased(Cleaned)
    return (
        select(later.id)
        .where(later.message_id == Cleaned.copy_id, later.state.in_(("cleaned", "freed", *IN_PROGRESS)))
        .exists()
    )
