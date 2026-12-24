"""The one way the app reads Gmail: a single IMAP connection per account, shared by everything.

Scans, the start of each message's text, thumbnails and downloads all go through it, one request at a
time, with what the person asked for first. Gmail limits how much each account may read over IMAP, so it
also owns the pause: at the first sign that the account is over its limit, nothing more is sent until the
pause has passed.
"""

import heapq
import imaplib
import itertools
import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import IntEnum
from pathlib import Path

from .imap import Mailbox, Throttled
from .records import Purpose, Records
from .storage import write_private

log = logging.getLogger(__name__)

IDLE_CLOSE = 300  # seconds a connection stays open unused
# After Gmail throttles the account, the app sends nothing to Gmail for this long, then tries once more.
# Throttling is reported to last 1 to 24 hours, and to last longer if a client keeps going.
PAUSE_HOURS = [1, 2, 4, 8, 12]  # then every 12 hours until a scan finishes


class Priority(IntEnum):
    """Who goes first when several parts of the app are waiting to read Gmail. Lower goes first."""

    ASKED = 0  # the person opened a file or asked for a whole message
    WINDOW = 1  # what is on screen or about to be
    RUN = 2  # cleaning the queue
    SCAN = 3
    WARM_UP = 4  # filling in ahead while the person isn't scrolling


PURPOSES: dict[Priority, Purpose] = {
    Priority.ASKED: "previews",
    Priority.WINDOW: "list",
    Priority.RUN: "cleaning",
    Priority.SCAN: "scanning",
    Priority.WARM_UP: "list",
}


class Paused(Exception):
    """Gmail throttled the account recently, so the app isn't reading it until `until`."""

    def __init__(self, until: datetime):
        super().__init__(until)
        self.until = until


class ReaderClosed(Exception):
    """The account was closed while waiting to read Gmail."""


class OpenFailed(Exception):
    """Gmail refused to sign in or to open All Mail: not about one request, so retrying soon won't help."""


@dataclass(frozen=True)
class Pause:
    """Gmail throttled the account: no IMAP until `until`. Saved, so it survives restarts."""

    count: int  # throttled tries in a row, since a scan last finished
    until: datetime


class PauseFile:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> Pause | None:
        if not self.path.exists():
            return None
        try:
            data = json.loads(self.path.read_text())
            return Pause(data["count"], datetime.fromisoformat(data["until"]))
        except ValueError, KeyError, TypeError:
            pause = next_pause(None, datetime.now(UTC))  # there was one, so keep to a pause
            self.save(pause)
            return pause

    def save(self, pause: Pause) -> None:
        write_private(
            self.path, json.dumps({"count": pause.count, "until": pause.until.isoformat()}).encode()
        )

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


def next_pause(previous: Pause | None, now: datetime, at_least: datetime | None = None) -> Pause:
    """A pause longer than the one before it, or until the time Gmail gave (`at_least`) if that is later."""
    count = (previous.count if previous else 0) + 1
    hours = PAUSE_HOURS[min(count, len(PAUSE_HOURS)) - 1]
    until = now + timedelta(hours=hours)
    return Pause(count, max(until, at_least) if at_least else until)


class GmailReader:
    def __init__(
        self,
        open_mailbox: Callable[[], Mailbox],
        pause_file: PauseFile,
        on_change: Callable[[], None] = lambda: None,
        idle_close: float | None = None,
        records: Records | None = None,
    ):
        self.open_mailbox = open_mailbox
        self.pause_file = pause_file
        self.on_change = on_change
        self.idle_close = IDLE_CLOSE if idle_close is None else idle_close
        self._pause = pause_file.load()
        self._mailbox: Mailbox | None = None
        self.records = records
        self._purpose: Purpose = "scanning"  # what the request being made is for
        self._recorded = 0  # bytes received that are in the records
        self._received_before = 0  # bytes received on connections already closed
        self._condition = threading.Condition()
        self._busy = False
        self._waiting: list[tuple[int, int]] = []  # (priority, ticket) heap
        self._tickets = itertools.count()
        self._closed = False
        self._idle_timer: threading.Timer | None = None

    # The pause

    @property
    def paused_until(self) -> datetime | None:
        pause = self._pause
        return pause.until if pause and pause.until > datetime.now(UTC) else None

    def clear_pause(self) -> None:
        """A scan finished, so the run of throttled tries is over."""
        if self._pause:
            self._pause = None
            self.pause_file.clear()
            self.on_change()

    def _throttled(self, answer: str) -> None:
        self._pause = next_pause(self._pause, datetime.now(UTC))
        self._record()
        if self.records:
            self.records.pushed_back("imap", answer, self._pause.until)
        self.pause_file.save(self._pause)
        log.warning(
            "Gmail throttled the account (%d in a row); pausing until %s",
            self._pause.count,
            self._pause.until.isoformat(),
        )
        self.on_change()

    # Reading

    @property
    def received(self) -> int:
        """Bytes received from Gmail since the reader was made."""
        mailbox = self._mailbox
        return self._received_before + (mailbox.received if mailbox else 0)

    def call[T](self, priority: Priority, request: Callable[[Mailbox], T], fresh: bool = False) -> T:
        """Run one request on the shared connection, when it is this caller's turn.

        `fresh` reopens All Mail first on a connection that was already open, so its modification
        sequence and UIDVALIDITY are current. Raises Paused while paused, and Throttled when Gmail
        throttles this request. A connection that was idle and has gone stale is replaced once.
        """
        self._acquire(priority)
        self._purpose = PURPOSES[priority]
        try:
            if until := self.paused_until:
                raise Paused(until)
            reused = self._mailbox is not None
            try:
                return self._run(request, fresh and reused)
            except (OSError, imaplib.IMAP4.abort) as error:
                self._drop_connection()
                if not reused:
                    raise
                if until := self.paused_until:
                    raise Paused(until) from None
                log.info("Gmail connection had gone stale (%r); opening a new one", error)
                return self._run(request, False)
        finally:
            self._record()
            self._release()

    def _record(self) -> None:
        received, self._recorded = self.received - self._recorded, self.received
        if self.records and received:
            self.records.transferred("imap", self._purpose, received)

    def _run[T](self, request: Callable[[Mailbox], T], reselect: bool) -> T:
        try:
            try:
                if self._mailbox is None:
                    # Signing in and opening All Mail can be throttled too.
                    self._mailbox = self.open_mailbox()
                if reselect:
                    self._mailbox.reselect()
            except imaplib.IMAP4.abort:
                raise
            except imaplib.IMAP4.error as error:
                self._drop_connection()
                raise OpenFailed(str(error)) from error
            return request(self._mailbox)
        except Throttled as throttled:
            self._drop_connection()
            self._throttled(str(throttled))
            raise

    def _drop_connection(self) -> None:
        mailbox, self._mailbox = self._mailbox, None
        if mailbox is not None:
            self._received_before += mailbox.received
            try:
                mailbox.close()  # sends nothing more once throttled
            except Throttled as throttled:  # the answer to signing out
                self._throttled(str(throttled))

    def close(self) -> None:
        """Close the connection, and make anyone still waiting give up."""
        with self._condition:
            self._closed = True
            self._condition.notify_all()
            if self._idle_timer:
                self._idle_timer.cancel()
            if not self._busy:
                self._drop_connection()

    @property
    def busy(self) -> bool:
        """Whether a request is under way. Even once closed, it may bring a pause that must be saved."""
        return self._busy

    # Taking turns

    def _acquire(self, priority: Priority) -> None:
        with self._condition:
            ticket = (int(priority), next(self._tickets))
            heapq.heappush(self._waiting, ticket)
            while not self._closed and (self._busy or self._waiting[0] != ticket):
                self._condition.wait()
            if self._closed:
                self._waiting.remove(ticket)
                heapq.heapify(self._waiting)
                self._condition.notify_all()
                raise ReaderClosed()
            heapq.heappop(self._waiting)
            self._busy = True
            if self._idle_timer:
                self._idle_timer.cancel()

    def _release(self) -> None:
        with self._condition:
            self._busy = False
            self._condition.notify_all()  # they go on once this is done
            if self._closed:
                self._drop_connection()
            elif self._mailbox is not None:
                self._idle_timer = threading.Timer(self.idle_close, self._close_if_idle)
                self._idle_timer.daemon = True
                self._idle_timer.start()

    def _close_if_idle(self) -> None:
        with self._condition:
            if not self._busy and not self._waiting:
                self._drop_connection()
