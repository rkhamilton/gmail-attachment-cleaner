"""Filling in the list from Gmail: the start of each message's text, and thumbnails of its pictures.

Only for what the person is about to see: the rows on screen first, then the next two screens in the
direction of scrolling, then the screen behind. When they stop scrolling, it carries on a batch at a time
through the rows that come next, so a long scroll finds them ready. Everything fetched is kept.

A large picture with no preview in its start has to be downloaded whole. That is done only for the pictures
on screen, one at a time, once they stop scrolling. Past the daily limit, only for one they click.
"""

import imaplib
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, selectinload

from . import content
from .database import Attachment, Message, ThumbnailState
from .google import NetworkError, SignInExpired
from .imap import Section, Throttled
from .reader import GmailReader, OpenFailed, Paused, Priority, ReaderClosed
from .records import note_picture
from .storage import write_private

log = logging.getLogger(__name__)

BATCH = 10  # messages per request: small, so the rows on screen arrive first
WARM_UP_ROWS = 200  # the most rows past the window filled in while the person isn't scrolling
WARM_UP_AFTER = 3.0  # seconds without scrolling before warming up
SETTLED = 1.0  # seconds without scrolling before downloading the large pictures on screen
WARM_UP_GAP = 2.0  # seconds between warm-up batches, to read Gmail gently
WINDOW_GAP = 0.5  # seconds between batches for rows ahead of or behind the screen (none for rows on it)
RETRY_AFTER = 30.0  # seconds after a problem reading Gmail, doubling each time it happens again
MAX_RETRY_AFTER = 3600.0
CLOCK_CHECK = 60.0  # seconds between looks at the clock while paused
# The most downloaded for the list in 24 hours. Google gives Workspace accounts 2,500 MB a day in all, and
# scans, files the person opens and their other mail apps need some of it.
DOWNLOADS_PER_DAY = 1_500_000_000
DAY = 24 * 3600


class Window(BaseModel):
    """The emails to fetch for, most wanted first in each group.

    The limits keep any request from the interface to a few screens, never a whole mailbox.
    """

    screen: list[str] = Field([], max_length=100)  # on screen
    pictures: list[int] = Field([], max_length=500)  # the attachments of those that can be seen in their rows
    ahead: list[str] = Field([], max_length=200)  # the next two screens in the direction of scrolling
    behind: list[str] = Field([], max_length=100)  # the screen behind
    later: list[str] = Field([], max_length=WARM_UP_ROWS)  # what comes next, for when scrolling stops


class Preview(BaseModel):
    """What a row gained from Gmail."""

    id: str
    text_start: str | None
    thumbnails: dict[int, ThumbnailState]  # by attachment ID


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


class Downloads:
    """What the list has downloaded in the last 24 hours. Saved, so a restart doesn't reset it.

    Past the limit, thumbnails stop until a tenth of it is free again, so they don't stop and start.
    """

    def __init__(self, path: Path):
        self.path = path
        self.recent: list[list[float]] = []  # [when, bytes], oldest first
        self.until = 0.0  # no thumbnails until then
        try:
            if path.exists():
                saved = json.loads(path.read_text())
                self.recent = [[float(when), float(size)] for when, size in saved["recent"]]
                self.until = float(saved["until"])
        except ValueError, KeyError, TypeError:
            log.warning("The record of what the list downloaded couldn't be read")
            self.recent = [[time.time(), DOWNLOADS_PER_DAY / 2]]  # unknown, so assume half is used

    def resume(self) -> datetime | None:
        """When thumbnails carry on, if they have stopped."""
        now = time.time()
        if self.until > now + DAY:  # the clock was put back
            self.until = now + DAY
            self._save()
        return datetime.fromtimestamp(self.until, UTC) if self.until > now else None

    def _save(self) -> None:
        write_private(self.path, json.dumps({"recent": self.recent, "until": self.until}).encode())

    def record(self, size: int) -> None:
        now = time.time()
        # A time in the future means the clock was put back: count it as now.
        self.recent = [[min(when, now), n] for when, n in self.recent if when > now - DAY]
        self.recent.append([now, size])
        if len(self.recent) > 1000:  # join the oldest two, as if both were the later one
            (_, first), (when, second) = self.recent[:2]
            self.recent[:2] = [[when, first + second]]
        left = sum(n for _, n in self.recent)
        if left >= DOWNLOADS_PER_DAY and self.resume() is None:
            for when, n in self.recent:
                left -= n
                if left <= DOWNLOADS_PER_DAY * 0.9:
                    self.until = when + DAY
                    break
            log.warning("The list reached its daily download limit; no thumbnails until %s", self.resume())
        self._save()


def thumbnail_file(folder: Path, message_id: str, part: str) -> Path:
    return folder / f"{message_id}-{part}.jpg"


class Previews:
    def __init__(
        self,
        engine: Engine,
        reader: GmailReader,
        thumbnails: Path,
        on_ready: Callable[[list[Preview]], None],
        on_sign_in_expired: Callable[[], None] = lambda: None,
        busy: Callable[[], bool] = lambda: False,
        on_change: Callable[[], None] = lambda: None,
        load: Callable[[int], None] = lambda attachment_id: None,
    ):
        self.engine = engine
        self.reader = reader
        self.thumbnails = thumbnails
        self.on_ready = on_ready
        self.on_sign_in_expired = on_sign_in_expired
        self.busy = busy  # whether something else needs Gmail more than warming up does
        self.on_change = on_change  # thumbnails stopped for the day, or carried on
        self.load = load  # downloads a whole picture, and makes its thumbnail
        self.downloads = Downloads(thumbnails.with_name("thumbnail-downloads.json"))
        self._stopped = self.downloads.resume() is not None
        self._window: Window | None = None
        self._moved_at = 0.0  # when the window last changed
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
        if self._thread.is_alive():
            self._thread.join(timeout=30)

    def show(self, window: Window) -> None:
        """The person scrolled, or changed the list. Queued work for rows that have left is dropped."""
        with self._lock:
            self._window = window
            self._moved_at = time.monotonic()
        self._changed.set()

    # Choosing what to fetch next

    def _next(self) -> tuple[Priority, list[_Need]] | None:
        with self._lock:
            window, moved_at = self._window, self._moved_at
        if window is None:
            return None
        if needs := self._needs([*window.screen, *window.ahead, *window.behind]):
            self._on_screen = set(window.screen)
            return Priority.WINDOW, needs[:BATCH]
        # The window is filled in. Warm up once the person has stopped scrolling.
        if self.busy():
            return None
        if time.monotonic() - moved_at >= WARM_UP_AFTER and (needs := self._needs(window.later)):
            return Priority.WARM_UP, needs[:BATCH]
        return None

    def _large(self) -> int | None:
        """The next large picture on screen to download, once the person has stopped scrolling."""
        with self._lock:
            window, moved_at = self._window, self._moved_at
        if window is None or not window.pictures or time.monotonic() - moved_at < SETTLED:
            return None
        if self.downloads.resume() is not None:
            return None
        with Session(self.engine) as session:
            large = set(
                session.scalars(
                    select(Attachment.id).where(
                        Attachment.id.in_(window.pictures), Attachment.thumbnail == "large"
                    )
                )
            )
        return next((picture for picture in window.pictures if picture in large), None)

    def _needs(self, ids: list[str]) -> list[_Need]:
        if not ids:
            return []
        stopped = self.downloads.resume() is not None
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
                    if stopped or a.kind != "picture" or a.thumbnail is not None:
                        continue
                    jpeg = content.is_jpeg(a.content_type, a.name)
                    if not jpeg and a.size > content.WHOLE_PICTURE:
                        a.thumbnail = "large"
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
                self._tell_if_stopped()
                work = self._next()
                priority, needs = work or (None, [])
                on_screen = priority == Priority.WINDOW and any(n.id in self._on_screen for n in needs)
                if not on_screen and (picture := self._large()) is not None:
                    self._load(picture)
                    wait = RETRY_AFTER
                    continue
                if priority is None:
                    settling = time.monotonic() - self._moved_at < SETTLED
                    self._changed.wait(SETTLED if settling else WARM_UP_AFTER)
                    self._changed.clear()
                    continue
                if priority == Priority.WINDOW and not on_screen:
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

    def _tell_if_stopped(self) -> None:
        stopped = self.downloads.resume() is not None
        if stopped != self._stopped:
            self._stopped = stopped
            self.on_change()

    def _wait_out_pause(self) -> None:
        while (until := self.reader.paused_until) and not self._stop.is_set():
            self._stop.wait(min(CLOCK_CHECK, max(0.01, until.timestamp() - time.time())))

    def _load(self, picture: int) -> None:
        before = self.reader.received
        try:
            self.load(picture)
        finally:
            received = self.reader.received - before
            self.received += received
            self.downloads.record(received)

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
            finally:
                received = self.reader.received - before  # part of an answer counts too
                self.received += received
                self.downloads.record(received)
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
                        data = self._data(picture, parts)
                        note_picture(session, attachment, data, picture.whole)
                        attachment.thumbnail = self._thumbnail(message.id, picture, data)
            session.commit()
            return [self._preview(message) for message in saved]

    @staticmethod
    def _data(picture: _Picture, parts: dict[Section, bytes]) -> bytes:
        length = None if picture.whole else content.encoded_length(content.PICTURE_START, picture.encoding)
        return content.decode(parts.get(Section(picture.part, length), b""), picture.encoding, picture.whole)

    def _thumbnail(self, message_id: str, picture: _Picture, data: bytes) -> str | None:
        made = None
        if picture.whole:
            made = content.thumbnail(data)
        elif found := content.embedded_preview(data):
            made = content.thumbnail(*found)
        elif picture.size <= content.WHOLE_PICTURE:
            self._whole.add(picture.id)  # no preview in its start: the whole file is small enough
            return None
        else:
            return "large"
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
