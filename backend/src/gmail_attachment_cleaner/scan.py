import contextlib
import imaplib
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session, selectinload

from .database import Attachment, Message, MessageLabel, Recipient, Scan, TextPart, kind_of
from .google import Intercepted, NetworkError, SignInExpired
from .imap import AllMailHidden, MessageDetails, Throttled, batches
from .reader import GmailReader, Paused, Priority, ReaderClosed

log = logging.getLogger(__name__)

QUERY = "has:attachment"
# Gmail limits how much each account can use IMAP, so the scan asks for as much as it can per request.
BATCH = 2000
QUICK_RETRIES = 3  # network failures retried before telling the person
QUICK_WAIT = 2.0  # seconds before the first quiet retry, doubling each time
OFFLINE_WAIT = 60  # seconds between tries while Gmail can't be reached
CLOCK_CHECK = 60  # seconds between looks at the clock while paused, so sleep and wake don't matter

type Phase = Literal["counting", "checking", "offline", "intercepted", "all_mail_hidden", "failed", "paused"]


@dataclass(frozen=True)
class ScanProgress:
    phase: Phase
    checked: int = 0
    total: int | None = None
    seconds_left: int | None = None
    retry_at: datetime | None = None  # when the app will try again, if offline, intercepted or paused


@dataclass(frozen=True)
class Totals:
    messages: int  # messages with at least one attachment
    attachment_bytes: int  # the space they take in Gmail
    last_checked: datetime | None


def totals(engine: Engine) -> Totals:
    with Session(engine) as session:
        messages, size = session.execute(
            select(
                func.count(func.distinct(Attachment.message_id)),
                func.coalesce(func.sum(Attachment.stored), 0),
            )
        ).one()
        last = session.scalar(select(func.max(Scan.finished_at)))
    return Totals(messages, size, last)


class Cancelled(Exception):
    pass


class Turns:
    """Scans and the emails a run is cleaning take turns, so neither sees the other's half-finished work.

    A scan that is waiting goes next, between two emails.
    """

    def __init__(self):
        self._condition = threading.Condition()
        self._busy = False
        self._scans_waiting = 0

    @contextlib.contextmanager
    def scan(self):
        with self._condition:
            self._scans_waiting += 1
            self._condition.wait_for(lambda: not self._busy)
            self._scans_waiting -= 1
            self._busy = True
        yield from self._until_done()

    @contextlib.contextmanager
    def email(self):
        with self._condition:
            self._condition.wait_for(lambda: not self._busy and not self._scans_waiting)
            self._busy = True
        yield from self._until_done()

    def _until_done(self):
        try:
            yield
        finally:
            with self._condition:
                self._busy = False
                self._condition.notify_all()


class Scanner:
    """Runs one scan at a time for one account, in a background thread."""

    def __init__(
        self,
        engine: Engine,
        reader: GmailReader,
        on_change: Callable[[], None],
        on_sign_in_expired: Callable[[], None],
        on_finished: Callable[[], None] = lambda: None,
        turns: Turns | None = None,
    ):
        self.engine = engine
        self.reader = reader
        self.on_change = on_change
        self.on_finished = on_finished
        self.turns = turns or Turns()
        self.on_sign_in_expired = on_sign_in_expired
        self.progress: ScanProgress | None = None  # None when no scan is running
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Start a scan, or wake one that is waiting to try again."""
        with self._lock:
            if self._cancel.is_set():
                return  # the account was closed
            if self.running:
                self._wake.set()
                return
            self._wake.clear()
            self._set(ScanProgress("counting"))
            self._thread = threading.Thread(target=self._run, name="scan", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._cancel.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=30)
        self.progress = None

    def _set(self, progress: ScanProgress | None) -> None:
        self.progress = progress
        self.on_change()

    def _wait(self, seconds: float | None) -> None:
        """Wait until the time is up or the person asks to try now."""
        self._wake.wait(seconds)
        self._wake.clear()
        if self._cancel.is_set():
            raise Cancelled()

    def _run(self) -> None:
        with contextlib.suppress(Cancelled):
            self._run_until_done()

    def _sleep_until(self, when: datetime) -> None:
        """Wait until a time on the clock. "Try now" doesn't cut it short; only stopping the app does."""
        while (remaining := (when - datetime.now(UTC)).total_seconds()) > 0:
            # Short steps against the wall clock, because a sleeping computer stops the waiting timer.
            if self._cancel.wait(min(CLOCK_CHECK, remaining)):
                raise Cancelled()
        self._wake.clear()

    def _wait_out_pause(self) -> None:
        if until := self.reader.paused_until:
            log.info("Paused after Gmail throttled the account; trying again at %s", until.isoformat())
            self._set(ScanProgress("paused", retry_at=until))
            self._sleep_until(until)
            self._set(ScanProgress("counting"))

    def _run_until_done(self) -> None:
        failures = 0
        while True:
            try:
                self._wait_out_pause()
                with self.turns.scan():
                    self._scan()
                self.reader.clear_pause()
                self._set(None)
                break
            except Cancelled, ReaderClosed:
                raise Cancelled() from None
            except Throttled, Paused:
                pass  # the reader has saved the pause, which the next turn waits out
            except SignInExpired:
                log.info("Google no longer accepts the sign-in")
                self._set(None)
                self.on_sign_in_expired()
                return
            except AllMailHidden:
                log.warning("All Mail isn't shown over IMAP")
                failures = 0
                self._set(ScanProgress("all_mail_hidden"))
                self._try_again_after(None)
            except (NetworkError, OSError, imaplib.IMAP4.abort) as error:
                failures += 1
                log.warning("Network problem during scan (%d): %r", failures, error)
                if failures <= QUICK_RETRIES:
                    self._try_again_after(QUICK_WAIT * 2 ** (failures - 1), quietly=True)
                else:
                    retry_at = datetime.now(UTC) + timedelta(seconds=OFFLINE_WAIT)
                    phase: Phase = "intercepted" if isinstance(error, Intercepted) else "offline"
                    self._set(ScanProgress(phase, retry_at=retry_at))
                    self._try_again_after(OFFLINE_WAIT)
            except Exception:
                log.exception("Scan failed")
                failures = 0
                self._set(ScanProgress("failed"))
                self._try_again_after(None)
        # Outside the scan's error handling: a problem here must never make it read Gmail again.
        try:
            self.on_finished()
        except Exception:
            log.exception("Tidying after the scan failed")

    def _try_again_after(self, seconds: float | None, quietly: bool = False) -> None:
        self._wait(seconds)
        if not quietly:
            self._set(ScanProgress("counting"))

    def _gmail[T](self, request: Callable[..., T]) -> T:
        """One request to Gmail, through the reader, after anything the person is waiting for."""
        self._check_cancel()
        return self.reader.call(Priority.SCAN, request)

    def _scan(self) -> None:
        began, received = time.monotonic(), self.reader.received
        self._set(ScanProgress("counting"))
        uidvalidity, highest_modseq, found = self.reader.call(
            Priority.SCAN, lambda m: (m.uidvalidity, m.highest_modseq, m.search(QUERY)), fresh=True
        )
        with Session(self.engine) as session:
            previous = session.scalar(select(Scan.uidvalidity).order_by(Scan.id.desc()).limit(1))
            if previous is not None and previous != uidvalidity:
                # Gmail renumbered the folder, so the saved UIDs mean nothing now.
                log.info("UIDVALIDITY changed from %s to %s; starting the index again", previous, uidvalidity)
                session.execute(delete(Message))
            baseline = _fresh_as_of(session, uidvalidity)
            scan = Scan(started_at=datetime.now(UTC), uidvalidity=uidvalidity, highest_modseq=highest_modseq)
            session.add(scan)
            session.commit()
            scan_id = scan.id

            uids = set(found)
            known = set(session.scalars(select(Message.uid)))
            gone = sorted(known - uids)
            for batch in batches(gone, BATCH):
                session.execute(delete(Message).where(Message.uid.in_(batch)))
            session.commit()

        total = len(uids)
        known_uids, new_uids = sorted(known & uids), sorted(uids - known)
        log.info(
            "Scan: %d messages, %d already indexed, %d new, %d gone",
            total,
            len(known_uids),
            len(new_uids),
            len(gone),
        )
        checked, started = 0, time.monotonic()
        self._set(ScanProgress("checking", 0, total))

        if known_uids and baseline is not None and highest_modseq is not None:
            # One request returns only the messages whose labels or read state changed since then.
            changed = self._gmail(lambda m: m.changed_since(baseline))
            self._refresh({uid: state for uid, state in changed.items() if uid in known})
            checked += len(known_uids)
            self._report(checked, total, started)
        else:
            for batch in batches(known_uids, BATCH):
                self._refresh(self._gmail(lambda m, batch=batch: m.label_states(batch)))
                checked += len(batch)
                self._report(checked, total, started)
        # Newest first, so a long first scan has the recent messages early.
        for batch in reversed(list(batches(new_uids, BATCH))):
            self._add(self._gmail(lambda m, batch=batch: m.details(batch)))
            checked += len(batch)
            self._report(checked, total, started)

        with Session(self.engine) as session:
            session.get(Scan, scan_id).finished_at = datetime.now(UTC)
            session.commit()
        log.info(
            "Scan finished in %.1f s, %.2f MB received",
            time.monotonic() - began,
            (self.reader.received - received) / 1e6,
        )

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    def _report(self, checked: int, total: int, started: float) -> None:
        elapsed = time.monotonic() - started
        seconds_left = round(elapsed / checked * (total - checked)) if checked and elapsed > 1 else None
        self._set(ScanProgress("checking", checked, total, seconds_left))

    def _refresh(self, states: dict) -> None:
        with Session(self.engine) as session:
            messages = session.scalars(
                select(Message).where(Message.uid.in_(states.keys())).options(selectinload(Message.labels))
            )
            for message in messages:
                state = states[message.uid]
                message.read = state.read
                if {label.label for label in message.labels} != set(state.labels):
                    message.labels = [MessageLabel(label=label) for label in sorted(set(state.labels))]
            session.commit()

    def _add(self, details: list[MessageDetails]) -> None:
        add_messages(self.engine, details)


def add_messages(engine: Engine, details: list[MessageDetails]) -> None:
    """Save messages fetched from Gmail in the index, replacing any it already has."""
    with Session(engine) as session:
        ids = [d.id for d in details]
        # A message can come back under a new UID, for example after being moved out of Trash.
        session.execute(delete(Message).where(Message.id.in_(ids)))
        for d in details:
            session.add(
                Message(
                    id=d.id,
                    uid=d.uid,
                    thread_id=d.thread_id,
                    date=d.date,
                    sender_name=d.sender_name,
                    sender_address=d.sender_address,
                    subject=d.subject,
                    size=d.size,
                    read=d.read,
                    labels=[MessageLabel(label=label) for label in sorted(set(d.labels))],
                    attachments=[
                        Attachment(
                            part=a.part,
                            name=a.name,
                            content_type=a.content_type,
                            kind=kind_of(a.content_type, a.name),
                            size=a.size,
                            inline=a.inline,
                            encoding=a.encoding,
                        )
                        for a in d.attachments
                    ],
                    recipients=[
                        Recipient(position=n, field=r.field, name=r.name, address=r.address)
                        for n, r in enumerate(d.recipients)
                    ],
                    text_parts=[
                        TextPart(
                            part=t.part,
                            subtype=t.subtype,
                            charset=t.charset,
                            encoding=t.encoding,
                            size=t.size,
                        )
                        for t in d.text_parts
                    ],
                )
            )
        session.commit()


def _fresh_as_of(session: Session, uidvalidity: int) -> int | None:
    """A modification sequence that every indexed message's labels are at least as fresh as.

    That is where the latest finished scan started. If no scan has finished, every indexed message was
    fetched after the first scan started. None if Gmail gave no modification sequences.
    """
    scans = select(Scan.highest_modseq).where(Scan.uidvalidity == uidvalidity)
    row = session.execute(
        scans.where(Scan.finished_at.is_not(None)).order_by(Scan.id.desc()).limit(1)
    ).first()
    if row is None:
        row = session.execute(scans.order_by(Scan.id).limit(1)).first()
    return row[0] if row else None
