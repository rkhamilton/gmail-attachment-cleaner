"""What the person has decided about each email: keep it, remove its attachments, or downsize them.

Marking only records the decision here. Nothing is sent to Gmail until the queue is run.
"""

import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import Engine, case, delete, func, insert, select
from sqlalchemy.orm import Session

from .database import DRAFT, Attachment, Decision, Message, MessageLabel, among

type Mark = Literal["keep", "remove", "downsize"]
type Status = Literal["unreviewed", "keep", "remove", "downsize"]

QUEUED: tuple[Mark, ...] = ("remove", "downsize")
SHRINKABLE = ("picture", "video")  # kinds of attachment Downsize can do something with


class Queue(BaseModel):
    """The work that running the queue would do."""

    remove: int = 0  # emails
    downsize: int = 0
    frees: int = 0  # bytes; an estimate if any email is set to Downsize


class Review(BaseModel):
    """How far the person has got."""

    reviewed: int  # emails with any status other than Unreviewed
    unreviewed: int
    queue: Queue


class Marked(BaseModel):
    """What a mark did. Skipped emails keep the status they had."""

    marked: int
    drafts: int  # skipped: whether drafts can be cleaned isn't settled yet
    nothing_to_downsize: int  # skipped: no pictures or videos
    undo: int | None  # pass to Marks.undo; None if nothing changed
    queue: Queue


class CantUndo(Exception):
    """Only the latest mark can be undone, while the app is running."""


def possible_marks(draft: bool, kinds: set[str]) -> list[Mark]:
    """The marks that can apply to an email."""
    if draft:
        return ["keep"]
    if kinds.isdisjoint(SHRINKABLE):
        return ["keep", "remove"]
    return ["keep", "remove", "downsize"]


def frees(status: Status, attachments: list[Attachment]) -> int | None:
    """The space running the queue would free for one email. None if it isn't queued."""
    match status:
        case "remove":
            return sum(a.stored for a in attachments)
        case "downsize":
            # Half of each picture, until downsizing has settings to estimate from. Videos count as
            # nothing, because shrinking them will be off by default.
            return sum(a.stored // 2 for a in attachments if a.kind == "picture")
    return None


_FREES = case(  # the same, in SQL, for one attachment
    (Decision.status == "remove", Attachment.stored),
    ((Decision.status == "downsize") & (Attachment.kind == "picture"), Attachment.stored // 2),
    else_=0,
)


def review(engine: Engine) -> Review:
    with Session(engine) as session:
        messages = session.scalar(select(func.count(func.distinct(Attachment.message_id))))
        found = {
            status: (count, size)
            for status, count, size in session.execute(
                # Joining the attachments leaves out decisions about emails no longer in the index.
                select(Decision.status, func.count(func.distinct(Decision.message_id)), func.sum(_FREES))
                .join(Attachment, Attachment.message_id == Decision.message_id)
                .group_by(Decision.status)
            )
        }
    reviewed = sum(count for count, _ in found.values())
    remove, downsize = (found.get(status, (0, 0)) for status in QUEUED)
    return Review(
        reviewed=reviewed,
        unreviewed=messages - reviewed,
        queue=Queue(remove=remove[0], downsize=downsize[0], frees=remove[1] + downsize[1]),
    )


class Marks:
    """Records decisions for one account."""

    def __init__(self, engine: Engine, on_change: Callable[[], None] = lambda: None):
        self.engine = engine
        self.on_change = on_change
        self._lock = threading.Lock()
        self._marks = 0  # how many so far, which numbers them for undo
        # The latest mark's emails, with the status each had and when it was set (None: Unreviewed).
        self._before: dict[str, tuple[str, datetime] | None] = {}

    def mark(self, ids: list[str], status: Status) -> Marked:
        with self._lock, Session(self.engine) as session:
            emails = set(session.scalars(select(Message.id).where(among(Message.id, ids))))
            drafts: set[str] = set()
            nothing: set[str] = set()
            if status in QUEUED:
                drafts = emails & set(
                    session.scalars(select(MessageLabel.message_id).where(MessageLabel.label == DRAFT))
                )
            if status == "downsize":
                nothing = (emails - drafts) - set(
                    session.scalars(
                        select(Attachment.message_id).where(
                            among(Attachment.message_id, ids), Attachment.kind.in_(SHRINKABLE)
                        )
                    )
                )
            marked = emails - drafts - nothing
            before = {
                d.message_id: (d.status, d.marked_at)
                for d in session.scalars(select(Decision).where(among(Decision.message_id, marked)))
            }
            # Only what changes, so that pressing a mark twice leaves the first one undoable.
            changes = {i for i in marked if before.get(i, ("unreviewed", None))[0] != status}
            undo = None
            if changes:
                decision = None if status == "unreviewed" else (status, datetime.now(UTC))
                _record(session, dict.fromkeys(changes, decision))
                session.commit()
                self._before = {message_id: before.get(message_id) for message_id in changes}
                self._marks += 1
                undo = self._marks
        if changes:
            self.on_change()
        return Marked(
            marked=len(marked),
            drafts=len(drafts),
            nothing_to_downsize=len(nothing),
            undo=undo,
            queue=review(self.engine).queue,
        )

    def undo(self, mark: int) -> None:
        """Give every email in the latest mark the status it had before. Raises CantUndo otherwise."""
        with self._lock:
            if mark != self._marks or not self._before:
                raise CantUndo()
            with Session(self.engine) as session:
                _record(session, self._before)
                session.commit()
            self._before = {}
        self.on_change()


def _record(session: Session, decisions: dict[str, tuple[str, datetime] | None]) -> None:
    session.execute(delete(Decision).where(among(Decision.message_id, decisions)))
    rows = [
        {"message_id": message_id, "status": decision[0], "marked_at": decision[1]}
        for message_id, decision in decisions.items()
        if decision
    ]
    if rows:
        session.execute(insert(Decision), rows)
