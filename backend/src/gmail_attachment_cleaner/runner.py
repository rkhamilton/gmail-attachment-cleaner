"""Running the queue: replacing each email with a copy without its attachments, or with smaller ones, and
undoing that.

The original goes to Trash only after its copy has been read back from Gmail and matches, and any files to
save are on the disk. Each step is written down before it is taken. Whatever interrupts it (a lost
connection, the app closing), the app looks at what was in progress before doing anything else, and finishes
that first.

A run ends when the app has downloaded or uploaded as much as it allows itself in a day. A new one carries on
with the rest when there is room again.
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
from itertools import accumulate
from pathlib import Path
from typing import Literal

from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.orm import Session, aliased

from . import saving
from .copies import MISPLACED, Copies, Failure, Job, NothingSmaller, differences, same_date
from .database import Cleaned, Decision, Message, Run
from .gmail import Gmail, Info, LimitReached, Refused, as_sent
from .google import NetworkError, SignInExpired
from .imap import Throttled
from .marks import Marks, Reason
from .options import DownsizeSettings, Options
from .plan import Work
from .reader import GmailReader, OpenFailed, Paused, ReaderClosed
from .rebuild import Built
from .records import note_files
from .saving import DiskProblem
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
    "kept",  # nor here: none of its photos and videos came out smaller
    "freed",  # the original is gone from Trash, so its space is free
    "undone",
    "restored",  # the person took the original out of Trash in Gmail
]
IN_PROGRESS = ("adding", "added", "checked", "rejected", "undoing")

# Failures that say something may be wrong with the app or Gmail, not with one email.
SUSPICIOUS = {"unreadable", "refused", "check", "unexpected"}
MOST_IN_A_ROW = 3  # of those, before a run stops

KEPT_IN_TRASH = timedelta(days=30)  # then Gmail deletes it for good

type RunKind = Literal["clean", "undo"]
type RunPhase = Literal["working", "paused", "hour_limit", "daily_limit", "offline"]
type End = Literal[
    "finished",
    "stopped",
    "problem",
    "interrupted",
    "daily_limit",  # the rest carry on when the app may download or upload more
    "disk_full",  # so files can't be saved
    "folder_gone",  # the folder to save files in
    "no_room",  # on this computer, for an email the app has to download
]
DISK = "disk"  # kept as the reason while the copy of an email whose files can't be saved is taken away

READ_AHEAD = 20  # emails whose text is read from Gmail in one request
LOOK_AGAIN = 60  # seconds before deciding that a copy that isn't there was never added
SET_ASIDE_FOR = 60  # seconds before asking again which conversations are snoozed or muted
LAST_STEPS = 65  # units: looking at both versions, changing the copy, and trashing the original
LATELY = 10  # seconds for which what Gmail said about an email is taken as still true
ABOUT_A_COPY = 5000  # bytes, at most, sent with a copy to say where it goes
QUICKEST = 1.5  # seconds an email takes at the most Google allows (125 units of 5,000 a minute)
BACKOFF = (1, 2, 4, 8, 16, 32)  # seconds between tries while Gmail can't be reached, then:
OFFLINE_WAIT = 60
REFUSED_WAITS = (60, 300, 900, 3600)  # seconds between tries while Gmail refuses to open the mailbox
CLOCK_CHECK = 30  # seconds between looks at the clock while waiting, so sleep and wake don't matter
BETWEEN_RUNS = timedelta(minutes=15)  # at least, before the app carries on by itself
NOT_YET = timedelta(hours=1)  # Gmail may not show yet that an original trashed this recently is in Trash
FIXED_LABELS = {"SENT", "DRAFT", "TRASH", "SPAM", "CHAT"}  # Gmail doesn't let anyone change these


@dataclass(frozen=True)
class RunProgress:
    kind: RunKind
    done: int
    failed: int
    total: int
    phase: RunPhase = "working"
    stopping: bool = False
    making_video: bool = False  # smaller, which can take minutes for one email
    seconds_left: int | None = None
    retry_at: datetime | None = None


@dataclass(frozen=True)
class RunEnded:
    """How the latest run or undo ended, until the person has seen it."""

    kind: RunKind
    ended: End
    done: int
    failed: int
    left: int  # not started
    size: int  # freed, once the originals leave Trash
    seconds: int | None = None  # how long it took, waiting included
    freed_by: datetime | None = None  # about when Gmail deletes the last of the originals
    small: int = 0  # left as they were, because their photos and videos are small already
    unshrinkable: int = 0  # or because they couldn't be made smaller
    skipped: int = 0  # not undone, because they were cleaned again since


@dataclass(frozen=True)
class CarryOn:
    """The emails that a new run cleans when the app may download or upload more."""

    at: datetime
    emails: int
    ask: bool  # the time came while the app was closed, so it waits for the person


@dataclass
class _Rest:
    """What the new run needs to know."""

    options: Options
    confirmed_at: datetime
    at: datetime
    ask: bool


class _Stopped(Exception):
    """The person pressed Stop while no email was half done in Gmail."""


class _DayOver(Exception):
    """The next email doesn't fit in what the app may still download or upload today."""

    def __init__(self, until: datetime):
        super().__init__()
        self.until = until  # when it fits


class _Moved(Exception):
    """The email is no longer at the step this was about to take."""


class CantRun(Exception):
    """There is nothing to do, or something is running already."""


CLOSING = (Cancelled, ReaderClosed, SignInExpired)
UNREACHABLE = (NetworkError, OSError, imaplib.IMAP4.abort)
WAIT_FOR = (LimitReached, Paused, Throttled, OpenFailed, *UNREACHABLE)  # tried again later
PASS_ON = (Failure, DiskProblem, _Moved, _Stopped, *CLOSING, *WAIT_FOR)  # else it's one email's problem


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
        self.copies = Copies(
            engine, reader, gmail, self._check_stop, lambda making: self._show(making_video=making)
        )
        self.progress: RunProgress | None = None
        self.ended: RunEnded | None = None
        self._jobs: deque[Callable[[], None]] = deque()
        self._fits_at = datetime.now(UTC)  # when the email that ended a run at the day's limit fits
        self._condition = threading.Condition()
        self._cancel = threading.Event()  # the app is closing
        self._stop = threading.Event()  # the person pressed Stop
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen: dict[str, tuple[float, Info]] = {}  # what Gmail said lately, and when
        self._set_aside: tuple[float, set[str]] = (0.0, set())  # snoozed or muted conversations, and when
        self._waited = 0.0  # seconds the current run has spent waiting for Google or the network
        self._rest: _Rest | None = None  # what carries on in a new run

    # What the person can do

    def open(self) -> None:
        """Finish the email that was in progress when the app last closed, and nothing more."""
        with Session(self.engine) as session:
            run_id = session.scalar(select(Run.id).where(Run.finished_at.is_(None)).order_by(Run.id).limit(1))
            rest = session.scalar(
                select(Run).where(Run.carry_on_at.is_not(None)).order_by(Run.id.desc()).limit(1)
            )
        if rest:
            late = datetime.now(UTC) >= rest.carry_on_at
            self._rest = _Rest(_options(rest), rest.confirmed_at, rest.carry_on_at, ask=late)
            self._wake_thread()
        row_id = self._unfinished()
        if row_id is not None:
            # Shown like a run of one, because it may have to wait for Google or the network.
            self._begin("undo" if self._row(row_id).state == "undoing" else "clean", 1)
        if run_id is not None or row_id is not None:
            self._add_job(lambda: self._pick_up(run_id))

    def run(self) -> None:
        """Clean every email queued now. Raises DiskProblem if there is no room to save their files."""
        self._start_run(self.marks.options.get(), datetime.now(UTC))

    def _start_run(self, options: Options, confirmed_at: datetime) -> None:
        with self._condition:
            if self.progress or self._cancel.is_set():
                raise CantRun()
            work = self.marks.start_run(options, confirmed_at)
            try:
                if not work:
                    raise CantRun()
                if options.save:
                    saving.check_room(options, sum(w.size for w in work))
                with Session(self.engine) as session:
                    self._settle_rest(session)
                    run = Run(
                        started_at=datetime.now(UTC),
                        total=len(work),
                        options=options.model_dump_json(),
                        confirmed_at=confirmed_at,
                    )
                    session.add(run)
                    session.commit()
                    run_id = run.id
            except BaseException:
                self.marks.end_run()
                raise
            self._begin("clean", len(work), sum(w.seconds for w in work))
        self._add_job(lambda: self._clean_all(run_id, options, work))
        self.on_change()

    @property
    def carry_on(self) -> CarryOn | None:
        """The emails waiting for a new run, if any are still in the queue as they were confirmed."""
        rest = self._rest
        if rest is None:
            return None
        emails = len(self.marks.queued(rest.options, rest.confirmed_at))
        return CarryOn(rest.at, emails, rest.ask) if emails else None

    def carry_on_now(self) -> None:
        """The person agreed to carry on, after the time for it passed while the app was closed."""
        rest = self._rest
        if rest is None:
            raise CantRun()
        self._start_run(rest.options, rest.confirmed_at)

    def dont_carry_on(self) -> None:
        """The emails stay in the queue, for when the person next presses Clean."""
        with self._condition, Session(self.engine) as session:
            self._settle_rest(session)
            session.commit()
        self.on_change()

    def _settle_rest(self, session: Session) -> None:
        self._rest = None
        session.execute(update(Run).where(Run.carry_on_at.is_not(None)).values(carry_on_at=None))

    def undo(self, run_id: int | None = None, cleaned_id: int | None = None) -> None:
        """Put back one cleaned email, or all of a run's. One that was cleaned again since is undone latest
        first, or its original would come back beside its newest copy."""
        which = Cleaned.run_id == run_id if run_id is not None else Cleaned.id == cleaned_id
        with self._condition:
            if self.progress or self._cancel.is_set():
                raise CantRun()
            with Session(self.engine) as session:
                found = session.execute(
                    select(Cleaned.id, changed_since()).where(which, Cleaned.state == "cleaned")
                ).all()
            ids = [row_id for row_id, changed in found if not changed]
            if not ids:
                raise CantRun()
            self._begin("undo", len(ids))
        self._add_job(lambda: self._undo_all(ids, skipped=len(found) - len(ids)))
        self.on_change()

    def stop_run(self) -> None:
        """Stop after the email in progress, or at once if only its video is being made. The rest stay."""
        with self._condition:
            if not self.progress:
                return
            self.progress = replace(self.progress, stopping=True)
            self._stop.set()
            self._wake.set()
        self.on_change()

    def seen(self) -> None:
        self.ended = None
        self.on_change()

    def result(self, message_id: str) -> str:
        """What an email will say once its files are removed. Changes nothing in Gmail."""
        return self.copies.says(message_id)

    def look_in_trash(self) -> None:
        """Find out which originals have left Trash, if any are waiting there."""
        with Session(self.engine) as session:
            waiting = session.scalar(select(Cleaned.id).where(Cleaned.state == "cleaned").limit(1))
        if waiting:
            self._add_job(self._look_in_trash)

    def release(self) -> bool:
        """Before closing: False if a run or an undo is working. Otherwise, none can start any more.

        One that is only waiting, maybe for hours, ends here. Its email is finished at the next opening.
        """
        with self._condition:
            if self.progress and self.progress.phase == "working":
                return False
            self._cancel.set()
            return True

    def close(self) -> None:
        self._cancel.set()
        self._wake.set()
        with self._condition:
            self._condition.notify_all()
        if self._thread:
            self._thread.join(timeout=150)

    # The background thread

    def _add_job(self, job: Callable[[], None]) -> None:
        with self._condition:
            self._jobs.append(job)
            self._wake_thread()

    def _wake_thread(self) -> None:
        with self._condition:
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, name="run", daemon=True)
                self._thread.start()
            self._condition.notify_all()

    def _work(self) -> None:
        while True:
            with self._condition:
                while not self._jobs and not self._cancel.is_set() and (wait := self._until_rest()) != 0:
                    self._condition.wait(wait)
                if self._cancel.is_set():
                    return
                job = self._jobs.popleft() if self._jobs else self._start_rest
            try:
                job()
            except Cancelled, ReaderClosed:
                return
            except SignInExpired:
                log.info("Google no longer accepts the sign-in")
                self.on_sign_in_expired()
                return
            except Exception:
                log.exception("Unexpected problem outside a run, or while ending one")
                if progress := self.progress:  # or nothing else could ever start, nor the account be left
                    self.marks.end_run()
                    done, failed = progress.done, progress.failed
                    left = progress.total - done - failed
                    self._finish(RunEnded(progress.kind, "problem", done, failed, left, 0))

    def _until_rest(self) -> float | None:
        """Seconds until the rest of an earlier run carry on, at most CLOCK_CHECK, or None if none do."""
        if self._rest is None or self._rest.ask or self.progress:
            return None
        return min(CLOCK_CHECK, max(0.0, (self._rest.at - datetime.now(UTC)).total_seconds()))

    def _start_rest(self) -> None:
        try:
            self.carry_on_now()
        except CantRun:
            # The person took them all out of the queue, unless the account is closing.
            if self.progress is None and not self._cancel.is_set():
                self.dont_carry_on()
        except DiskProblem as problem:
            left = self.carry_on.emails if self.carry_on else 0
            self.dont_carry_on()
            self._finish(RunEnded("clean", problem.why, 0, 0, left, 0))

    def _begin(self, kind: RunKind, total: int, seconds: float | None = None) -> None:
        self._stop.clear()
        self._waited = 0.0
        self._set_aside = (0.0, set())  # the person may have just unsnoozed one to clean it
        self.ended = None
        self.progress = RunProgress(kind, 0, 0, total, seconds_left=round(seconds or total * QUICKEST))

    def _finish(self, ended: RunEnded | None) -> None:
        with self._condition:
            self.progress = None
            self.ended = ended
        self.on_change()

    def _pick_up(self, run_id: int | None) -> None:
        row_id = self._unfinished()
        if row_id is not None:
            log.info("Finishing the email that was in progress when the app closed")
            undoing = self._row(row_id).state == "undoing"
            try:
                self._settled(lambda: None)
            except Failure:
                pass
            except CLOSING:
                raise
            except Exception:
                log.exception("Couldn't finish the email that was in progress")
        if self._unfinished() is None:
            self.copies.clear()
        ended = self._close_run(run_id, "interrupted") if run_id is not None else None
        if row_id is not None:
            self._finish(ended)
            if undoing:
                self.on_undone()
        elif self.progress is None:  # the person may have started another run already
            self._finish(ended)

    def _clean_all(self, run_id: int, options: Options, work: list[Work]) -> None:
        units, received = self.gmail.usage.total, self.reader.received

        def clean(n: int) -> None:
            upcoming = [w.id for w in work[n : n + READ_AHEAD] if not w.whole]
            self._clean(run_id, options, work[n], upcoming)

        ended = self._go_through([w.seconds for w in work], clean)
        if ended == "daily_limit":
            self._carry_on_later(run_id, options)
        result = self._close_run(run_id, ended)
        self.marks.end_run()
        self._finish(result)
        log.info(
            "Run %d %s: %d API units, %.2f MB over IMAP",
            run_id,
            ended,
            self.gmail.usage.total - units,
            (self.reader.received - received) / 1e6,
        )

    def _carry_on_later(self, run_id: int, options: Options) -> None:
        """Write down when the app may do the rest, or as much of it as fits in a day."""
        with Session(self.engine) as session:
            run = session.get_one(Run, run_id)
            left = self.marks.queued(options, run.confirmed_at)
            expected = self.gmail.allowance_at(sum(w.download for w in left), sum(w.upload for w in left))
            # What stopped the run may be larger than expected. And whatever the reason, runs must never
            # start each other over and over.
            at = max(expected, self._fits_at, datetime.now(UTC) + BETWEEN_RUNS)
            run.carry_on_at = at
            self._rest = _Rest(options, run.confirmed_at, at, ask=False)
            session.commit()

    def _undo_all(self, ids: list[int], skipped: int) -> None:
        began = datetime.now(UTC)
        ended = self._go_through([QUICKEST] * len(ids), lambda n: self._start_undo(ids[n]))
        progress = self.progress
        left = progress.total - progress.done - progress.failed
        self._finish(
            RunEnded("undo", ended, progress.done, progress.failed, left, 0, _seconds(began), skipped=skipped)
        )
        self.on_undone()

    def _go_through(self, expected: list[float], start: Callable[[int], None]) -> End:
        """Do each in turn, until the end, Stop, or something that ends a run. Returns how it ended.

        `expected` is about how many seconds each takes.
        """
        try:
            # Something left over from before must be finished first.
            with contextlib.suppress(Failure):
                self._settled(lambda: None)
            return self._each(expected, start)
        except _Stopped:
            return "stopped"
        except _DayOver as over:
            self._fits_at = over.until
            return "daily_limit"
        except DiskProblem as problem:
            return problem.why
        except CLOSING:
            raise
        except Exception:
            log.exception("A run stopped on an unexpected problem")
            return "problem"

    def _each(self, expected: list[float], start: Callable[[int], None]) -> End:
        self._waited = 0.0
        in_a_row, began = 0, time.monotonic()
        done = failed = 0
        by_then = list(accumulate(expected))
        for n in range(len(expected)):
            if self._stop.is_set():
                return "stopped"
            try:
                self._settled(lambda n=n: start(n))
                done, in_a_row = done + 1, 0
            except Failure as failure:
                log.warning("An email failed: %s", failure.reason)
                failed += 1
                in_a_row = in_a_row + 1 if failure.reason in SUSPICIOUS else 0
            self.copies.clear()
            left = len(expected) - n - 1
            slower = max(1.0, (time.monotonic() - began - self._waited) / by_then[n])
            self._show(done=done, failed=failed, seconds_left=round((by_then[-1] - by_then[n]) * slower))
            if in_a_row == MOST_IN_A_ROW and left:
                return "problem"
        return "finished"

    def _settled(self, start: Callable[[], None]) -> None:
        """Start on an email and see it through, whatever gets in the way. Raises Failure if it can't be done.

        After an interruption, the records say what was in progress, and that is finished instead.
        """
        tries = refusals = 0
        while True:
            self._seen.clear()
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
                if limit.limit == "day" and self._unfinished() is None:
                    raise _DayOver(limit.until) from None
                phase = {"google": "paused", "hour": "hour_limit", "day": "daily_limit"}[limit.limit]
                self._wait_until(limit.until, phase)
                tries = 0
            except Paused, Throttled:
                self._wait_until(self.reader.paused_until or datetime.now(UTC), "paused")
                tries = 0
            except OpenFailed as error:
                # Signing in again and again could look like an attack to Google.
                log.warning("Gmail refused to open the mailbox during a run: %r", error)
                wait = REFUSED_WAITS[min(refusals, len(REFUSED_WAITS) - 1)]
                refusals += 1
                self._wait_until(datetime.now(UTC) + timedelta(seconds=wait), "offline")
            except UNREACHABLE as error:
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

    def _check_stop(self) -> None:
        """End what is going on if the app is closing, or on Stop unless an email is half done."""
        self._check_cancel()
        if self._stop.is_set() and self._unfinished() is None:
            raise _Stopped()

    def _wait_until(self, when: datetime, phase: RunPhase) -> None:
        """Wait for a time on the clock. Stop cuts it short only if no email is half done."""
        if phase != "working":
            self._show(phase=phase, retry_at=when)
        began = time.monotonic()
        try:
            while (remaining := (when - datetime.now(UTC)).total_seconds()) > 0:
                self._check_stop()
                # Short steps against the wall clock, because a sleeping computer stops the waiting timer.
                self._wake.wait(min(CLOCK_CHECK, remaining))
                self._wake.clear()
                self._check_cancel()
        finally:
            self._waited += time.monotonic() - began
        if phase != "working":
            self._show(phase="working", retry_at=None)

    def _show(self, **changes) -> None:
        with self._condition:
            if not self.progress:
                return
            self.progress = replace(self.progress, **changes)
        self.on_change()

    # Cleaning one email

    def _clean(self, run_id: int, options: Options, work: Work, upcoming: list[str]) -> None:
        message_id = work.id
        with Session(self.engine) as session:
            message = session.get(Message, message_id)
        if message is None:
            self._forget(message_id)
            return
        row = Cleaned(
            run_id=run_id,
            state="adding",
            mark=secrets.token_hex(16),
            message_id=message_id,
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
        job = _job(row, options)
        # Started only if all of it fits, so that no email is left half done until the next day.
        there = as_sent(work.size) if work.whole and self.copies.has(message_id) else 0
        self.gmail.check_allowance(work.download - there, work.upload)
        try:
            info = self._look(message_id)
            if info is None or info.in_trash:
                self._forget(message_id)  # deleted in Gmail meanwhile, so there is nothing to clean
                return
            if self._is_set_aside(info.thread_id):
                raise Failure("snoozed")
            built = self._prepare(row, job, info, upcoming)
            # Pictures may come out bigger than expected. What was downloaded is kept for the next day.
            self.gmail.check_allowance(as_sent(len(built.raw)), len(built.raw) + ABOUT_A_COPY)
        except NothingSmaller as nothing:
            self._save_undone(row, "kept", nothing.reason)
            return
        except Failure as failure:
            self._save_undone(row, "failed", failure.reason)
            raise
        except PASS_ON:
            raise
        except Exception as error:
            log.exception("An email couldn't be prepared")
            reason = _reason(error)
            self._save_undone(row, "failed", reason)
            raise Failure(reason) from None
        with Session(self.engine) as session:
            session.add(row)
            note_files(session, message_id)
            session.commit()
            row_id = row.id
        self._carry_on(row_id, first=lambda row: self._add_copy(row, built))

    def _prepare(self, row: Cleaned, job: Job, info: Info, upcoming: list[str]) -> Built:
        """Build the copy, save the files, and fill in what the record needs to add and find the copy."""
        if "DRAFT" in info.labels:
            raise Failure("draft")
        built = self.copies.build(job, upcoming)
        header = message_from_bytes(built.raw)
        if not same_date(header["Date"], info.date):
            raise Failure("date")
        row.thread_id, row.date = info.thread_id, info.date
        # The copy is added as read, because phones show a notification for a new unread email. Being unread
        # then counts as a change to the original since, which the copy is given before the original goes.
        row.labels = json.dumps(sorted(info.labels - {"UNREAD"}))
        row.copy_size = len(built.raw)
        row.files = json.dumps(
            [[f.name, f.size] if f.new_size is None else [f.name, f.size, f.new_size] for f in built.files]
        )
        # Text even if it has characters it shouldn't.
        row.message_id_header = str(header["Message-ID"]) if header["Message-ID"] else None
        if job.options.save:
            row.saved = self._save_files(row, job)
        return built

    def _job(self, row: Cleaned) -> Job:
        with Session(self.engine) as session:
            return _job(row, _options(session.get_one(Run, row.run_id)))

    def _save_files(self, row: Cleaned, job: Job) -> str:
        """Save what the copy won't have, or will have smaller. Returns the record of where it went."""
        sender, sent = row.sender_name or row.sender_address, "SENT" in json.loads(row.labels)
        saved = []
        for file in self.copies.originals(job):
            path = saving.save(job.options, sender, sent, row.date, file.name, file.data)
            saved.append([file.part, str(path), len(file.data)])
        return json.dumps(saved)

    def _carry_on(self, row_id: int, first: Callable[[Cleaned], None] | None = None) -> None:
        """Take an email from the step it reached to the end. Raises Failure if it wasn't cleaned."""
        steps = {
            "adding": self._find_copy,
            "added": self._check_copy,
            "checked": self._trash_original,
            "rejected": self._reject_copy,
            "undoing": self._undo,
        }
        while (row := self._row(row_id)).state in steps:
            step, first = first or steps[row.state], None
            try:
                step(row)
            except _Moved:
                log.warning("An email had moved on from the step the app was taking")
            except (Failure, NothingSmaller) as failure:
                row = self._row(row_id)
                if row.state not in IN_PROGRESS:
                    raise
                self._give_up(row, failure.reason)
            except PASS_ON:
                raise
            except Exception as error:
                log.exception("A step failed with an email %s", row.state)
                self._give_up(self._row(row_id), _reason(error))

    def _give_up(self, row: Cleaned, reason: Reason) -> None:
        """Bring an email whose step can't be done to a safe end, so that it never holds up the others."""
        match row.state:
            case "adding":
                # Its copy may be there all the same, and mustn't be left beside the original.
                found = []
                with contextlib.suppress(Refused):
                    found = self._copies_in_gmail(row)
                    for extra in found[1:]:
                        self.gmail.trash(extra)
                if found:
                    self._advance(row, "rejected", copy_id=found[0], reason=reason)
                else:
                    self._fail(row, reason)
            case "rejected":
                self._fail(row, reason)
            case "added" | "checked":
                self._advance(row, "rejected", reason=reason)
            case "undoing":
                self._advance(row, "cleaned")
                raise Failure(reason)

    def _look(self, message_id: str) -> Info | None:
        """An email as Gmail has it now, or had it a few seconds ago."""
        when, info = self._seen.get(message_id, (0.0, None))
        if info and 0 <= time.time() - when < LATELY:
            return info
        info = self.gmail.info(message_id)
        if info:
            self._seen[message_id] = (time.time(), info)
        return info

    def _is_set_aside(self, thread_id: str) -> bool:
        """Whether the person snoozed or muted it. Replacing it would lose that, and a snoozed email would
        never come back to their Inbox."""
        when, threads = self._set_aside
        if not 0 <= time.time() - when < SET_ASIDE_FOR:
            threads = self.gmail.set_aside()
            self._set_aside = (time.time(), threads)
        return thread_id in threads

    def _add_copy(self, row: Cleaned, built: Built) -> None:
        copy_id = self.gmail.insert(built.raw, json.loads(row.labels), row.thread_id)
        self._advance(row, "added", copy_id=copy_id)

    def _find_copy(self, row: Cleaned) -> None:
        """It isn't known whether the copy was added, so look for it before adding it again."""
        found = self._copies_in_gmail(row)
        if not found:
            # A minute from now, not from when it was added: that try may itself have taken minutes.
            self._wait_until(datetime.now(UTC) + timedelta(seconds=LOOK_AGAIN), "working")
            found = self._copies_in_gmail(row)
        if not found:
            if not _outside_trash(self.gmail.info(row.message_id)):
                self._fail(row, "deleted")  # by the person, so there is nothing to add a copy of
            try:
                built = self.copies.build(self._job(row))
            except (Failure, NothingSmaller) as failure:
                self._fail(row, failure.reason)
            added = self.gmail.insert(built.raw, json.loads(row.labels), row.thread_id)
            found = [added, *(i for i in self._copies_in_gmail(row) if i != added)]
        # Before moving on, because only this step looks for more than one.
        for extra in found[1:]:
            log.warning("Gmail had a second copy of an email; moving it to Trash")
            self.gmail.trash(extra)
        self._advance(row, "added", copy_id=found[0])

    def _copies_in_gmail(self, row: Cleaned) -> list[str]:
        return self.gmail.copies(row.mark, row.thread_id, row.message_id_header, row.date)

    def _check_copy(self, row: Cleaned) -> None:
        found = self.gmail.raw(row.copy_id, row.copy_size)
        if not found or found[0].in_trash:
            self._advance(row, "rejected", reason="deleted")
            return
        self._seen[row.copy_id] = (time.time(), found[0])
        try:
            problems = differences(row, self.copies.build(self._job(row)), *found)
        except (
            Failure,
            NothingSmaller,
        ) as failure:  # the original can't be read any more, so nothing can be compared
            problems = [failure.reason]
        if problems:
            log.error("A copy didn't match its original: %s", ", ".join(problems))
            again = problems == [MISPLACED] and row.reason is None  # one more try, and only one
            self._advance(row, "rejected", reason=MISPLACED if again else "check")
        else:
            self._advance(row, "checked")

    # Before either version goes to Trash, the app makes sure the other is outside it. The app may have been
    # closed or paused for hours since the last step, and the person may have deleted one of the two.

    def _trash_original(self, row: Cleaned) -> None:
        if self._is_set_aside(row.thread_id):  # while the app was closed, or just now
            self._advance(row, "rejected", reason="snoozed")
            return
        if row.saved and not all(saving.is_there(Path(p), size) for _, p, size in json.loads(row.saved)):
            try:
                row.saved = self._save_files(row, self._job(row))
            except DiskProblem:
                self._advance(row, "rejected", reason=DISK)
                return
            self._advance(row, "checked", saved=row.saved)
        # From here to the original going to Trash, nothing may wait: the person could delete the copy.
        self.gmail.wait_for_room(LAST_STEPS)
        if not _outside_trash(self._look(row.copy_id)):
            self._advance(row, "rejected", reason="deleted")
            return
        original = self._look(row.message_id)
        if _outside_trash(original):
            before = set(json.loads(row.labels))
            added, removed = original.labels - before - FIXED_LABELS, before - original.labels - FIXED_LABELS
            if added or removed:  # it is unread, or the person filed it meanwhile
                labels = self.gmail.modify(row.copy_id, add=set(added), remove=set(removed))
                if labels is None or "TRASH" in labels:
                    self._advance(row, "rejected", reason="deleted")
                    return
                row.labels = json.dumps(sorted(original.labels))
                self._advance(row, "checked", labels=row.labels)
            in_trash = self.gmail.trash(row.message_id)
        else:
            in_trash = original is not None
        self._record_cleaned(row, in_trash)

    def _reject_copy(self, row: Cleaned) -> None:
        copy_there = _outside_trash(self.gmail.info(row.copy_id))
        original = self.gmail.info(row.message_id)
        if not _outside_trash(original):
            if not copy_there:
                self._fail(row, "deleted")  # both, by the person
            # The person deleted the original, so the copy is the one to keep.
            unsure = "check" if row.reason == "check" else None
            self._record_cleaned(row, in_trash=original is not None, reason=unsure)
            return
        if copy_there:
            self.gmail.trash(row.copy_id)
        if row.reason == DISK:
            # Nothing is wrong with the email, so it stays in the queue, and the run ends.
            with Session(self.engine) as session:
                session.execute(delete(Cleaned).where(Cleaned.id == row.id))
                session.commit()
            saving.check_room(self._job(row).options, row.size)
            raise DiskProblem("folder_gone")
        if row.reason == MISPLACED:
            try:
                mark = secrets.token_hex(16)
                built = self.copies.build(replace(self._job(row), mark=mark))
            except (Failure, NothingSmaller) as failure:
                self._fail(row, failure.reason)
            # Marked "check" from here on, so that a second misplaced copy is a failure. Its own mark tells
            # the new copy from the old one.
            self._advance(row, "adding", mark=mark, copy_id=None, reason="check")
            self._add_copy(self._row(row.id), built)
            return
        self._fail(row, row.reason or "check")

    def _record_cleaned(self, row: Cleaned, in_trash: bool, reason: Reason | None = None) -> None:
        with Session(self.engine) as session:
            state = "cleaned" if in_trash else "freed"
            self._change(session, row, state=state, reason=reason, cleaned_at=datetime.now(UTC))
            session.execute(delete(Decision).where(Decision.message_id == row.message_id))
            session.execute(delete(Message).where(Message.id == row.message_id))
            if row.action == "downsize":
                # The copy still has files, so the next scan finds it, but it has been decided on.
                session.merge(_decision(row.copy_id, "keep"))
            session.commit()

    # Putting one back

    def _start_undo(self, row_id: int) -> None:
        self._advance(self._row(row_id), "undoing")
        self._carry_on(row_id)

    def _undo(self, row: Cleaned) -> None:
        original = self.gmail.info(row.message_id)
        if original is None:
            self._advance(row, "freed")
            raise Failure("changed")
        copy = self.gmail.info(row.copy_id)
        copied = copy is not None and not copy.in_trash
        if copied:
            labels = set(copy.labels)
            if self._is_set_aside(copy.thread_id):
                if original.in_trash:
                    self._advance(row, "cleaned")
                    raise Failure("snoozed")
                labels.add("INBOX")  # it's half done, so finish, and bring it back now rather than never
            # The copy's labels are the latest: the person may have archived or filed it since. Written
            # down, because an interruption may come after the copy has gone.
            row.labels = json.dumps(sorted(labels))
            self._advance(row, "undoing", labels=row.labels)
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
                out_of_trash = not self._trash_again(row)
            self._advance(row, "restored" if out_of_trash else "cleaned")
            raise Failure("refused")
        if copied:
            try:
                self.gmail.trash(row.copy_id)
            except Refused:
                if self._trash_again(row):
                    raise
        with Session(self.engine) as session:
            self._change(session, row, state="undone")
            session.execute(delete(Decision).where(Decision.message_id == row.copy_id))
            session.commit()

    def _trash_again(self, row: Cleaned) -> bool:
        """After an undo that failed, move the original back to Trash, rather than leave two of the email.
        False if the person has deleted the copy since the undo began, so the original is the one to keep."""
        if not _outside_trash(self.gmail.info(row.copy_id)):
            return False
        self.gmail.trash(row.message_id)
        return True

    # Trash

    def _look_in_trash(self) -> None:
        try:
            with Session(self.engine) as session:
                waiting = session.execute(
                    select(Cleaned.id, Cleaned.message_id, Cleaned.cleaned_at).where(
                        Cleaned.state == "cleaned"
                    )
                ).all()
            if not waiting:
                return
            trashed = self.gmail.trashed()
            changed = False
            settled = datetime.now(UTC) - NOT_YET
            for row_id, message_id, cleaned_at in waiting:
                if message_id in trashed:
                    continue
                if self._jobs or self._cancel.is_set():
                    break  # the person is waiting for something else; the next scan looks again
                info = self.gmail.info(message_id)
                if info is None:
                    self._advance(self._row(row_id), "freed")
                    changed = True
                elif not info.in_trash and cleaned_at < settled:
                    self._advance(self._row(row_id), "restored")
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

    def _change(self, session: Session, row: Cleaned, **changes) -> None:
        """Change a record, only if it's still at the step this was based on."""
        done = session.execute(
            update(Cleaned).where(Cleaned.id == row.id, Cleaned.state == row.state).values(**changes)
        )
        if done.rowcount != 1:
            raise _Moved()

    def _advance(self, row: Cleaned, state: State, **changes) -> None:
        with Session(self.engine) as session:
            self._change(session, row, state=state, **changes)
            session.commit()

    def _fail(self, row: Cleaned, reason: Reason) -> None:
        """The email leaves the queue, marked Failed."""
        with Session(self.engine) as session:
            self._change(session, row, state="failed", reason=reason)
            session.merge(_decision(row.message_id, "failed", reason))
            session.commit()
        raise Failure(reason)

    def _save_undone(self, row: Cleaned, state: Literal["failed", "kept"], reason: Reason) -> None:
        """Record an email that has no record yet and leaves the queue as it was."""
        row.state, row.reason = state, reason
        message_id = row.message_id
        with Session(self.engine) as session:
            session.add(row)
            session.merge(_decision(message_id, "keep" if state == "kept" else "failed", reason))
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
            last = session.scalar(
                select(func.max(Cleaned.cleaned_at)).where(
                    Cleaned.run_id == run_id, Cleaned.state == "cleaned"
                )
            )
            kept = dict(
                session.execute(
                    select(Cleaned.reason, func.count())
                    .where(Cleaned.run_id == run_id, Cleaned.state == "kept")
                    .group_by(Cleaned.reason)
                ).all()
            )
            total = run.total
            took = _seconds(run.started_at) if ended != "interrupted" else None
            session.commit()
        done = counts.get("cleaned", 0) + counts.get("freed", 0)
        left = 0 if ended == "finished" else min(total, len(self.marks.queued()))
        return RunEnded(
            "clean",
            ended,
            done,
            counts.get("failed", 0),
            left,
            size,
            took,
            last and last + KEPT_IN_TRASH,
            small=kept.get("small", 0),
            unshrinkable=kept.get("unshrinkable", 0),
        )


def _seconds(began: datetime) -> int:
    return max(1, round((datetime.now(UTC) - began).total_seconds()))


def _decision(message_id: str, status: Literal["keep", "failed"], reason: Reason | None = None) -> Decision:
    return Decision(
        message_id=message_id, status=status, marked_at=datetime.now(UTC), reason=reason, settings=None
    )


def _options(run: Run) -> Options:
    return Options.model_validate_json(run.options) if run.options else Options()


def _job(row: Cleaned, options: Options) -> Job:
    # Going by the action, so that an email to downsize is never taken for one whose files are removed.
    downsize = DownsizeSettings.model_validate_json(row.settings) if row.action == "downsize" else None
    return Job(row.message_id, row.mark, downsize, options)


def changed_since():
    """Whether an email's copy was itself cleaned later, which has to be undone first."""
    later = aliased(Cleaned)
    return (
        select(later.id)
        .where(later.message_id == Cleaned.copy_id, later.state.in_(("cleaned", "freed", *IN_PROGRESS)))
        .exists()
    )


def _reason(error: Exception) -> Reason:
    return "refused" if isinstance(error, Refused) else "unexpected"


def _outside_trash(info: Info | None) -> bool:
    return info is not None and not info.in_trash
