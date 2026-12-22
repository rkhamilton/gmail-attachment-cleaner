"""What the person has decided about each email: keep it, remove its attachments, or downsize them.

Marking only records the decision here. Nothing is sent to Gmail until the queue is run.
"""

import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import Engine, delete, func, insert, select
from sqlalchemy.orm import Session

from . import plan
from .database import DRAFT, Attachment, Cleaned, Decision, Message, MessageLabel, among
from .options import Options, SavedOptions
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
    # Downsize left these alone, and they became Keep:
    "small",  # its pictures are small already
    "unshrinkable",  # its pictures couldn't be made smaller
]


class Queue(BaseModel):
    """The work that running the queue would do."""

    remove: int = 0  # emails
    downsize: int = 0
    frees: int = 0  # bytes; an estimate if any email is set to Downsize
    download: int = 0  # bytes of files, about
    seconds: int = 0  # about how long it takes, if that's within a day
    days: int = 1  # how many it takes, at the most the app downloads and uploads in one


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
    nothing_to_downsize: int  # skipped: no photos that are worth making smaller
    undo: int | None  # pass to Marks.undo; None if nothing changed
    queue: Queue


type _Decided = tuple[str, datetime, str | None]  # status, when, and why it failed


class CantUndo(Exception):
    """Only the latest mark can be undone, while the app is running."""


def possible_marks(draft: bool, attachments: list[Attachment]) -> list[Mark]:
    """The marks that can apply to an email."""
    if draft or is_signed(attachments):
        return ["keep"]
    if any(a.shrinkable for a in attachments):
        return ["keep", "remove", "downsize"]
    return ["keep", "remove"]


def is_signed(attachments: list[Attachment]) -> bool:
    return any(a.content_type in SIGNATURES for a in attachments)


def frees(status: Status, attachments: list[Attachment], options: Options) -> int | None:
    """The space running the queue would free for one email. None if it isn't queued. See plan.frees."""
    match status:
        case "remove":
            return sum(a.stored for a in attachments)
        case "downsize":
            return sum((a.size - options.smaller(a.size)) * 78 // 57 for a in attachments if a.shrinkable)
    return None


def review(engine: Engine, running: Iterable[str] = (), options: Options | None = None) -> Review:
    """Emails a run has already taken on aren't in the queue: they aren't work for the next one."""
    with Session(engine) as session:
        messages = session.scalar(select(func.count(func.distinct(Attachment.message_id))))
        # Looking at the attachments leaves out decisions about emails no longer in the index.
        there = select(Attachment.message_id)
        marked = session.scalar(
            select(func.count()).select_from(Decision).where(Decision.message_id.in_(there))
        )
        # An email that was made smaller has a copy, which is kept, and may have been cleaned again since.
        # However often it was changed, it was decided on once.
        good = Cleaned.state.in_(("cleaned", "freed"))
        copies = select(Cleaned.copy_id).where(good, Cleaned.copy_id.is_not(None))
        kept_copies = session.scalar(
            select(func.count())
            .select_from(Decision)
            .where(Decision.message_id.in_(there), Decision.message_id.in_(copies))
        )
        cleaned = session.scalar(
            select(func.count(func.distinct(Cleaned.message_id))).where(
                good, Cleaned.message_id.not_in(copies)
            )
        )
    work = plan.queued(engine, options or SavedOptions(engine).get(), without=running)
    downsize = sum(w.action == "downsize" for w in work)
    return Review(
        reviewed=marked - kept_copies + cleaned,
        unreviewed=messages - marked,
        queue=Queue(
            remove=len(work) - downsize,
            downsize=downsize,
            frees=sum(w.frees for w in work),
            download=sum(w.download for w in work if w.whole),
            seconds=plan.seconds(work),
            days=plan.days(work),
        ),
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
        self.options = SavedOptions(engine)

    def queued(self, options: Options | None = None, confirmed_at: datetime | None = None) -> list[plan.Work]:
        """The emails to clean, in order. See plan.queued."""
        return plan.queued(self.engine, options or self.options.get(), confirmed_at)

    def start_run(self, options: Options, confirmed_at: datetime | None = None) -> list[plan.Work]:
        """Hold the queued emails for a run. What was marked before it can no longer be undone."""
        with self._lock:
            work = self.queued(options, confirmed_at)
            self.running = {w.id for w in work}
            self._before = {}
        return work

    def end_run(self) -> None:
        self.running = set()

    def review(self) -> Review:
        return review(self.engine, self.running, self.options.get())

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
            if status == "downsize":
                nothing = (emails - drafts - signed) - set(
                    session.scalars(
                        select(Attachment.message_id).where(
                            among(Attachment.message_id, ids), Attachment.shrinkable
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
            queue=self.review().queue,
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
