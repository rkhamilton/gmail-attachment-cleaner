"""Running the queue: which email is next, and when to wait, stop, or try again.

cleaner.py has the steps that replace one email with a copy, or undo that. Whatever interrupts them (a lost
connection, the app closing), the app looks at what was in progress before doing anything else, and finishes
that first.

A run ends when the app has downloaded or uploaded as much as it allows itself in a day. A new one carries on
with the rest when there is room again.
"""

import contextlib
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from itertools import accumulate
from typing import Literal

from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from . import plan, saving
from .cleaner import CLOSING, UNREACHABLE, Cleaner, NotListed, Stopped
from .cleanings import KEPT_IN_TRASH, UNDOING, Cleanings, changed_since, options_of
from .copies import Copies, Failure
from .database import Cleaned, Run
from .gmail import Gmail, LimitReached
from .google import Intercepted, SignInExpired
from .imap import Throttled
from .marks import FAULTS, Marks, outcome
from .options import Options
from .plan import Work
from .reader import GmailReader, OpenFailed, Paused, ReaderClosed
from .saving import DiskProblem
from .scan import Cancelled, Turns

log = logging.getLogger(__name__)

MOST_IN_A_ROW = 3  # emails that fail for one of the FAULTS, before a run stops

type RunKind = Literal["clean", "undo"]
type RunPhase = Literal["working", "paused", "hour_limit", "daily_limit", "offline", "intercepted"]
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

READ_AHEAD = 20  # emails whose text is read from Gmail in one request
QUICKEST = 1.5  # seconds an email takes at the most Google allows (125 units of 5,000 a minute)
BACKOFF = (1, 2, 4, 8, 16, 32)  # seconds between tries while Gmail can't be reached, then:
OFFLINE_WAIT = 60
REFUSED_WAITS = (60, 300, 900, 3600)  # seconds between tries while Gmail refuses to open the mailbox
CLOCK_CHECK = 30  # seconds between looks at the clock while waiting, so sleep and wake don't matter
BETWEEN_RUNS = timedelta(minutes=15)  # at least, before the app carries on by itself


@dataclass(frozen=True)
class RunProgress:
    kind: RunKind
    done: int
    failed: int
    total: int
    skipped: int = 0  # by a clean, on purpose: see marks.outcome
    phase: RunPhase = "working"
    stopping: bool = False
    making_video: bool = False  # smaller, which can take minutes for one email
    seconds_left: int | None = None
    days_left: int | None = None  # if the rest don't fit in what the app may still transfer today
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
    skipped: int = 0  # left as they were on purpose, or not undone, because they were cleaned again since


@dataclass(frozen=True)
class CarryOn:
    """The emails that a new run cleans when the app may download or upload more, or the person agrees."""

    at: datetime
    emails: int
    ask: bool  # closing the app cut the run short, or the time came while it was closed: wait for the person


@dataclass
class _Rest:
    """What the new run needs to know."""

    options: Options
    confirmed_at: datetime
    at: datetime
    ask: bool


class _DayOver(Exception):
    """The next email doesn't fit in what the app may still download or upload today."""

    def __init__(self, until: datetime):
        super().__init__()
        self.until = until  # when it fits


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
        self.copies = Copies(
            engine, reader, gmail, self._check_stop, lambda making: self._show(making_video=making)
        )
        self.cleanings = Cleanings(engine)
        self.cleaner = Cleaner(
            gmail, self.copies, self.cleanings, lambda when: self._wait_until(when, "working")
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
            self._rest = _Rest(options_of(rest), rest.confirmed_at, rest.carry_on_at, ask=late)
            self._wake_thread()
        row_id = self.cleanings.unfinished()
        if row_id is not None:
            row = self.cleanings.row(row_id)
            self.marks.running = {row.message_id}  # too late to change what becomes of it
            # Shown like a run of one, because it may have to wait for Google or the network.
            self._begin("undo" if row.state in UNDOING else "clean", 1)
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
            self._begin("clean", len(work))
            self.progress = replace(self.progress, **self._time_left(work))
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
        """The person agreed to carry on with what was left when the app was closed."""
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

    def limits_changed(self) -> None:
        """Carry on sooner or later than planned, to suit the daily limits that the person just chose."""
        with self._condition:
            rest = self._rest
            if rest is None or rest.ask:
                return
            at = self._room_at(rest.options, rest.confirmed_at)
            with Session(self.engine) as session:
                session.execute(update(Run).where(Run.carry_on_at.is_not(None)).values(carry_on_at=at))
                session.commit()
            self._rest = replace(rest, at=at)
            self._condition.notify_all()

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
                    done, failed, skipped = progress.done, progress.failed, progress.skipped
                    left = progress.total - done - failed - skipped
                    self._finish(RunEnded(progress.kind, "problem", done, failed, left, 0, skipped=skipped))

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

    def _look_in_trash(self) -> None:
        if self.cleaner.look_in_trash(busy=lambda: bool(self._jobs) or self._cancel.is_set()):
            self.on_change()

    # A run, or an undo

    def _time_left(self, rest: list[Work], working: float | None = None) -> dict[str, int | None]:
        """How long the rest of a run takes, for RunProgress. `working` is as in plan.seconds."""
        download, upload = sum(w.download for w in rest), sum(w.upload for w in rest)
        days = None
        if not self.gmail.fits_today(download, upload):
            days = max(2, plan.days(rest, self.gmail.limits()))
        seconds = plan.seconds(rest, working, self.gmail.downloaded_in_last_hour())
        return {"seconds_left": seconds, "days_left": days}

    def _begin(self, kind: RunKind, total: int) -> None:
        self._stop.clear()
        self._waited = 0.0
        self.cleaner.new_run()
        self.ended = None
        self.progress = RunProgress(kind, 0, 0, total, seconds_left=round(total * QUICKEST))

    def _finish(self, ended: RunEnded | None) -> None:
        with self._condition:
            self.progress = None
            self.ended = ended
        self.on_change()

    def _pick_up(self, run_id: int | None) -> None:
        row_id = self.cleanings.unfinished()
        if row_id is not None:
            log.info("Finishing the email that was in progress when the app closed")
            undoing = self.cleanings.row(row_id).state in UNDOING
            try:
                self._settled(lambda: None)
            except Failure:
                pass
            except CLOSING:
                raise
            except Exception:
                log.exception("Couldn't finish the email that was in progress")
        if self.cleanings.unfinished() is None:
            self.copies.clear()
            if row_id is not None:  # or a run that the person has started since would lose its hold
                self.marks.end_run()
        ended = None
        if run_id is not None:
            ended = self._close_run(run_id, "interrupted")
            with self._condition:
                # Not if the person has started another run already.
                if row_id is not None or self.progress is None:
                    self._ask_to_carry_on(run_id)
        if row_id is not None:
            self._finish(ended)
            if undoing:
                self.on_undone()
        elif self.progress is None:  # the person may have started another run already
            self._finish(ended)

    def _ask_to_carry_on(self, run_id: int) -> None:
        """Offer the person the rest of a run that closing the app cut short, until they answer."""
        with Session(self.engine) as session:
            run = session.get_one(Run, run_id)
            if run.confirmed_at is None or not self.marks.queued(options_of(run), run.confirmed_at):
                return
            run.carry_on_at = datetime.now(UTC)  # passed at the next opening, so that asks too
            self._rest = _Rest(options_of(run), run.confirmed_at, run.carry_on_at, ask=True)
            session.commit()

    def _clean_all(self, run_id: int, options: Options, work: list[Work]) -> None:
        units, received = self.gmail.usage.total, self.reader.received

        def clean(n: int) -> None:
            upcoming = [w.id for w in work[n : n + READ_AHEAD] if not w.whole]
            self.cleaner.clean(run_id, options, work[n], upcoming)

        ended = self._go_through([w.seconds for w in work], clean, work)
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
        with self._condition, Session(self.engine) as session:
            run = session.get_one(Run, run_id)
            # What stopped the run may be larger than expected.
            at = max(self._room_at(options, run.confirmed_at), self._fits_at)
            run.carry_on_at = at
            self._rest = _Rest(options, run.confirmed_at, at, ask=False)
            session.commit()

    def _room_at(self, options: Options, confirmed_at: datetime) -> datetime:
        """When there is room for the rest, but never so soon that runs start each other over and over."""
        left = self.marks.queued(options, confirmed_at)
        expected = self.gmail.allowance_at(sum(w.download for w in left), sum(w.upload for w in left))
        return max(expected, datetime.now(UTC) + BETWEEN_RUNS)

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
            skipped=counts.get("skipped", 0),
        )

    def _undo_all(self, ids: list[int], skipped: int) -> None:
        began = datetime.now(UTC)
        ended = self._go_through([QUICKEST] * len(ids), lambda n: self.cleaner.undo(ids[n]))
        progress = self.progress
        left = progress.total - progress.done - progress.failed
        self._finish(
            RunEnded("undo", ended, progress.done, progress.failed, left, 0, _seconds(began), skipped=skipped)
        )
        self.on_undone()

    def _go_through(
        self, expected: list[float], start: Callable[[int], None], work: list[Work] | None = None
    ) -> End:
        """Do each in turn, until the end, Stop, or something that ends a run. Returns how it ended.

        `expected` is about how many seconds each takes, and `work` what a clean does.
        """
        try:
            # Something left over from before must be finished first.
            with contextlib.suppress(Failure):
                self._settled(lambda: None)
            return self._each(expected, start, work)
        except Stopped:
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

    def _each(self, expected: list[float], start: Callable[[int], None], work: list[Work] | None) -> End:
        self._waited = 0.0
        in_a_row, began = 0, time.monotonic()
        done = failed = skipped = 0
        cleaning = self.progress.kind == "clean"  # an undo skips nothing: what isn't restored needs a look
        by_then = list(accumulate(expected))
        for n in range(len(expected)):
            if self._stop.is_set():
                return "stopped"
            try:
                self._settled(lambda n=n: start(n))
                done, in_a_row = done + 1, 0
            except NotListed:
                log.info("An email left the list before it was cleaned")
            except Failure as failure:
                if cleaning and outcome(failure.reason) == "skipped":
                    log.info("An email was skipped: %s", failure.reason)
                    skipped += 1
                else:
                    log.warning("An email failed: %s", failure.reason)
                    failed += 1
                in_a_row = in_a_row + 1 if failure.reason in FAULTS else 0
            self.copies.clear()
            left = len(expected) - n - 1
            slower = max(1.0, (time.monotonic() - began - self._waited) / by_then[n])
            seconds = (by_then[-1] - by_then[n]) * slower
            time_left = self._time_left(work[n + 1 :], seconds) if work else {"seconds_left": round(seconds)}
            self._show(done=done, failed=failed, skipped=skipped, **time_left)
            if in_a_row == MOST_IN_A_ROW and left:
                return "problem"
        return "finished"

    def _settled(self, start: Callable[[], None]) -> None:
        """Start on an email and see it through, whatever gets in the way. Raises Failure if it can't be done.

        After an interruption, the records say what was in progress, and that is finished instead.
        """
        tries = refusals = 0
        while True:
            self.cleaner.new_try()
            try:
                with self.turns.email():
                    self._check_cancel()
                    row_id = self.cleanings.unfinished()
                    if row_id is not None:
                        self.cleaner.carry_on(row_id)
                    else:
                        start()
                return
            except LimitReached as limit:
                if limit.limit == "day" and self.cleanings.unfinished() is None:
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
                phase = "intercepted" if isinstance(error, Intercepted) else "offline"
                self._wait_until(
                    datetime.now(UTC) + timedelta(seconds=wait), phase if tries > 3 else "working"
                )

    # Waiting

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    def _check_stop(self) -> None:
        """End what is going on if the app is closing, or on Stop unless an email is half done."""
        self._check_cancel()
        if self._stop.is_set() and self.cleanings.unfinished() is None:
            raise Stopped()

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


def _seconds(began: datetime) -> int:
    return max(1, round((datetime.now(UTC) - began).total_seconds()))
