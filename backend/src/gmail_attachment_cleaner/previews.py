"""Filling in the list from Gmail: the start of each message's text, and thumbnails of its pictures.

Only for what the person is about to see: the rows on screen first, then the next two screens in the
direction of scrolling, then the screen behind. When they stop scrolling, it carries on a batch at a time
through the rows that come next, so a long scroll finds them ready. Everything fetched is kept.
"""

import imaplib
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, selectinload

from . import content
from .browse import Filters, Index, Sort
from .database import Message
from .google import NetworkError, SignInExpired
from .imap import Section, Throttled
from .reader import GmailReader, OpenFailed, Paused, Priority, ReaderClosed

log = logging.getLogger(__name__)

BATCH = 10  # messages per request: small, so the rows on screen arrive first
WARM_UP_ROWS = 200  # how far past the window the app fills in while the person isn't scrolling
WARM_UP_AFTER = 3.0  # seconds without scrolling before warming up
WARM_UP_GAP = 2.0  # seconds between warm-up batches, to read Gmail gently
WINDOW_GAP = 0.5  # seconds between batches for rows ahead of or behind the screen (none for rows on it)
RETRY_AFTER = 30.0  # seconds after a problem reading Gmail, doubling each time it happens again
MAX_RETRY_AFTER = 3600.0
CLOCK_CHECK = 60.0  # seconds between looks at the clock while paused


class Window(BaseModel):
    """What the person is looking at: a list, and the rows on screen."""

    filters: Filters = Filters()
    sort: Sort = "biggest"
    first: int = 0  # first row on screen, by position in the list
    last: int = 0
    direction: Literal["down", "up"] = "down"


class Preview(BaseModel):
    """What a row gained from Gmail."""

    id: str
    text_start: str | None
    thumbnails: dict[int, Literal["ready", "none"] | None]  # attachment ID to its thumbnail state


@dataclass
class _Picture:
    id: int
    part: str
    encoding: str
    size: int
    jpeg: bool
    whole: bool  # download the whole file, not just its start


@dataclass
class _Need:
    """What one message still needs from Gmail."""

    id: str
    uid: int
    text: tuple[str, str, str, str] | None = None  # part, subtype, charset, encoding
    pictures: list[_Picture] = field(default_factory=list)

    def sections(self) -> frozenset[Section]:
        sections = set()
        if self.text:
            sections.add(Section(self.text[0], content.TEXT_BYTES))
        for picture in self.pictures:
            length = (
                None if picture.whole else content.encoded_length(content.PICTURE_START, picture.encoding)
            )
            sections.add(Section(picture.part, length))
        return frozenset(sections)


def thumbnail_file(folder: Path, message_id: str, part: str) -> Path:
    return folder / f"{message_id}-{part}.jpg"


class Previews:
    def __init__(
        self,
        engine: Engine,
        index: Index,
        reader: GmailReader,
        thumbnails: Path,
        on_ready: Callable[[list[Preview]], None],
        on_sign_in_expired: Callable[[], None] = lambda: None,
    ):
        self.engine = engine
        self.index = index
        self.reader = reader
        self.thumbnails = thumbnails
        self.on_ready = on_ready
        self.on_sign_in_expired = on_sign_in_expired
        self._window: Window | None = None
        self._moved_at = 0.0  # when the window last changed
        self._warmed = 0  # rows past the window already looked at while warming up
        self._changed = threading.Event()
        self._stop = threading.Event()
        self._whole: set[int] = set()  # pictures whose start had no preview, to fetch whole
        self._failed: set[str] = set()  # messages that couldn't be read this session
        self._on_screen: set[str] = set()  # the rows on screen in the latest window
        self._fetched_at = 0.0  # when the last batch was fetched
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="previews", daemon=True)
        self.received = 0

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._changed.set()
        # From its own thread (signing out when Google withdrew the sign-in), it just finishes.
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=30)

    def show(self, window: Window) -> None:
        """The person scrolled, or changed the list. Queued work for rows that have left is dropped."""
        with self._lock:
            self._window = window
            self._moved_at = time.monotonic()
            self._warmed = 0
        self._changed.set()

    # Choosing what to fetch next

    def _window_order(self, window: Window) -> list[str]:
        """The window's rows in the order they're wanted: on screen, two screens ahead, one behind."""
        first, last = min(window.first, window.last), max(window.first, window.last)
        screen = last - first + 1
        if window.direction == "down":
            ahead, behind = (last + 1, last + 2 * screen), (first - screen, first - 1)
        else:
            ahead, behind = (first - 2 * screen, first - 1), (last + 1, last + screen)
        start = max(0, min(ahead[0], behind[0]))
        end = max(ahead[1], behind[1], last)
        ids = self.index.ids(window.filters, window.sort, start, end - start + 1)

        def stretch(low: int, high: int, nearest_first_from_top: bool) -> list[str]:
            rows = ids[max(0, low - start) : max(0, high - start + 1)]
            return rows if nearest_first_from_top else rows[::-1]

        down = window.direction == "down"
        self._on_screen = set(stretch(first, last, True))
        return [
            *stretch(first, last, True),
            *stretch(*ahead, down),
            *stretch(*behind, not down),
        ]

    def _next(self) -> tuple[Priority, list[_Need]] | None:
        with self._lock:
            window, moved_at, warmed = self._window, self._moved_at, self._warmed
        if window is None:
            return None
        needs = self._needs(self._window_order(window))
        if needs:
            return Priority.WINDOW, needs[:BATCH]
        # The window is filled in. Warm up once the person has stopped scrolling.
        if time.monotonic() - moved_at < WARM_UP_AFTER or warmed >= WARM_UP_ROWS:
            return None
        first, last = min(window.first, window.last), max(window.first, window.last)
        screen = last - first + 1
        while warmed < WARM_UP_ROWS:
            if window.direction == "down":
                start = last + 2 * screen + 1 + warmed
                ids = self.index.ids(window.filters, window.sort, start, BATCH)
            else:
                end = first - 2 * screen - warmed
                if end <= 0:
                    break  # reached the top of the list
                start = max(0, end - BATCH)
                ids = self.index.ids(window.filters, window.sort, start, end - start)[::-1]
            warmed += BATCH
            with self._lock:
                if self._window is window:
                    self._warmed = warmed
            if not ids:
                break
            if needs := self._needs(ids):
                return Priority.WARM_UP, needs[:BATCH]
        return None

    def _needs(self, ids: list[str]) -> list[_Need]:
        if not ids:
            return []
        with Session(self.engine) as session:
            messages = {
                m.id: m
                for m in session.scalars(
                    select(Message)
                    .where(Message.id.in_(ids))
                    .options(selectinload(Message.attachments), selectinload(Message.text_parts))
                )
            }
            needs = []
            empty: list[str] = []
            for message_id in ids:
                message = messages.get(message_id)
                if message is None or message_id in self._failed:
                    continue
                need = _Need(message.id, message.uid)
                if message.text_start is None:
                    text = sorted(message.text_parts, key=lambda t: t.subtype != "plain")
                    if text:
                        need.text = (text[0].part, text[0].subtype, text[0].charset, text[0].encoding)
                    else:
                        empty.append(message.id)
                for a in message.attachments:
                    if a.kind != "picture" or a.thumbnail is not None:
                        continue
                    jpeg = content.is_jpeg(a.content_type, a.name)
                    if not jpeg and a.size > content.WHOLE_PICTURE:
                        a.thumbnail = "none"  # kept as a tile until opened
                        continue
                    whole = a.id in self._whole or not jpeg or a.size <= content.PICTURE_START
                    need.pictures.append(_Picture(a.id, a.part, a.encoding, a.size, jpeg, whole))
                if need.text or need.pictures:
                    needs.append(need)
            for message_id in empty:
                messages[message_id].text_start = ""
            session.commit()
        return needs

    # Fetching

    def _run(self) -> None:
        wait = RETRY_AFTER  # after a problem, doubling each time it happens again
        while not self._stop.is_set():
            try:
                work = self._next()
                if work is None:
                    self._changed.wait(WARM_UP_AFTER)
                    self._changed.clear()
                    continue
                priority, needs = work
                if priority == Priority.WINDOW and not any(n.id in self._on_screen for n in needs):
                    # Rows ahead or behind: read Gmail a little more gently than for rows on screen.
                    gap = WINDOW_GAP - (time.monotonic() - self._fetched_at)
                    if gap > 0:
                        if self._changed.wait(gap):
                            self._changed.clear()
                        continue  # look again: the person may have scrolled meanwhile
                self._fetch(priority, needs)
                self._fetched_at = time.monotonic()
                wait = RETRY_AFTER
                if priority == Priority.WARM_UP:
                    self._changed.wait(WARM_UP_GAP)
                    self._changed.clear()
            except ReaderClosed:
                return
            except Throttled, Paused:
                self._wait_out_pause()
            except SignInExpired:
                self.on_sign_in_expired()
                return
            except Exception as error:
                # Gmail can't be reached, refused to sign in, or something else went wrong. Every retry
                # signs in to Gmail again, so wait, longer each time, rather than retrying at once.
                if isinstance(error, OSError | imaplib.IMAP4.abort | NetworkError | OpenFailed):
                    log.warning("Couldn't read Gmail for previews: %r; trying again in %d s", error, wait)
                else:
                    log.exception("Previews failed; trying again in %d s", wait)
                self._stop.wait(wait)
                wait = min(wait * 2, MAX_RETRY_AFTER)

    def _wait_out_pause(self) -> None:
        while (until := self.reader.paused_until) and not self._stop.is_set():
            self._stop.wait(min(CLOCK_CHECK, max(0.01, until.timestamp() - time.time())))

    def _fetch(self, priority: Priority, needs: list[_Need]) -> None:
        groups: dict[frozenset[Section], list[_Need]] = {}
        for need in needs:
            groups.setdefault(need.sections(), []).append(need)
        for sections, group in groups.items():
            by_uid = {need.uid: need for need in group}
            before = self.reader.received
            began = time.monotonic()
            try:
                found = self.reader.call(
                    priority, lambda m, uids=list(by_uid), s=list(sections): m.parts(uids, s)
                )
            except imaplib.IMAP4.abort:
                raise  # the connection failed: try again later
            except imaplib.IMAP4.error as error:
                # Gmail refused the request itself, such as a part that isn't there: don't ask again.
                log.warning("Gmail refused a preview request: %r", error)
                self._failed.update(need.id for need in group)
                continue
            received = self.reader.received - before
            self.received += received
            log.info(
                "Previews: %d messages, %.0f KB in %.1f s",
                len(group),
                received / 1000,
                time.monotonic() - began,
            )
            self.on_ready(self._save([(need, found.get(need.uid, {})) for need in group]))

    def _save(self, results: list[tuple[_Need, dict[Section, bytes]]]) -> list[Preview]:
        self.thumbnails.mkdir(parents=True, exist_ok=True)
        saved = []
        with Session(self.engine) as session:
            for need, parts in results:
                message = session.get(Message, need.id, options=[selectinload(Message.attachments)])
                if message is None:
                    continue  # removed by a scan meanwhile
                saved.append(message)
                if need.text:
                    part, subtype, charset, encoding = need.text
                    data = parts.get(Section(part, content.TEXT_BYTES), b"")
                    message.text_start = content.text_start(
                        data, subtype, charset, encoding, complete=len(data) < content.TEXT_BYTES
                    )
                attachments = {a.id: a for a in message.attachments}
                for picture in need.pictures:
                    attachment = attachments.get(picture.id)
                    if attachment is not None:
                        attachment.thumbnail = self._thumbnail(message.id, picture, parts)
            session.commit()
            return [self._preview(message) for message in saved]

    def _thumbnail(self, message_id: str, picture: _Picture, parts: dict[Section, bytes]) -> str | None:
        length = None if picture.whole else content.encoded_length(content.PICTURE_START, picture.encoding)
        data = content.decode(parts.get(Section(picture.part, length), b""), picture.encoding, picture.whole)
        made = None
        if picture.whole:
            made = content.thumbnail(data)
        elif found := content.embedded_preview(data):
            made = content.thumbnail(*found)
        elif picture.size <= content.WHOLE_PICTURE:
            self._whole.add(picture.id)  # no preview in its start: the whole file is small enough
            return None
        if made is None:
            return "none"
        thumbnail_file(self.thumbnails, message_id, picture.part).write_bytes(made)
        return "ready"

    @staticmethod
    def _preview(message: Message) -> Preview:
        return Preview(
            id=message.id,
            text_start=message.text_start,
            thumbnails={a.id: a.thumbnail for a in message.attachments},
        )
