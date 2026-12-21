"""Whole files and whole messages, downloaded from Gmail only when the person asks, and the caches' limits."""

import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, selectinload

from . import APP_NAME, content
from .database import Attachment, Message
from .imap import Section
from .previews import Preview, thumbnail_file
from .reader import GmailReader, Priority

log = logging.getLogger(__name__)

THUMBNAILS_LIMIT = 500_000_000  # bytes
FILES_LIMIT = 1_000_000_000
FILES_KEPT = 7 * 24 * 3600  # seconds a downloaded file is kept unopened


class NotFound(Exception):
    """The email or attachment isn't in the index (any more)."""


@dataclass(frozen=True)
class Download:
    path: Path
    media_type: str
    name: str


@dataclass(frozen=True)
class _Info:
    message_id: str
    uid: int
    part: str
    encoding: str
    kind: str
    thumbnail: str | None
    content_type: str
    name: str


def temporary_folder() -> Path:
    """Where files opened in the computer's apps go. Emptied when the app starts."""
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

    # Whole files

    def attachment(self, attachment_id: int) -> Download:
        """The whole file, downloading it if it isn't kept. Pictures a browser can't show come as JPEG."""
        info = self._info(attachment_id)
        path = self._original(info)
        if info.kind == "picture":
            if info.thumbnail != "ready":
                self._thumbnail_from(path, attachment_id)
            if info.content_type not in content.BROWSER_PICTURES:
                converted = path.with_name(path.name + ".jpg")
                if not converted.exists() and (jpeg := content.as_jpeg(path.read_bytes())):
                    converted.write_bytes(jpeg)
                if converted.exists():
                    _touch(converted)
                    return Download(converted, "image/jpeg", Path(info.name).stem + ".jpg")
        return Download(path, info.content_type, info.name)

    def open_in_app(self, attachment_id: int) -> None:
        """Download a file and open it in the computer's app for it."""
        info = self._info(attachment_id)
        target = self.temporary / str(attachment_id) / _safe_name(info.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self._original(info), target)
        self.opener(target)

    def _info(self, attachment_id: int) -> _Info:
        with Session(self.engine) as session:
            a = session.get(Attachment, attachment_id, options=[selectinload(Attachment.message)])
            if a is None:
                raise NotFound()
            name = a.name or _unnamed(a.content_type)
            return _Info(
                a.message_id, a.message.uid, a.part, a.encoding, a.kind, a.thumbnail, a.content_type, name
            )

    def _original(self, info: _Info) -> Path:
        """The file as it was attached, downloaded once and kept."""
        path = self.folder / f"{info.message_id}-{info.part}"
        if not path.exists():
            section = Section(info.part)
            found = self.reader.call(Priority.ASKED, lambda m: m.parts([info.uid], [section]))
            data = found.get(info.uid, {}).get(section)
            if data is None:
                raise NotFound()
            self.folder.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(path.name + ".part")
            temporary.write_bytes(content.decode(data, info.encoding))
            temporary.replace(path)
        _touch(path)
        return path

    def _thumbnail_from(self, path: Path, attachment_id: int) -> None:
        """Opening a picture whose start had no preview makes its thumbnail from the whole file."""
        made = content.thumbnail(path.read_bytes())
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
        path = self.folder / f"{message_id}.txt"
        if path.exists():
            _touch(path)
            return path.read_text()
        with Session(self.engine) as session:
            message = session.get(Message, message_id, options=[selectinload(Message.text_parts)])
            if message is None:
                raise NotFound()
            parts = sorted(message.text_parts, key=lambda t: t.subtype != "plain")
            if not parts:
                return ""
            uid, text = message.uid, parts[0]
            part, subtype, charset, encoding = text.part, text.subtype, text.charset, text.encoding
        found = self.reader.call(Priority.ASKED, lambda m: m.parts([uid], [Section(part)]))
        data = found.get(uid, {}).get(Section(part), b"")
        result = content.message_text(data, subtype, charset, encoding)
        self.folder.mkdir(parents=True, exist_ok=True)
        path.write_text(result)
        return result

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
            # <message>-<part>, <message>-<part>.jpg (converted to JPEG) or <message>.txt. Parts have dots.
            key = path.name.removesuffix(".jpg").removesuffix(".txt")
            return key in parts or key in messages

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


def clear_temporary_folder() -> None:
    shutil.rmtree(temporary_folder(), ignore_errors=True)


def _remove(folder: Path, useful: Callable[[Path], bool], max_age: float | None, limit: int) -> int:
    """Remove files that aren't useful or are too old, then the least recently used past the limit."""
    if not folder.is_dir():
        return 0
    removed, kept = 0, []
    now = time.time()
    for path in folder.iterdir():
        if not path.is_file():
            continue
        stat = path.stat()
        if not useful(path) or (max_age is not None and now - stat.st_mtime > max_age):
            path.unlink(missing_ok=True)
            removed += 1
        else:
            kept.append((stat.st_mtime, stat.st_size, path))
    total = sum(size for _, size, _ in kept)
    for _, size, path in sorted(kept):
        if total <= limit:
            break
        path.unlink(missing_ok=True)
        total -= size
        removed += 1
    return removed


def _touch(path: Path) -> None:
    """Record that a cached file was used, for the least-recently-used limits."""
    path.touch()


def _unnamed(content_type: str) -> str:
    kind = content_type.partition("/")[0]
    return {"image": "picture", "video": "video", "audio": "sound"}.get(kind, "file")


def _safe_name(name: str) -> str:
    """A file name that is safe on every system: no folders, no characters Windows refuses."""
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", Path(name).name).strip(" .")
    return cleaned[:150] or "file"
