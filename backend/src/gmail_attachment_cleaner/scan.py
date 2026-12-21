"""Building and refreshing an account's index from Gmail.

A first scan, a resumed scan and a re-scan are the same steps: search, refresh what the index already
has, fetch what it doesn't, and drop what no longer matches. Each batch is saved as it arrives, so an
interrupted scan carries on from where it stopped.
"""

import contextlib
import imaplib
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session, selectinload

from .database import Attachment, Message, MessageLabel, Recipient, Scan, TextPart, kind_of
from .google import NetworkError, SignInExpired
from .imap import AllMailHidden, Mailbox, MessageDetails, Throttled, batches
from .storage import write_private

log = logging.getLogger(__name__)

QUERY = "has:attachment"
# Gmail limits how much each account can use IMAP, so the scan asks for as much as it can per request.
BATCH = 2000
QUICK_RETRIES = 3  # network failures retried before telling the person
QUICK_WAIT = 2.0  # seconds before the first quiet retry, doubling each time
OFFLINE_WAIT = 60  # seconds between tries while Gmail can't be reached
# After Gmail throttles the account, the app sends nothing to Gmail for this long, then tries once more.
# Throttling is reported to last 1 to 24 hours, and to last longer if a client keeps going.
PAUSE_HOURS = [1, 2, 4, 8, 12]  # then every 12 hours until a scan finishes
CLOCK_CHECK = 60  # seconds between looks at the clock while paused, so sleep and wake don't matter

type Phase = Literal["counting", "checking", "offline", "all_mail_hidden", "failed", "paused"]


@dataclass(frozen=True)
class ScanProgress:
    phase: Phase
    checked: int = 0
    total: int | None = None
    seconds_left: int | None = None
    retry_at: datetime | None = None  # when the app will try again, if offline or paused


@dataclass(frozen=True)
class Pause:
    """Gmail throttled the account: no IMAP until `until`. Saved, so it survives restarts."""

    count: int  # throttled scans in a row
    until: datetime


class PauseFile:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> Pause | None:
        if not self.path.exists():
            return None
        data = json.loads(self.path.read_text())
        return Pause(data["count"], datetime.fromisoformat(data["until"]))

    def save(self, pause: Pause) -> None:
        write_private(
            self.path, json.dumps({"count": pause.count, "until": pause.until.isoformat()}).encode()
        )

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


def next_pause(previous: Pause | None, now: datetime) -> Pause:
    count = (previous.count if previous else 0) + 1
    hours = PAUSE_HOURS[min(count, len(PAUSE_HOURS)) - 1]
    return Pause(count, now + timedelta(hours=hours))


@dataclass(frozen=True)
class Totals:
    messages: int  # messages with at least one attachment
    attachment_bytes: int
    last_checked: datetime | None


def totals(engine: Engine) -> Totals:
    with Session(engine) as session:
        messages, size = session.execute(
            select(
                func.count(func.distinct(Attachment.message_id)), func.coalesce(func.sum(Attachment.size), 0)
            )
        ).one()
        last = session.scalar(select(func.max(Scan.finished_at)))
    return Totals(messages, size, last)


class Cancelled(Exception):
    pass


class Scanner:
    """Runs one scan at a time for one account, in a background thread."""

    def __init__(
        self,
        engine: Engine,
        open_mailbox: Callable[[], Mailbox],
        on_change: Callable[[], None],
        on_sign_in_expired: Callable[[], None],
        pause_file: PauseFile,
    ):
        self.engine = engine
        self.open_mailbox = open_mailbox
        self.pause_file = pause_file
        self.on_change = on_change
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
            if self.running:
                self._wake.set()
                return
            self._cancel.clear()
            self._wake.clear()
            self._set(ScanProgress("counting"))
            self._thread = threading.Thread(target=self._run, name="scan", daemon=True)
            self._thread.start()

    def stop(self) -> None:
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
        pause = self.pause_file.load()
        if pause and pause.until > datetime.now(UTC):
            log.info("Paused after Gmail throttled the account; trying again at %s", pause.until.isoformat())
            self._set(ScanProgress("paused", retry_at=pause.until))
            self._sleep_until(pause.until)
            self._set(ScanProgress("counting"))

    def _run_until_done(self) -> None:
        failures = 0
        while True:
            try:
                self._wait_out_pause()
                self._scan()
                self.pause_file.clear()
                self._set(None)
                return
            except Cancelled:
                raise
            except Throttled:
                pause = next_pause(self.pause_file.load(), datetime.now(UTC))
                log.warning(
                    "Gmail throttled the account (%d in a row); pausing until %s",
                    pause.count,
                    pause.until.isoformat(),
                )
                self.pause_file.save(pause)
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
                    self._set(ScanProgress("offline", retry_at=retry_at))
                    self._try_again_after(OFFLINE_WAIT)
            except Exception:
                log.exception("Scan failed")
                failures = 0
                self._set(ScanProgress("failed"))
                self._try_again_after(None)

    def _try_again_after(self, seconds: float | None, quietly: bool = False) -> None:
        self._wait(seconds)
        if not quietly:
            self._set(ScanProgress("counting"))

    def _scan(self) -> None:
        mailbox = self.open_mailbox()
        try:
            self._scan_mailbox(mailbox)
        finally:
            mailbox.close()

    def _scan_mailbox(self, mailbox: Mailbox) -> None:
        began = time.monotonic()
        self._set(ScanProgress("counting"))
        with Session(self.engine) as session:
            previous = session.scalar(select(Scan.uidvalidity).order_by(Scan.id.desc()).limit(1))
            if previous is not None and previous != mailbox.uidvalidity:
                # Gmail renumbered the folder, so the saved UIDs mean nothing now.
                log.info(
                    "UIDVALIDITY changed from %s to %s; starting the index again",
                    previous,
                    mailbox.uidvalidity,
                )
                session.execute(delete(Message))
            baseline = _fresh_as_of(session, mailbox.uidvalidity)
            scan = Scan(
                started_at=datetime.now(UTC),
                uidvalidity=mailbox.uidvalidity,
                highest_modseq=mailbox.highest_modseq,
            )
            session.add(scan)
            session.commit()
            scan_id = scan.id

            uids = set(mailbox.search(QUERY))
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

        if known_uids and baseline is not None and mailbox.highest_modseq is not None:
            # One request returns only the messages whose labels or read state changed since then.
            self._check_cancel()
            changed = mailbox.changed_since(baseline)
            self._refresh({uid: state for uid, state in changed.items() if uid in known})
            checked += len(known_uids)
            self._report(checked, total, started)
        else:
            for batch in batches(known_uids, BATCH):
                self._check_cancel()
                self._refresh(mailbox.label_states(batch))
                checked += len(batch)
                self._report(checked, total, started)
        # Newest first, so a long first scan has the recent messages early.
        for batch in reversed(list(batches(new_uids, BATCH))):
            self._check_cancel()
            self._add(mailbox.details(batch))
            checked += len(batch)
            self._report(checked, total, started)

        with Session(self.engine) as session:
            session.get(Scan, scan_id).finished_at = datetime.now(UTC)
            session.commit()
        log.info(
            "Scan finished in %.1f s, %.2f MB received", time.monotonic() - began, mailbox.received / 1e6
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
        with Session(self.engine) as session:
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
