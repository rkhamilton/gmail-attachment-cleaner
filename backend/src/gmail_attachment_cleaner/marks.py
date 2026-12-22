"""What the person has decided about each email: keep it, remove its attachments, or downsize them.

Marking only records the decision here. Nothing is sent to Gmail until the queue is run.
"""

import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import Engine, case, delete, func, insert, select
from sqlalchemy.orm import Session

from .database import DRAFT, Attachment, Cleaned, Decision, Message, MessageLabel, among
from .rebuild import SIGNATURES

type Mark = Literal["keep", "remove", "downsize"]
type Choice = Literal["unreviewed", "keep", "remove", "downsize"]  # what a person can mark an email
type Status = Literal["unreviewed", "keep", "remove", "downsize", "failed"]  # failed: by a run

QUEUED: tuple[Mark, ...] = ("remove", "downsize")
# Why a run couldn't clean an email.
type Reason = Literal[
    "signed",  # or encrypted
    "draft",
    "snoozed",  # or muted, which no app can do to the copy
    "nothing",  # no attachments to remove
    "changed",  # Gmail describes it differently from the index
    "date",  # its Date header isn't when Gmail says it arrived, so a copy would move
    "unreadable",
    "refused",  # Gmail wouldn't take the copy
    "check",  # the copy didn't match
    "deleted",  # the person deleted one version of it before the app had finished
    "unexpected",
]
SHRINKABLE = ("picture", "video")  # kinds of attachment Downsize can do something with
DOWNSIZE_READY = False  # Downsize isn't offered until stage 5 builds it


class Queue(BaseModel):
    """The work that running the queue would do."""

    remove: int = 0  # emails
    downsize: int = 0
    frees: int = 0  # bytes; an estimate if any email is set to Downsize


class Review(BaseModel):
    """How far the person has got."""

    reviewed: int  # emails with any status other than Unreviewed, and those already cleaned
    unreviewed: int
    queue: Queue


class Marked(BaseModel):
    """What a mark did. Skipped emails keep the status they had."""

    marked: int
    drafts: int  # skipped: unfinished, so not the app's to change
    signed: int  # skipped: signed or encrypted, which a change would break
    running: int  # skipped: a run is cleaning them
    nothing_to_downsize: int  # skipped: no pictures or videos
    undo: int | None  # pass to Marks.undo; None if nothing changed
    queue: Queue


type _Decided = tuple[str, datetime, str | None]  # status, when, and why it failed


class CantUndo(Exception):
    """Only the latest mark can be undone, while the app is running."""


def possible_marks(draft: bool, attachments: list[Attachment]) -> list[Mark]:
    """The marks that can apply to an email."""
    if draft or is_signed(attachments):
        return ["keep"]
    if DOWNSIZE_READY and any(a.kind in SHRINKABLE for a in attachments):
        return ["keep", "remove", "downsize"]
    return ["keep", "remove"]


def is_signed(attachments: list[Attachment]) -> bool:
    return any(a.content_type in SIGNATURES for a in attachments)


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


def review(engine: Engine, running: Iterable[str] = ()) -> Review:
    """Emails a run has already taken on aren't in the queue: they aren't work for the next one."""
    status = case((among(Decision.message_id, running), "running"), else_=Decision.status)
    with Session(engine) as session:
        messages = session.scalar(select(func.count(func.distinct(Attachment.message_id))))
        found = {
            value: (count, size)
            for value, count, size in session.execute(
                # Joining the attachments leaves out decisions about emails no longer in the index.
                select(status, func.count(func.distinct(Decision.message_id)), func.sum(_FREES))
                .select_from(Decision)
                .join(Attachment, Attachment.message_id == Decision.message_id)
                .group_by(status)
            )
        }
        cleaned = session.scalar(
            select(func.count(func.distinct(Cleaned.message_id))).where(
                Cleaned.state.in_(("cleaned", "freed"))
            )
        )
    marked = sum(count for count, _ in found.values())
    remove, downsize = (found.get(mark, (0, 0)) for mark in QUEUED)
    return Review(
        reviewed=marked + cleaned,
        unreviewed=messages - marked,
        queue=Queue(remove=remove[0], downsize=downsize[0], frees=remove[1] + downsize[1]),
    )


class Marks:
    """Records decisions for one account."""

    def __init__(self, engine: Engine, on_change: Callable[[], None] = lambda: None):
        self.engine = engine
        self.on_change = on_change
        self._lock = threading.Lock()
        self._marks = 0  # how many so far, which numbers them for undo
        # The latest mark's emails, with the status each had, when it was set and why (None: Unreviewed).
        self._before: dict[str, _Decided | None] = {}
        self.running: set[str] = set()  # emails a run is working through, which can't be marked

    def queued(self) -> list[str]:
        """The emails to remove attachments from, biggest first."""
        with Session(self.engine) as session:
            return list(
                session.scalars(
                    select(Message.id)
                    .join(Decision, Decision.message_id == Message.id)
                    .where(Decision.status == "remove")
                    .order_by(Message.size.desc(), Message.id)
                )
            )

    def start_run(self) -> list[str]:
        """Hold the queued emails for a run. What was marked before it can no longer be undone."""
        with self._lock:
            ids = self.queued()
            self.running = set(ids)
            self._before = {}
        return ids

    def end_run(self) -> None:
        self.running = set()

    def mark(self, ids: list[str], status: Choice) -> Marked:
        with self._lock, Session(self.engine) as session:
            asked = set(session.scalars(select(Message.id).where(among(Message.id, ids))))
            emails = asked - self.running
            drafts: set[str] = set()
            signed: set[str] = set()
            nothing: set[str] = set()
            if status in QUEUED:
                drafts = emails & set(
                    session.scalars(select(MessageLabel.message_id).where(MessageLabel.label == DRAFT))
                )
                signed = (emails - drafts) & set(
                    session.scalars(
                        select(Attachment.message_id).where(Attachment.content_type.in_(SIGNATURES))
                    )
                )
            if status == "downsize" and not DOWNSIZE_READY:
                nothing = emails - drafts - signed
            elif status == "downsize":
                nothing = (emails - drafts - signed) - set(
                    session.scalars(
                        select(Attachment.message_id).where(
                            among(Attachment.message_id, ids), Attachment.kind.in_(SHRINKABLE)
                        )
                    )
                )
            marked = emails - drafts - signed - nothing
            before = {
                d.message_id: (d.status, d.marked_at, d.reason)
                for d in session.scalars(select(Decision).where(among(Decision.message_id, marked)))
            }
            # Only what changes, so that pressing a mark twice leaves the first one undoable.
            changes = {i for i in marked if before.get(i, ("unreviewed",))[0] != status}
            undo = None
            if changes:
                decision = None if status == "unreviewed" else (status, datetime.now(UTC), None)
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
            signed=len(signed),
            running=len(asked) - len(emails),
            nothing_to_downsize=len(nothing),
            undo=undo,
            queue=review(self.engine, self.running).queue,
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


def _record(session: Session, decisions: dict[str, _Decided | None]) -> None:
    session.execute(delete(Decision).where(among(Decision.message_id, decisions)))
    rows = [
        {"message_id": message_id, "status": decision[0], "marked_at": decision[1], "reason": decision[2]}
        for message_id, decision in decisions.items()
        if decision
    ]
    if rows:
        session.execute(insert(Decision), rows)
