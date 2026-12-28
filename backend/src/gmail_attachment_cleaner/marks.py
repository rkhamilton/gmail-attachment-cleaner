"""What the person has decided about each email: keep it, remove its attachments, or downsize them.

Marking only records the decision here. Nothing is sent to Gmail until the queue is run.
"""

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, NamedTuple

from pydantic import BaseModel
from sqlalchemy import ColumnElement, Engine, delete, func, insert, or_, select
from sqlalchemy.orm import Session

from . import plan
from .database import DRAFT, Attachment, Cleaned, Decision, Message, MessageLabel, among
from .options import (
    DownsizeSettings,
    Limits,
    Options,
    Transfers,
    last_downsize,
    saved_options,
    saved_transfers,
)
from .safety import SIGNATURE_NAMES, SIGNATURES, is_signature

type Mark = Literal["keep", "remove", "downsize"]
type Choice = Literal["unreviewed", "keep", "remove", "downsize"]  # what a person can mark an email
type Unchanged = Literal["skipped", "failed"]  # by a run: see `outcome`
type Status = Literal["unreviewed", "keep", "remove", "downsize", "skipped", "failed"]

QUEUED: tuple[Mark, ...] = ("remove", "downsize")
# Why a run didn't clean an email.
type Reason = Literal[
    "signed",  # or encrypted
    "draft",
    "snoozed",  # or muted, which no app can do to the copy
    "nothing",  # no attachments to remove
    "only_text",  # some or all of the message itself may be in a file: see safety.py
    "last_copy",  # chosen from Repeated files, but no earlier email surely has the same files: see repeats.py
    "changed",  # Gmail describes it differently from the index
    "date",  # its Date header isn't when Gmail says it arrived, so a copy would move
    "unreadable",  # Gmail didn't return all of it
    "damaged",  # it is stored in a way that the app can't be sure to read right
    "refused",  # Gmail wouldn't take the copy
    "check",  # the copy didn't match
    "deleted",  # the person deleted one version of it before the app had finished
    "unexpected",
    # Downsize left these alone, and they became Keep:
    "small",  # its photos and videos are small already
    "unshrinkable",  # they couldn't be made smaller
]
# Those that say something may be wrong with the app or Gmail, not with one email.
FAULTS: frozenset[Reason] = frozenset({"unreadable", "refused", "check", "unexpected"})


def outcome(reason: Reason) -> Unchanged:
    """Whether an email was left alone on purpose, which is no cause for concern, or something went wrong."""
    return "failed" if reason in FAULTS else "skipped"


class Queue(BaseModel):
    """The work that running the queue would do."""

    remove: int = 0  # emails
    downsize: int = 0
    frees: int = 0  # bytes; an estimate if any email is set to Downsize
    adds: int = 0  # bytes, about: the copies of the emails set to Downsize, until their originals are deleted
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
    nothing_to_downsize: int  # skipped: no photos or videos that are worth making smaller
    skipped: list[str]  # the IDs of all of those, and of any that have left the index
    undo: int | None  # pass to Marks.undo; None if nothing changed
    queue: Queue


class Estimate(BaseModel):
    """What marking emails Downsize would do, for the person to see while choosing the settings."""

    emails: int  # those it can apply to
    photos: int  # in them, that it is tried on
    videos: int
    untouched: list[Literal["picture", "video"]]  # kinds they hold, of which none can be made smaller
    frees: int  # bytes, about
    photo_size: int  # about how many bytes a photo made smaller has
    seconds: int  # about how long cleaning them takes, as in Queue
    days: int


class _Decided(NamedTuple):
    status: str
    marked_at: datetime
    reason: str | None  # why it failed or was skipped
    settings: str | None
    repeated: bool


@dataclass(frozen=True)
class _Sorted:
    """The emails asked for that a mark can apply to, and those it can't, by why."""

    can: set[str]
    drafts: set[str]
    signed: set[str]
    running: set[str]
    nothing: set[str]  # to downsize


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
    return any(is_signature(a.content_type, a.name) for a in attachments)


def _signature() -> ColumnElement[bool]:
    """The same as safety.is_signature, in SQL."""
    names = (func.lower(Attachment.name).endswith(name) for name in SIGNATURE_NAMES)
    return or_(Attachment.content_type.in_(SIGNATURES), *names)


def frees(status: Status, attachments: list[Attachment], settings: DownsizeSettings | None) -> int | None:
    """The space running the queue would free for one email. None if it isn't queued. See plan._frees."""
    match status:
        case "remove":
            return sum(a.stored for a in attachments)
        case "downsize":
            photos = sum((a.size - settings.smaller_photo(a.size)) * 78 // 57 for a in attachments if a.photo)
            videos = sum(a.size * (1 - settings.video_share()) * 78 / 57 for a in attachments if a.video)
            return round(photos + videos)
    return None


def review(
    engine: Engine,
    running: Iterable[str] = (),
    options: Options | None = None,
    limits: Limits | None = None,
) -> Review:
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
    work = plan.queued(engine, options or saved_options(engine).get(), without=running)
    downsize = sum(w.action == "downsize" for w in work)
    return Review(
        reviewed=marked - kept_copies + cleaned,
        unreviewed=messages - marked,
        queue=Queue(
            remove=len(work) - downsize,
            downsize=downsize,
            frees=sum(w.frees for w in work),
            # Not `upload`, which counts videos as if they stayed as large. An email in which nothing gets
            # smaller gets no copy.
            adds=sum(max(0, w.size - w.frees) for w in work if w.action == "downsize" and w.frees > 0),
            download=sum(w.download for w in work if w.whole),
            seconds=plan.seconds(work),
            days=plan.days(work, limits or Transfers().limits()),
        ),
    )


class Marks:
    """Records decisions for one account."""

    def __init__(self, engine: Engine, on_change: Callable[[], None] = lambda: None):
        self.engine = engine
        self.on_change = on_change
        self._lock = threading.Lock()
        self._marks = 0  # how many so far, which numbers them for undo
        # The latest mark's emails, with the decision each had (None: Unreviewed).
        self._before: dict[str, _Decided | None] = {}
        self.running: set[str] = set()  # emails a run is working through, which can't be marked
        self.options = saved_options(engine)
        self.last_downsize = last_downsize(engine)
        self.transfers = saved_transfers(engine)

    def limits(self) -> Limits:
        """The most that cleaning downloads and uploads in a day, as the person has chosen."""
        return self.transfers.get().limits()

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
        return review(self.engine, self.running, self.options.get(), self.limits())

    def _sort(self, session: Session, ids: list[str], status: Choice) -> _Sorted:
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
                session.scalars(select(Attachment.message_id).where(_signature()))
            )
        if status == "downsize":
            nothing = (emails - drafts - signed) - set(
                session.scalars(
                    select(Attachment.message_id).where(
                        among(Attachment.message_id, ids), Attachment.shrinkable
                    )
                )
            )
        return _Sorted(emails - drafts - signed - nothing, drafts, signed, asked - emails, nothing)

    def estimate(self, ids: list[str], settings: DownsizeSettings) -> Estimate:
        """What marking these emails Downsize would do. Changes nothing."""
        with Session(self.engine) as session:
            emails = self._sort(session, ids, "downsize").can
            photos, videos, all_pictures, all_videos, freed = session.execute(
                select(
                    func.count().filter(Attachment.photo),
                    func.count().filter(Attachment.video),
                    func.count().filter(Attachment.kind == "picture"),
                    func.count().filter(Attachment.kind == "video"),
                    func.sum(plan.shrinking_frees(settings)),
                ).where(among(Attachment.message_id, emails))
            ).one()
        work = plan.downsizing(self.engine, emails, settings, self.options.get())
        return Estimate(
            emails=len(emails),
            photos=photos,
            videos=videos,
            untouched=[
                *(["picture"] if all_pictures and not photos else []),
                *(["video"] if all_videos and not videos else []),
            ],
            frees=round(freed or 0),
            photo_size=settings.photo_size(),
            seconds=plan.seconds(work),
            days=plan.days(work, self.limits()),
        )

    def mark(
        self,
        ids: list[str],
        status: Choice,
        settings: DownsizeSettings | None = None,
        repeated: bool = False,
    ) -> Marked:
        """Decide on emails. `settings` are for Downsize: without them, it uses the latest ones again.

        `repeated` if they were chosen from Repeated files. Their files are then removed only if an earlier
        email still has the same ones when they are cleaned.
        """
        if status == "downsize" and settings:
            self.last_downsize.set(settings)
        chosen = self.last_downsize.get().model_dump_json() if status == "downsize" else None
        with self._lock, Session(self.engine) as session:
            emails = self._sort(session, ids, status)
            before = {
                d.message_id: _Decided(d.status, d.marked_at, d.reason, d.settings, d.repeated)
                for d in session.scalars(select(Decision).where(among(Decision.message_id, emails.can)))
            }
            decision = None
            if status != "unreviewed":
                repeated = repeated and status == "remove"
                decision = _Decided(status, datetime.now(UTC), None, chosen, repeated)
            # Only what changes, so that pressing a mark twice leaves the first one undoable.
            changes = {i for i in emails.can if not _same(before.get(i), decision)}
            undo = None
            if changes:
                _record(session, dict.fromkeys(changes, decision))
                session.commit()
                self._before = {message_id: before.get(message_id) for message_id in changes}
                self._marks += 1
                undo = self._marks
        if changes or settings:
            self.on_change()
        return Marked(
            marked=len(emails.can),
            drafts=len(emails.drafts),
            signed=len(emails.signed),
            running=len(emails.running),
            nothing_to_downsize=len(emails.nothing),
            skipped=[i for i in ids if i not in emails.can],
            undo=undo,
            queue=self.review().queue,
        )

    def undo(self, mark: int) -> None:
        """Give every email in the latest mark the decision it had before. Raises CantUndo otherwise."""
        with self._lock:
            if mark != self._marks or not self._before:
                raise CantUndo()
            with Session(self.engine) as session:
                _record(session, self._before)
                session.commit()
            self._before = {}
        self.on_change()


def _same(a: _Decided | None, b: _Decided | None) -> bool:
    """Whether two decisions are to do the same, whenever they were made."""
    if a is None or b is None:
        return a == b
    return (a.status, a.settings, a.repeated) == (b.status, b.settings, b.repeated)


def _record(session: Session, decisions: dict[str, _Decided | None]) -> None:
    session.execute(delete(Decision).where(among(Decision.message_id, decisions)))
    rows = [
        {"message_id": message_id, **decision._asdict()}
        for message_id, decision in decisions.items()
        if decision
    ]
    if rows:
        session.execute(insert(Decision), rows)
