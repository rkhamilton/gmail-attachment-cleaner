"""Running the queue: replacing each email with a copy without its attachments, and undoing that.

The original goes to Trash only after its copy has been read back from Gmail and matches. Each step is
written down before it is taken. Whatever interrupts it (a lost connection, the app closing), the app looks
at what was in progress before doing anything else, and finishes that first.
"""

import contextlib
import imaplib
import json
import logging
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from email import message_from_bytes
from email.utils import parsedate_to_datetime
from typing import Literal

from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session, selectinload

from .database import Cleaned, Decision, Message, Run
from .gmail import Gmail, Info, LimitReached, Refused
from .google import NetworkError, SignInExpired
from .imap import Outline, Section, Throttled
from .marks import Marks
from .reader import GmailReader, OpenFailed, Paused, Priority, ReaderClosed
from .rebuild import MARKER, Built, CannotRebuild, sections, without_attachments
from .scan import Cancelled, Turns

log = logging.getLogger(__name__)

# Where an email is. The first group is in progress; each names the step to take next, or to check on.
type State = Literal[
    "adding",  # its copy is about to be added, or may have been
    "added",  # its copy is there, not checked yet
    "checked",  # its copy matches: the original can go to Trash
    "rejected",  # its copy doesn't match, and is to go to Trash
    "undoing",
    "cleaned",  # done, with the original in Trash
    "failed",  # the original wasn't touched
    "freed",  # the original is gone from Trash, so its space is free
    "undone",
    "restored",  # the person took the original out of Trash in Gmail
]
IN_PROGRESS = ("adding", "added", "checked", "rejected", "undoing")

type Reason = Literal[
    "signed",  # or encrypted
    "draft",
    "nothing",  # no attachments to remove
    "changed",  # Gmail describes it differently from the index
    "date",  # its Date header isn't when Gmail says it arrived, so a copy would move
    "unreadable",
    "refused",  # Gmail wouldn't take the copy
    "check",  # the copy didn't match
    "unexpected",
]
# Failures that say something may be wrong with the app or Gmail, not with one email.
SUSPICIOUS = {"unreadable", "refused", "check", "unexpected"}
MOST_IN_A_ROW = 3  # of those, before a run stops

type Kind = Literal["clean", "undo"]
type Phase = Literal["working", "paused", "offline"]
type End = Literal["finished", "stopped", "problem", "interrupted"]

READ_AHEAD = 20  # emails whose text is read from Gmail in one request
SAME_DATE = timedelta(hours=1)
LOOK_AGAIN = 60  # seconds before deciding that a copy that isn't there was never added
QUICKEST = 1.5  # seconds an email takes at the most Google allows (125 units of 5,000 a minute)
BACKOFF = (1, 2, 4, 8, 16, 32)  # seconds between tries while Gmail can't be reached, then:
OFFLINE_WAIT = 60
CLOCK_CHECK = 30  # seconds between looks at the clock while waiting, so sleep and wake don't matter
NOT_YET = timedelta(hours=1)  # an original trashed this recently may not be listed in Trash yet
FIXED_LABELS = {"SENT", "DRAFT", "TRASH", "SPAM", "CHAT"}  # Gmail doesn't let anyone change these
HEADERS = ("From", "To", "Cc", "Bcc", "Reply-To", "Subject", "Date", "In-Reply-To", "References")


@dataclass(frozen=True)
class RunProgress:
    kind: Kind
    done: int
    failed: int
    total: int
    phase: Phase = "working"
    stopping: bool = False
    seconds_left: int | None = None
    retry_at: datetime | None = None


@dataclass(frozen=True)
class RunEnded:
    """How the latest run or undo ended, until the person has seen it."""

    kind: Kind
    ended: End
    done: int
    failed: int
    left: int  # not started
    size: int  # freed, once the originals leave Trash


class Failure(Exception):
    """This email can't be cleaned or put back, and is left as it was."""

    def __init__(self, reason: Reason):
        super().__init__(reason)
        self.reason: Reason = reason


class _Stopped(Exception):
    """The person pressed Stop while the app was waiting between emails."""


class CantRun(Exception):
    """There is nothing to do, or something is running already."""


class Runner:
    """Does one thing at a time for one account, in a background thread."""

    def __init__(
        self,
        engine: Engine,
        reader: GmailReader,
        gmail: Gmail,
        marks: Marks,
        turns: Turns,
        on_change: Callable[[], None] = lambda: None,
        on_sign_in_expired: Callable[[], None] = lambda: None,
        on_undone: Callable[[], None] = lambda: None,
    ):
        self.engine = engine
        self.reader = reader
        self.gmail = gmail
        self.marks = marks
        self.turns = turns
        self.on_change = on_change
        self.on_sign_in_expired = on_sign_in_expired
        self.on_undone = on_undone
        self.kept = _Kept(engine, reader)
        self.progress: RunProgress | None = None
        self.ended: RunEnded | None = None
        self._jobs: deque[Callable[[], None]] = deque()
        self._condition = threading.Condition()
        self._cancel = threading.Event()  # the app is closing
        self._stop = threading.Event()  # the person pressed Stop
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # What the person can do

    def open(self) -> None:
        """Finish the email that was in progress when the app last closed, and nothing more."""
        with Session(self.engine) as session:
            run_id = session.scalar(select(Run.id).where(Run.finished_at.is_(None)).order_by(Run.id).limit(1))
        if run_id is not None or self._unfinished():
            self._add_job(lambda: self._pick_up(run_id))

    def run(self) -> None:
        """Clean every email queued now."""
        with self._condition:
            if self.progress:
                raise CantRun()
            ids = self.marks.start_run()
            if not ids:
                raise CantRun()
            with Session(self.engine) as session:
                run = Run(started_at=datetime.now(UTC), total=len(ids))
                session.add(run)
                session.commit()
                run_id = run.id
            self._begin("clean", len(ids))
        self._add_job(lambda: self._clean_all(run_id, ids))
        self.on_change()

    def undo(self, run_id: int | None = None, cleaned_id: int | None = None) -> None:
        """Put back one cleaned email, or all of a run's."""
        which = Cleaned.run_id == run_id if run_id is not None else Cleaned.id == cleaned_id
        with self._condition:
            if self.progress:
                raise CantRun()
            with Session(self.engine) as session:
                ids = list(session.scalars(select(Cleaned.id).where(which, Cleaned.state == "cleaned")))
            if not ids:
                raise CantRun()
            self._begin("undo", len(ids))
        self._add_job(lambda: self._undo_all(ids))
        self.on_change()

    def stop_run(self) -> None:
        """Stop after the email in progress. The rest stay as they are."""
        if self.progress:
            self.progress = replace(self.progress, stopping=True)
            self._stop.set()
            self._wake.set()
            self.on_change()

    def seen(self) -> None:
        self.ended = None
        self.on_change()

    def result(self, message_id: str) -> str:
        """What an email will say once cleaned. Changes nothing in Gmail."""
        return self.kept.build(message_id, "preview", priority=Priority.ASKED).text

    def look_in_trash(self) -> None:
        """Find out which originals have left Trash, if any are waiting there."""
        with Session(self.engine) as session:
            waiting = session.scalar(select(Cleaned.id).where(Cleaned.state == "cleaned").limit(1))
        if waiting:
            self._add_job(self._look_in_trash)

    def close(self) -> None:
        self._cancel.set()
        self._wake.set()
        with self._condition:
            self._condition.notify_all()
        # From its own thread (signing out when Google withdrew the sign-in), it just finishes.
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=150)

    # The background thread

    def _add_job(self, job: Callable[[], None]) -> None:
        with self._condition:
            self._jobs.append(job)
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, name="run", daemon=True)
                self._thread.start()
            self._condition.notify_all()

    def _work(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._jobs or self._cancel.is_set())
                if self._cancel.is_set():
                    return
                job = self._jobs.popleft()
            try:
                job()
            except Cancelled, ReaderClosed:
                return
            except SignInExpired:
                log.info("Google no longer accepts the sign-in")
                self.on_sign_in_expired()
                return
            except Exception:
                log.exception("Unexpected problem outside a run")

    def _begin(self, kind: Kind, total: int) -> None:
        self._stop.clear()
        self.ended = None
        self.progress = RunProgress(kind, 0, 0, total, seconds_left=round(total * QUICKEST))

    def _pick_up(self, run_id: int | None) -> None:
        if self._unfinished():
            log.info("Finishing the email that was in progress when the app closed")
            undoing = self._row(self._unfinished()).state == "undoing"
            with contextlib.suppress(Failure):
                self._settled(lambda: None)
            if undoing:
                self.on_undone()
        if run_id is not None:
            ended = self._close_run(run_id, "interrupted")
            if self.progress is None:  # the person may have started another run already
                self.ended = ended
            self.on_change()

    def _clean_all(self, run_id: int, ids: list[str]) -> None:
        units, received = self.gmail.usage.total, self.reader.received
        ended = self._go_through(ids, lambda n: self._clean(run_id, ids[n], ids[n : n + READ_AHEAD]))
        self.ended = self._close_run(run_id, ended)
        self.marks.end_run()
        self.progress = None
        self.on_change()
        log.info(
            "Run %d %s: %d API units, %.2f MB over IMAP",
            run_id,
            ended,
            self.gmail.usage.total - units,
            (self.reader.received - received) / 1e6,
        )

    def _undo_all(self, ids: list[int]) -> None:
        ended = self._go_through(ids, lambda n: self._start_undo(ids[n]))
        progress = self.progress
        left = progress.total - progress.done - progress.failed
        self.ended = RunEnded("undo", ended, progress.done, progress.failed, left, 0)
        self.progress = None
        self.on_change()
        self.on_undone()

    def _go_through(self, items: list, start: Callable[[int], None]) -> End:
        """Do each in turn, until the end, Stop, or too many problems. Returns how it ended."""
        try:
            # Something left over from before must be finished first.
            with contextlib.suppress(Failure):
                self._settled(lambda: None)
            return self._each(items, start)
        except _Stopped:
            return "stopped"
        except Cancelled, ReaderClosed, SignInExpired:
            raise
        except Exception:
            log.exception("A run stopped on an unexpected problem")
            return "problem"

    def _each(self, items: list, start: Callable[[int], None]) -> End:
        in_a_row, began = 0, time.monotonic()
        done = failed = 0
        for n in range(len(items)):
            if self._stop.is_set():
                return "stopped"
            try:
                self._settled(lambda n=n: start(n))
                done, in_a_row = done + 1, 0
            except Failure as failure:
                log.warning("An email failed: %s", failure.reason)
                failed += 1
                in_a_row = in_a_row + 1 if failure.reason in SUSPICIOUS else 0
            left = len(items) - n - 1
            each = max(QUICKEST, (time.monotonic() - began) / (n + 1))
            self._show(done=done, failed=failed, seconds_left=round(left * each))
            if in_a_row == MOST_IN_A_ROW and left:
                return "problem"
        return "finished"

    def _settled(self, start: Callable[[], None]) -> None:
        """Start on an email and see it through, whatever gets in the way. Raises Failure if it can't be done.

        After an interruption, the records say what was in progress, and that is finished instead.
        """
        tries = 0
        while True:
            try:
                with self.turns.email():
                    self._check_cancel()
                    row_id = self._unfinished()
                    if row_id is not None:
                        self._carry_on(row_id)
                    else:
                        start()
                return
            except LimitReached as limit:
                self._wait_until(limit.until, "paused")
                tries = 0
            except Paused, Throttled:
                self._wait_until(self.reader.paused_until or datetime.now(UTC), "paused")
                tries = 0
            except (NetworkError, OpenFailed, OSError, imaplib.IMAP4.abort) as error:
                log.warning("Gmail couldn't be reached during a run: %r", error)
                wait = BACKOFF[tries] if tries < len(BACKOFF) else OFFLINE_WAIT
                tries += 1
                self._wait_until(
                    datetime.now(UTC) + timedelta(seconds=wait), "offline" if tries > 3 else "working"
                )

    # Waiting

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    def _wait_until(self, when: datetime, phase: Phase) -> None:
        """Wait for a time on the clock. Stop cuts it short only if no email is half done."""
        if self.progress and phase != "working":
            self._show(phase=phase, retry_at=when)
        while (remaining := (when - datetime.now(UTC)).total_seconds()) > 0:
            if self._stop.is_set() and self._unfinished() is None:
                raise _Stopped()
            # Short steps against the wall clock, because a sleeping computer stops the waiting timer.
            self._wake.wait(min(CLOCK_CHECK, remaining))
            self._wake.clear()
            self._check_cancel()
        if self.progress and phase != "working":
            self._show(phase="working", retry_at=None)

    def _show(self, **changes) -> None:
        if self.progress:
            self.progress = replace(self.progress, **changes)
            self.on_change()

    # Cleaning one email

    def _clean(self, run_id: int, message_id: str, upcoming: list[str]) -> None:
        with Session(self.engine) as session:
            message = session.get(Message, message_id)
        info = self.gmail.info(message_id) if message else None
        if info is None or info.in_trash:
            self._forget(message_id)  # deleted in Gmail meanwhile, so there is nothing to clean
            return
        mark = secrets.token_hex(16)
        row = Cleaned(
            run_id=run_id,
            state="adding",
            mark=mark,
            message_id=message_id,
            thread_id=info.thread_id,
            labels=json.dumps(sorted(info.labels)),
            date=info.date,
            sender_name=message.sender_name,
            sender_address=message.sender_address,
            subject=message.subject,
            size=message.size,
            copy_size=0,
            files="[]",
            tried_at=datetime.now(UTC),
        )
        try:
            if "DRAFT" in info.labels:
                raise Failure("draft")
            built = self._built(message_id, mark, upcoming)
            header = message_from_bytes(built.raw)
            if not _same_date(header["Date"], info.date):
                raise Failure("date")
        except Failure as failure:
            row.state, row.reason = "failed", failure.reason
            self._save_failure(row)
            raise
        row.copy_size = len(built.raw)
        row.files = json.dumps([[r.name, r.size] for r in built.removed])
        row.message_id_header = header["Message-ID"]
        with Session(self.engine) as session:
            session.add(row)
            session.commit()
            row_id = row.id
        self._add_copy(row_id, built)
        self._carry_on(row_id)

    def _built(self, message_id: str, mark: str, upcoming: list[str] | None = None) -> Built:
        try:
            return self.kept.build(message_id, mark, upcoming)
        except Failure, NetworkError, OSError, imaplib.IMAP4.abort, Throttled, Paused, OpenFailed:
            raise
        except ReaderClosed, SignInExpired:
            raise
        except Exception:
            log.exception("An email couldn't be rebuilt")
            raise Failure("unexpected") from None

    def _carry_on(self, row_id: int) -> None:
        """Take an email from the step it reached to the end."""
        steps = {
            "adding": self._find_copy,
            "added": self._check_copy,
            "checked": self._trash_original,
            "rejected": self._reject_copy,
            "undoing": self._undo,
        }
        while step := steps.get((row := self._row(row_id)).state):
            step(row)

    def _add_copy(self, row_id: int, built: Built) -> None:
        row = self._row(row_id)
        try:
            copy_id = self.gmail.insert(built.raw, json.loads(row.labels), row.thread_id)
        except Refused as refused:
            log.warning("Gmail wouldn't take a copy: %s", refused)
            self._fail(row, "refused")
        self._update(row, state="added", copy_id=copy_id)

    def _find_copy(self, row: Cleaned) -> None:
        """It isn't known whether the copy was added, so look for it before adding it again."""
        found = self._copies(row)
        if not found:
            self._wait_until(row.tried_at + timedelta(seconds=LOOK_AGAIN), "working")
            found = self._copies(row)
        if not found:
            try:
                built = self._built(row.message_id, row.mark)
            except Failure as failure:
                self._fail(row, failure.reason)
            self._update(row, tried_at=datetime.now(UTC))
            self._add_copy(row.id, built)
            found = self._copies(row)
        if found:
            copy_id = self._row(row.id).copy_id or found[0]
            self._update(row, state="added", copy_id=copy_id)
            for extra in found:
                if extra != copy_id:
                    log.warning("Gmail had a second copy of an email; moving it to Trash")
                    self.gmail.trash(extra)

    def _copies(self, row: Cleaned) -> list[str]:
        return self.gmail.copies(row.mark, row.thread_id, row.message_id_header)

    def _check_copy(self, row: Cleaned) -> None:
        problems = []
        try:
            built = self._built(row.message_id, row.mark)
            found = self.gmail.raw(row.copy_id)
            problems = _differences(row, built, *found) if found else ["it isn't there"]
        except Refused as refused:
            problems = [str(refused)]
        except Failure as failure:  # the original can't be read any more, so nothing can be compared
            problems = [failure.reason]
        if problems:
            log.error(
                "A copy didn't match its original (%s); leaving the original alone", ", ".join(problems)
            )
            self._update(row, state="rejected", reason="check")
        else:
            self._update(row, state="checked")

    def _trash_original(self, row: Cleaned) -> None:
        still_there = self.gmail.trash(row.message_id)
        with Session(self.engine) as session:
            saved = session.get(Cleaned, row.id)
            saved.state = "cleaned" if still_there else "freed"
            saved.cleaned_at = datetime.now(UTC)
            session.execute(delete(Decision).where(Decision.message_id == row.message_id))
            session.execute(delete(Message).where(Message.id == row.message_id))
            session.commit()

    def _reject_copy(self, row: Cleaned) -> None:
        self.gmail.trash(row.copy_id)
        self._fail(row, row.reason)

    # Putting one back

    def _start_undo(self, row_id: int) -> None:
        self._update(self._row(row_id), state="undoing", reason=None)
        self._carry_on(row_id)

    def _undo(self, row: Cleaned) -> None:
        original = self.gmail.info(row.message_id)
        if original is None:
            self._update(row, state="freed")
            raise Failure("changed")
        copy = self.gmail.info(row.copy_id)
        copied = copy is not None and not copy.in_trash
        if copied:
            # The copy's labels are the latest: the person may have archived or filed it since. Written
            # down, because an interruption may come after the copy has gone.
            row.labels = json.dumps(sorted(copy.labels))
            self._update(row, labels=row.labels)
        wanted = set(json.loads(row.labels)) - FIXED_LABELS
        try:
            if original.in_trash:
                self.gmail.untrash(row.message_id)
                original = self.gmail.info(row.message_id)
            if original and (original.labels - FIXED_LABELS) != wanted:
                has = original.labels - FIXED_LABELS
                self.gmail.modify(row.message_id, add=wanted - has, remove=set(has - wanted))
                original = self.gmail.info(row.message_id)
        except Refused as refused:
            log.warning("Gmail wouldn't put an email back: %s", refused)
            original = self.gmail.info(row.message_id)
        out_of_trash = original is not None and not original.in_trash
        if not out_of_trash or original.labels - FIXED_LABELS != wanted:
            if copied and out_of_trash:
                self.gmail.trash(row.message_id)  # as it was before: the copy is the one to keep
                out_of_trash = False
            self._update(row, state="restored" if out_of_trash else "cleaned")
            raise Failure("refused")
        self.gmail.trash(row.copy_id)
        self._update(row, state="undone")

    # Trash

    def _look_in_trash(self) -> None:
        try:
            before = datetime.now(UTC) - NOT_YET
            with Session(self.engine) as session:
                waiting = session.execute(
                    select(Cleaned.id, Cleaned.message_id).where(
                        Cleaned.state == "cleaned", Cleaned.cleaned_at < before
                    )
                ).all()
            if not waiting:
                return
            trashed = self.gmail.trashed()
            changed = False
            for row_id, message_id in waiting:
                if message_id in trashed:
                    continue
                if self._jobs or self._cancel.is_set():
                    break  # the person is waiting for something else; the next scan looks again
                info = self.gmail.info(message_id)
                if info is None or not info.in_trash:
                    self._update(self._row(row_id), state="freed" if info is None else "restored")
                    changed = True
            if changed:
                self.on_change()
        except (LimitReached, NetworkError, Refused, OSError) as problem:
            log.info("Couldn't look in Trash: %r", problem)

    # Records

    def _unfinished(self) -> int | None:
        with Session(self.engine) as session:
            return session.scalar(select(Cleaned.id).where(Cleaned.state.in_(IN_PROGRESS)).limit(1))

    def _row(self, row_id: int) -> Cleaned:
        with Session(self.engine) as session:
            return session.get_one(Cleaned, row_id)

    def _update(self, row: Cleaned, **changes) -> None:
        with Session(self.engine) as session:
            saved = session.get_one(Cleaned, row.id)
            for name, value in changes.items():
                setattr(saved, name, value)
            session.commit()

    def _fail(self, row: Cleaned, reason: Reason) -> None:
        row.state, row.reason = "failed", reason
        self._save_failure(row)
        raise Failure(reason)

    def _save_failure(self, row: Cleaned) -> None:
        """The email leaves the queue, marked Failed."""
        message_id, reason = row.message_id, row.reason
        with Session(self.engine) as session:
            session.merge(row)
            session.merge(
                Decision(message_id=message_id, status="failed", marked_at=datetime.now(UTC), reason=reason)
            )
            session.commit()

    def _forget(self, message_id: str) -> None:
        with Session(self.engine) as session:
            session.execute(delete(Decision).where(Decision.message_id == message_id))
            session.execute(delete(Message).where(Message.id == message_id))
            session.commit()

    def _close_run(self, run_id: int, ended: End) -> RunEnded:
        """Write down how a run ended."""
        with Session(self.engine) as session:
            run = session.get_one(Run, run_id)
            run.finished_at, run.ended = datetime.now(UTC), ended
            counts = dict(
                session.execute(
                    select(Cleaned.state, func.count())
                    .where(Cleaned.run_id == run_id)
                    .group_by(Cleaned.state)
                ).all()
            )
            size = session.scalar(
                select(func.coalesce(func.sum(Cleaned.size - Cleaned.copy_size), 0)).where(
                    Cleaned.run_id == run_id, Cleaned.state.in_(("cleaned", "freed"))
                )
            )
            total = run.total
            session.commit()
        done = counts.get("cleaned", 0) + counts.get("freed", 0)
        left = 0 if ended == "finished" else min(total, len(self.marks.queued()))
        return RunEnded("clean", ended, done, counts.get("failed", 0), left, size)


@dataclass
class _Email:
    uid: int
    files: list[tuple[str, str, int]]  # part, name and size of each attachment in the index


class _Kept:
    """Reads the parts of emails that are kept, several emails at a time, and builds their copies."""

    def __init__(self, engine: Engine, reader: GmailReader):
        self.engine = engine
        self.reader = reader
        self._found: dict[str, tuple[Outline, dict[Section, bytes]]] = {}  # an email's contents never change

    def build(
        self,
        message_id: str,
        mark: str,
        upcoming: list[str] | None = None,
        priority: Priority = Priority.RUN,
    ) -> Built:
        email = self._found.get(message_id)
        if email is None:
            ids = [message_id, *(i for i in upcoming or [] if i != message_id)]
            found = self._read(ids, priority)
            if message_id not in found and len(ids) > 1:
                found |= self._read([message_id], priority)  # one bad email mustn't fail the others
            if message_id not in found:
                raise Failure("unreadable")
            if priority == Priority.RUN:
                self._found = found
            email = found[message_id]
        outline, parts = email
        indexed = self._emails([message_id]).get(message_id)
        files = [(a.part, a.name, a.size) for a in outline.attachments]
        if indexed is None or outline.id != message_id or files != indexed.files:
            raise Failure("changed")
        try:
            return without_attachments(outline, parts, mark)
        except CannotRebuild as cannot:
            raise Failure(cannot.reason) from None

    def _emails(self, ids: list[str]) -> dict[str, _Email]:
        with Session(self.engine) as session:
            return {
                m.id: _Email(m.uid, [(a.part, a.name, a.size) for a in m.attachments])
                for m in session.scalars(
                    select(Message).where(Message.id.in_(ids)).options(selectinload(Message.attachments))
                )
            }

    def _read(self, ids: list[str], priority: Priority) -> dict[str, tuple[Outline, dict[Section, bytes]]]:
        uids = {email.uid: message_id for message_id, email in self._emails(ids).items()}
        found = {}
        try:
            outlines = self.reader.call(priority, lambda m: m.outlines(list(uids)))
            groups: dict[frozenset[Section], list[int]] = {}
            for uid, outline in outlines.items():
                groups.setdefault(frozenset(sections(outline)), []).append(uid)
            for wanted, group in groups.items():
                parts = self.reader.call(
                    priority, lambda m, group=group, wanted=wanted: m.parts(group, list(wanted))
                )
                for uid in group:
                    if uid in uids and uid in parts:
                        found[uids[uid]] = (outlines[uid], parts[uid])
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error as error:
            log.warning("Gmail refused to read emails for a run: %r", error)
        return found


def _same_date(header: str | None, date: datetime) -> bool:
    try:
        written = parsedate_to_datetime(header)
    except TypeError, ValueError, AttributeError:
        return False
    if written.tzinfo is None:
        written = written.replace(tzinfo=UTC)
    return abs(written - date) <= SAME_DATE


def _differences(row: Cleaned, built: Built, copy: Info, raw: bytes) -> list[str]:
    """What is wrong with a copy as Gmail has it: nothing, if the original can go to Trash."""
    problems = []
    if copy.thread_id != row.thread_id:
        problems.append("conversation")
    if copy.labels != set(json.loads(row.labels)):
        problems.append("labels")
    if abs(copy.date - row.date) > SAME_DATE:
        problems.append("date")
    ours, theirs = message_from_bytes(built.raw), message_from_bytes(raw)
    names = [*HEADERS, MARKER, *(["Message-ID"] if ours["Message-ID"] else [])]  # Gmail adds a missing one
    problems += [name for name in names if ours.get_all(name) != theirs.get_all(name)]
    if _body(raw) != _body(built.raw):
        problems.append("contents")
    return problems


def _body(raw: bytes) -> bytes:
    return raw.replace(b"\r\n", b"\n").partition(b"\n\n")[2].rstrip()
