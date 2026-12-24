"""Whole files and whole messages, downloaded from Gmail only when the person asks, and the caches' limits."""

import contextlib
import imaplib
import logging
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, selectinload

from . import APP_NAME, content
from .database import SENT, Attachment, Message
from .imap import Section, is_whole
from .previews import Preview, thumbnail_file
from .reader import GmailReader, Priority
from .records import note_picture

log = logging.getLogger(__name__)

THUMBNAILS_LIMIT = 500_000_000  # bytes
FILES_LIMIT = 1_000_000_000
FILES_KEPT = 7 * 24 * 3600  # seconds a downloaded file is kept unopened
CHECKED = ".checked"  # the ending of a kept file that is certain to be what was attached
IN_USE = 600  # seconds: tidying leaves files written or used this recently, such as a download under way


class NotFound(Exception):
    """The email or attachment isn't in the index (any more)."""


@dataclass(frozen=True)
class Download:
    path: Path
    media_type: str
    name: str


@dataclass(frozen=True)
class Original:
    path: Path
    name: str
    sender: str
    sent: bool  # by the person
    date: datetime


@dataclass(frozen=True)
class _Info:
    message_id: str
    uid: int
    part: str
    encoding: str
    size: int
    kind: str
    thumbnail: str | None
    content_type: str
    name: str


def temporary_folder() -> Path:
    """Where files opened in the computer's apps go, for a week or, if changed there, for good."""
    return Path(tempfile.gettempdir()) / APP_NAME


def open_with_system(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=False)
    else:
        subprocess.run(["xdg-open", str(path)], check=False)


class Files:
    def __init__(
        self,
        engine: Engine,
        reader: GmailReader,
        account_folder: Path,
        on_preview: Callable[[list[Preview]], None] = lambda previews: None,
        opener: Callable[[Path], None] = open_with_system,
        temporary: Path | None = None,
    ):
        self.engine = engine
        self.reader = reader
        self.thumbnails = account_folder / "thumbnails"
        self.folder = account_folder / "files"
        self.on_preview = on_preview
        self.opener = opener
        self.temporary = temporary or temporary_folder()
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}  # one per file, so each downloads once

    # Thumbnails

    def thumbnail(self, attachment_id: int) -> Path:
        with Session(self.engine) as session:
            attachment = session.get(Attachment, attachment_id)
            if attachment is None or attachment.thumbnail != "ready":
                raise NotFound()
            path = thumbnail_file(self.thumbnails, attachment.message_id, attachment.part)
        if not path.exists():
            raise NotFound()
        _touch(path)
        return path

    def load_thumbnail(self, attachment_id: int) -> None:
        """Download a whole picture to make its thumbnail. The picture is kept too, for when it's opened."""
        info = self._info(attachment_id)
        if info.kind != "picture":
            raise NotFound()
        if info.thumbnail == "ready":
            return
        try:
            made = content.thumbnail(self._original(attachment_id, info).read_bytes())
        except imaplib.IMAP4.abort:
            raise  # the connection failed: it can be tried again
        except (NotFound, ValueError, imaplib.IMAP4.error) as error:
            log.warning("A picture couldn't be downloaded for its thumbnail: %r", error)
            made = None
        self._save_thumbnail(made, attachment_id)

    # Whole files

    def attachment(self, attachment_id: int) -> Download:
        """The whole file, downloading it if it isn't kept. Pictures a browser can't show come as JPEG."""
        info = self._info(attachment_id)
        path = self._original(attachment_id, info)
        if info.kind == "picture":
            if info.thumbnail != "ready":
                self._save_thumbnail(content.thumbnail(path.read_bytes()), attachment_id)
            if info.content_type not in content.BROWSER_PICTURES:
                converted = path.with_name(path.name + ".jpg")
                with contextlib.suppress(ValueError):  # not a picture Pillow can read
                    self._keep(converted, lambda: _as_jpeg(path))
                    return Download(converted, "image/jpeg", Path(info.name).stem + ".jpg")
        if info.kind == "video" and not info.content_type.startswith("video/"):
            # Sent as a plain file, such as an .mp4 marked application/octet-stream.
            guessed = mimetypes.guess_type(info.name)[0]
            if guessed and guessed.startswith("video/"):
                return Download(path, guessed, info.name)
        return Download(path, info.content_type, info.name)

    def open_in_app(self, attachment_id: int) -> None:
        """Download a file and open it in the computer's app for it."""
        info = self._info(attachment_id)
        # A folder of its own, so it never replaces one that is open, maybe with changes, in another app.
        original, when = self._original(attachment_id, info), round(time.time())
        target = self.temporary / f"{when}-{uuid.uuid4().hex}" / safe_name(info.name)
        target.parent.mkdir(parents=True)
        shutil.copyfile(original, target)
        mark_as_downloaded(target)
        # The same time as in the folder's name, so that any other time means that the person changed it.
        os.utime(target, (when, when))
        self.opener(target)

    def original(self, attachment_id: int) -> Original:
        """A file exactly as it was attached, to save on the person's computer."""
        info = self._info(attachment_id)
        with Session(self.engine) as session:
            message = session.get(Message, info.message_id, options=[selectinload(Message.labels)])
            if message is None:
                raise NotFound()
            sender = message.sender_name or message.sender_address
            sent, date = any(label.label == SENT for label in message.labels), message.date
        return Original(self._original(attachment_id, info), info.name, sender, sent, date)

    def _info(self, attachment_id: int) -> _Info:
        with Session(self.engine) as session:
            a = session.get(Attachment, attachment_id, options=[selectinload(Attachment.message)])
            if a is None:
                raise NotFound()
            name = a.name or unnamed(a.content_type)
            return _Info(
                message_id=a.message_id,
                uid=a.message.uid,
                part=a.part,
                encoding=a.encoding,
                size=a.size,
                kind=a.kind,
                thumbnail=a.thumbnail,
                content_type=a.content_type,
                name=name,
            )

    def _original(self, attachment_id: int, info: _Info) -> Path:
        """The file as it was attached, downloaded once and kept."""
        # Earlier versions kept files without the ending, before checking that they were whole and exact.
        path = self.folder / f"{info.message_id}-{info.part}{CHECKED}"

        def download() -> bytes:
            data = self._part(info.uid, info.part, whole_from=info.message_id)
            decoded = content.decode_exactly(data, info.encoding)
            # The person may save it and then remove the original, so a file that may be wrong isn't kept.
            if decoded is None or (info.size and not decoded):
                raise content.Uncertain(f"part {info.part} could not be decoded")
            if info.kind == "picture":
                self._note(attachment_id, decoded)
            return decoded

        self._keep(path, download)
        return path

    def _note(self, attachment_id: int, data: bytes) -> None:
        with Session(self.engine) as session:
            if attachment := session.get(Attachment, attachment_id):
                note_picture(session, attachment, data, whole=True)
                session.commit()

    def _part(self, uid: int, part: str, whole_from: str | None = None) -> bytes:
        """A part as stored.

        With `whole_from`, an email's ID, it is from that email or raises NotFound: Gmail may have
        renumbered All Mail since the scan, giving the number to another. And it raises Uncertain unless
        the part is as long as Gmail says.
        """
        section = Section(part)
        outline = None
        if whole_from:
            outline = self.reader.call(Priority.ASKED, lambda m: m.outlines([uid])).get(uid)
            if outline is None or outline.id != whole_from:
                raise NotFound()
        data = self.reader.call(Priority.ASKED, lambda m: m.parts([uid], [section])).get(uid, {}).get(section)
        if data is None:
            raise NotFound()
        if outline and not is_whole(data, outline.sizes.get(part)):
            raise content.Uncertain(f"part {part} isn't as long as Gmail says")
        return data

    def _keep(self, path: Path, download: Callable[[], bytes]) -> None:
        """Download a file once and keep it. Asked for twice at once, it is still downloaded once."""
        with self._guard:
            lock = self._locks.setdefault(path.name, threading.Lock())
        with lock:
            if not path.exists():
                data = download()
                self.folder.mkdir(parents=True, exist_ok=True)
                temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.part")
                temporary.write_bytes(data)
                temporary.replace(path)
        _touch(path)

    def _save_thumbnail(self, made: bytes | None, attachment_id: int) -> None:
        """Keep and show a thumbnail made from a whole picture, or that none can be made."""
        with Session(self.engine) as session:
            attachment = session.get(Attachment, attachment_id)
            if attachment is None:
                return
            if made:
                self.thumbnails.mkdir(parents=True, exist_ok=True)
                thumbnail_file(self.thumbnails, attachment.message_id, attachment.part).write_bytes(made)
            attachment.thumbnail = "ready" if made else "none"
            message_id = attachment.message_id
            session.commit()
            message = session.get(Message, message_id, options=[selectinload(Message.attachments)])
            self.on_preview(
                [
                    Preview(
                        id=message.id,
                        text_start=message.text_start,
                        thumbnails={a.id: a.thumbnail for a in message.attachments},
                    )
                ]
            )

    # The whole message text

    def message_text(self, message_id: str) -> str:
        """The message's text as plain text. An email's HTML is never shown as a page."""
        with Session(self.engine) as session:
            message = session.get(Message, message_id, options=[selectinload(Message.text_parts)])
            if message is None:
                raise NotFound()
            parts = sorted(message.text_parts, key=lambda t: t.subtype != "plain")
            if not parts:
                return ""
            uid, text = message.uid, parts[0]
            part, subtype, charset, encoding = text.part, text.subtype, text.charset, text.encoding
        path = self.folder / f"{message_id}.txt"
        self._keep(
            path,
            lambda: content.message_text(self._part(uid, part), subtype, charset, encoding).encode(),
        )
        return path.read_text(encoding="utf-8")

    # Keeping the caches in bounds

    def tidy(self) -> None:
        """Remove what's no longer useful, and keep each cache under its limit. Never touches Gmail."""
        with Session(self.engine) as session:
            parts = {f"{m}-{p}" for m, p in session.execute(select(Attachment.message_id, Attachment.part))}
            messages = set(session.scalars(select(Message.id)))
        removed_thumbnails = _remove(
            self.thumbnails, lambda path: path.stem in parts, max_age=None, limit=THUMBNAILS_LIMIT
        )

        def useful(path: Path) -> bool:
            # <message>-<part>.checked, the same with .jpg (converted to JPEG), or <message>.txt.
            name = path.name.removesuffix(".jpg")
            if name.endswith(CHECKED):
                return name.removesuffix(CHECKED) in parts
            return name.endswith(".txt") and name.removesuffix(".txt") in messages

        _remove(self.folder, useful, max_age=FILES_KEPT, limit=FILES_LIMIT)
        with Session(self.engine) as session:
            # A thumbnail removed for space is fetched again when its row comes back into view.
            ready = session.scalars(select(Attachment).where(Attachment.thumbnail == "ready"))
            for attachment in ready:
                if not thumbnail_file(self.thumbnails, attachment.message_id, attachment.part).exists():
                    attachment.thumbnail = None
            session.commit()
        if removed_thumbnails:
            log.info("Removed %d thumbnails", removed_thumbnails)


def clear_opened_files(folder: Path | None = None) -> None:
    """Delete the files opened in the computer's apps over a week ago, except those the person changed."""
    for opened in (folder or temporary_folder()).glob("*-*"):
        with contextlib.suppress(OSError, ValueError):
            when = int(opened.name.partition("-")[0])
            changed = any(path.stat().st_mtime != when for path in opened.rglob("*"))
            if time.time() - when > FILES_KEPT and not changed:
                shutil.rmtree(opened, ignore_errors=True)


def _remove(folder: Path, useful: Callable[[Path], bool], max_age: float | None, limit: int) -> int:
    """Remove files that aren't useful or are too old, then the least recently used past the limit."""
    if not folder.is_dir():
        return 0
    removed, kept = 0, []
    now = time.time()
    for path in folder.iterdir():
        try:
            stat = path.stat()
        except OSError:
            continue  # gone meanwhile
        if not path.is_file() or now - stat.st_mtime < IN_USE:
            continue  # being downloaded, or just used: leave it
        if not useful(path) or (max_age is not None and now - stat.st_mtime > max_age):
            removed += _unlink(path)
        else:
            kept.append((stat.st_mtime, stat.st_size, path))
    total = sum(size for _, size, _ in kept)
    for _, size, path in sorted(kept):
        if total <= limit:
            break
        removed += _unlink(path)
        total -= size
    return removed


def _unlink(path: Path) -> int:
    """Remove a file, unless the system won't (on Windows, one that is open). 1 if removed."""
    try:
        path.unlink(missing_ok=True)
        return 1
    except OSError as error:
        log.info("Couldn't remove a file: %r", error)
        return 0


def _touch(path: Path) -> None:
    """Record that a cached file was used, for the least-recently-used limits."""
    path.touch()


def unnamed(content_type: str) -> str:
    """What to call a file without a name, with the ending that tells the computer how to open it."""
    kind = content_type.partition("/")[0]
    name = {"image": "picture", "video": "video", "audio": "sound", "message": "email"}.get(kind, "file")
    return name + (mimetypes.guess_extension(content_type) or "")


def _as_jpeg(path: Path) -> bytes:
    jpeg = content.as_jpeg(path.read_bytes())
    if jpeg is None:
        raise ValueError("not a picture Pillow can read")
    return jpeg


LONGEST_NAME = 100  # Windows allows 260 characters for a file and all its folders
_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.IGNORECASE)


def safe_name(name: str) -> str:
    """A file name that is safe on every system: no folders, no characters or names Windows refuses."""
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", Path(name).name).strip(" .")
    if len(cleaned) > LONGEST_NAME:
        ending = Path(cleaned).suffix[:20]  # kept, or the computer wouldn't know what the file is
        cleaned = cleaned[: LONGEST_NAME - len(ending)].strip(" .") + ending
    if _WINDOWS_RESERVED.match(cleaned):
        cleaned = "_" + cleaned
    return cleaned or "file"


def mark_as_downloaded(path: Path) -> None:
    """Mark a file as come from the internet, as browsers do, so the system checks it before running it.

    An attachment could be a program or script. Without the mark, opening it runs it with no warning:
    macOS's Gatekeeper and Windows' SmartScreen look only at files that carry it.
    """
    try:
        if sys.platform == "darwin":
            value = f"0081;{int(time.time()):x};{APP_NAME};"
            subprocess.run(["xattr", "-w", "com.apple.quarantine", value, str(path)], check=True)
        elif sys.platform == "win32":
            with open(f"{path}:Zone.Identifier", "w") as stream:
                stream.write("[ZoneTransfer]\r\nZoneId=3\r\n")
    except (OSError, subprocess.CalledProcessError) as error:
        log.warning("Couldn't mark a file as downloaded: %r", error)
