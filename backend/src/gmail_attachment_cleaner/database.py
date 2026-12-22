"""Each account's local index: one SQLite database per account."""

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from alembic import command
from alembic.config import Config
from sqlalchemy import (
    BigInteger,
    ColumnElement,
    DateTime,
    Engine,
    ForeignKey,
    String,
    TypeDecorator,
    and_,
    case,
    create_engine,
    event,
    func,
    or_,
    select,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

MIGRATIONS = Path(__file__).parent / "migrations"
SENT, DRAFT = "\\Sent", "\\Draft"  # Gmail's own labels, as IMAP names them


class UtcDateTime(TypeDecorator):
    """A time in UTC. SQLite has no time zones, so the zone is removed going in and added coming out."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return value.astimezone(UTC).replace(tzinfo=None) if value is not None else None

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=UTC) if value is not None else None


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UtcDateTime}


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String, primary_key=True)  # the Gmail API message ID
    uid: Mapped[int] = mapped_column(unique=True)  # the IMAP UID in All Mail
    thread_id: Mapped[str] = mapped_column(index=True)
    date: Mapped[datetime] = mapped_column(index=True)
    sender_name: Mapped[str]
    sender_address: Mapped[str] = mapped_column(index=True)
    subject: Mapped[str]
    size: Mapped[int] = mapped_column(index=True)
    read: Mapped[bool]
    # The start of the message's text, once fetched from Gmail: "" if it has none, None until fetched.
    text_start: Mapped[str | None]

    attachments: Mapped[list[Attachment]] = relationship(
        back_populates="message", cascade="all, delete-orphan", passive_deletes=True, order_by="Attachment.id"
    )
    labels: Mapped[list[MessageLabel]] = relationship(cascade="all, delete-orphan", passive_deletes=True)
    text_parts: Mapped[list[TextPart]] = relationship(cascade="all, delete-orphan", passive_deletes=True)
    recipients: Mapped[list[Recipient]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="Recipient.position"
    )


type Kind = Literal["picture", "video", "document", "other"]

_PICTURES = {"jpg", "jpeg", "png", "gif", "heic", "heif", "webp", "bmp", "tif", "tiff"}
_VIDEOS = {"mp4", "mov", "m4v", "avi", "mkv", "3gp", "webm", "wmv", "mpg", "mpeg"}
_DOCUMENTS = {
    *("pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp", "rtf"),
    *("txt", "csv", "pages", "numbers", "key"),
}
_DOCUMENT_TYPES = ("application/pdf", "application/msword", "application/rtf", "text/")
_DOCUMENT_PREFIXES = ("application/vnd.openxmlformats-officedocument.", "application/vnd.ms-")


def kind_of(content_type: str, name: str) -> Kind:
    """What sort of file an attachment is, for the File type filter and its tile."""
    extension = name.rpartition(".")[2].lower() if "." in name else ""
    if content_type.startswith("image/") or extension in _PICTURES:
        return "picture"
    if content_type.startswith("video/") or extension in _VIDEOS:
        return "video"
    if (
        content_type.startswith(_DOCUMENT_TYPES)
        or content_type.startswith(_DOCUMENT_PREFIXES)
        or content_type.startswith("application/vnd.oasis.opendocument.")
        or extension in _DOCUMENTS
    ):
        return "document"
    return "other"


PHOTO_TYPES = ("image/jpeg", "image/jpg", "image/pjpeg", "image/heic", "image/heif")
PHOTO_NAMES = (".jpg", ".jpeg", ".heic", ".heif")
SMALL_PHOTO = 300_000  # bytes: below this there is little to gain, and it's often a signature's logo


class Attachment(Base):
    __tablename__ = "attachments"
    # IDs are never reused: the browser keeps thumbnails by their ID for a year.
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[str] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), index=True)
    part: Mapped[str]  # the IMAP part number
    name: Mapped[str]
    content_type: Mapped[str]
    kind: Mapped[str]  # see kind_of
    size: Mapped[int]  # of the file itself
    inline: Mapped[bool]
    encoding: Mapped[str]  # Content-Transfer-Encoding, needed to unpack a download
    # "ready" once a thumbnail is saved, "none" if one can't be made without the whole file, None until tried.
    thumbnail: Mapped[str | None]

    message: Mapped[Message] = relationship(back_populates="attachments")

    @hybrid_property
    def stored(self) -> int:
        """The space it takes in Gmail. Base64 stores 57 bytes as a line of 78."""
        return self.size * 78 // 57 if self.encoding == "base64" else self.size

    @stored.inplace.expression
    @classmethod
    def _stored(cls) -> ColumnElement[int]:
        return case((cls.encoding == "base64", cls.size * 78 // 57), else_=cls.size)

    @hybrid_property
    def shrinkable(self) -> bool:
        """Whether Downsize is tried on it: a JPEG or HEIC, by its label, that isn't small already."""
        photo = self.content_type in PHOTO_TYPES or self.name.lower().endswith(PHOTO_NAMES)
        return photo and self.size > SMALL_PHOTO

    @shrinkable.inplace.expression
    @classmethod
    def _shrinkable(cls) -> ColumnElement[bool]:
        names = (func.lower(cls.name).endswith(name) for name in PHOTO_NAMES)
        return and_(or_(cls.content_type.in_(PHOTO_TYPES), *names), cls.size > SMALL_PHOTO)


class Recipient(Base):
    """Who a message went to, so sent emails can show and be found by their recipients."""

    __tablename__ = "recipients"

    message_id: Mapped[str] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    field: Mapped[str]  # "to", "cc" or "bcc"
    name: Mapped[str]
    address: Mapped[str] = mapped_column(index=True)


class TextPart(Base):
    """A part holding the message's own text, so its start can be fetched without the attachments."""

    __tablename__ = "text_parts"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[str] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), index=True)
    part: Mapped[str]  # the IMAP part number
    subtype: Mapped[str]  # "plain" or "html"
    charset: Mapped[str]
    encoding: Mapped[str]
    size: Mapped[int]  # as stored, encoded


class MessageLabel(Base):
    __tablename__ = "message_labels"

    message_id: Mapped[str] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True)
    label: Mapped[str] = mapped_column(primary_key=True, index=True)


class Decision(Base):
    """What the person decided about an email. An email with no row here is Unreviewed.

    Kept by Gmail's message ID and not linked to the messages table, because scans delete and add those
    rows and the decision must outlive that.
    """

    __tablename__ = "decisions"

    message_id: Mapped[str] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(index=True)  # "keep", "remove" or "downsize", or "failed" by a run
    marked_at: Mapped[datetime]
    reason: Mapped[str | None]  # why it failed: see marks.Reason
    settings: Mapped[str | None]  # JSON: for "downsize", its options.DownsizeSettings


class Run(Base):
    """One time the queue was run. Like decisions, never dropped by a scan or a migration."""

    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    ended: Mapped[str | None]  # see runner.End
    total: Mapped[int]  # emails queued when it started
    options: Mapped[str | None]  # JSON: the options.Options it started with
    # When the person confirmed it: later than a decision, or the run doesn't act on that. One that carries
    # on from another run has that run's time.
    confirmed_at: Mapped[datetime | None]
    # When the rest carry on in a new run, if the day's allowance ran out. None once that's settled.
    carry_on_at: Mapped[datetime | None]


class Cleaned(Base):
    """An email a run worked on, and the step it reached: written down before each change to Gmail, so the
    app always knows what was in progress. Holds what History shows, because the index no longer has it."""

    __tablename__ = "cleaned"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"), index=True)
    state: Mapped[str] = mapped_column(index=True)  # see runner.State
    reason: Mapped[str | None]  # why it failed, or "check" if the copy kept was never found to match
    mark: Mapped[str]  # in the copy's header, so the app recognises its own copy
    message_id: Mapped[str] = mapped_column(index=True)  # the original
    copy_id: Mapped[str | None]
    message_id_header: Mapped[str | None]
    thread_id: Mapped[str]
    labels: Mapped[str]  # JSON: the original's label IDs
    date: Mapped[datetime]
    sender_name: Mapped[str]
    sender_address: Mapped[str]
    subject: Mapped[str]
    size: Mapped[int]  # of the original
    copy_size: Mapped[int]
    files: Mapped[str]  # JSON: [name, size] of each file removed, or [name, size, new size] if made smaller
    cleaned_at: Mapped[datetime | None]  # when the original went to Trash
    action: Mapped[str] = mapped_column(server_default="remove")  # or "downsize"
    settings: Mapped[str | None]  # for "downsize", the decision's, so that the copy can be built again
    saved: Mapped[str | None]  # JSON: [part, path, size] of each file saved to the computer first


class FileFacts(Base):
    """What the app learned about a file: every file of every email cleaned, and every picture read.

    Kept for good, so that the app can be improved from a mailbox without downloading it again: see
    report.py. Never dropped by a scan or a migration. Not linked to the messages table, which loses an
    email once it's cleaned.
    """

    __tablename__ = "file_facts"

    message_id: Mapped[str] = mapped_column(primary_key=True)
    part: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    content_type: Mapped[str]  # as labelled
    kind: Mapped[str]
    size: Mapped[int]
    stored: Mapped[int]  # the space it takes in Gmail
    inline: Mapped[bool]
    # For a picture that was read, what it really is: see content.Look. None until then.
    format: Mapped[str | None]
    width: Mapped[int | None]
    height: Mapped[int | None]
    mode: Mapped[str | None]
    holds: Mapped[str | None]  # JSON
    # For a picture that Downsize was tried on. `new_size` is None if it was left alone: `why` says why.
    megapixels: Mapped[int | None]
    quality: Mapped[int | None]
    new_size: Mapped[int | None]
    why: Mapped[str | None]  # see shrink.Why
    seconds: Mapped[float | None]


class Transfer(Base):
    """What was downloaded and uploaded in ten minutes, one way, for one purpose. Kept for good."""

    __tablename__ = "transfers"

    began: Mapped[datetime] = mapped_column(primary_key=True)
    way: Mapped[str] = mapped_column(primary_key=True)  # see records.Way
    purpose: Mapped[str] = mapped_column(primary_key=True)  # see records.Purpose
    received: Mapped[int]
    sent: Mapped[int]


class PushBack(Base):
    """A time Google asked the app to slow down, and what it had used by then. Kept for good."""

    __tablename__ = "push_backs"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime]
    way: Mapped[str]
    answer: Mapped[str]  # what Google said
    until: Mapped[datetime]  # when the app may go on
    # JSON: bytes [received, sent] by way, in the "hour" and the "day" before
    used: Mapped[str]
    units: Mapped[int | None]  # of the API's allowance, in the minute before


class SavedView(Base):
    """A named set of filters the person saved."""

    __tablename__ = "saved_views"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    filters: Mapped[str]  # JSON


class Remembered(Base):
    """Where the person was in the interface (filters, sort, place in the list), as JSON by name."""

    __tablename__ = "remembered"

    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str]


class Scan(Base):
    __tablename__ = "scans"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    uidvalidity: Mapped[int]
    # All Mail's HIGHESTMODSEQ when the scan started, so the next scan can ask only for what changed since.
    highest_modseq: Mapped[int | None] = mapped_column(BigInteger)


def among(column, ids: Iterable[str]) -> ColumnElement[bool]:
    """The column is one of these IDs, however many: as one JSON value, past SQLite's limit on values."""
    values = func.json_each(json.dumps(list(ids))).table_valued("value")
    return column.in_(select(values.c.value))


def open_database(path: Path) -> Engine:
    """Open an account's database, creating it or bringing its structure up to date."""
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _configure(connection, _record):
        cursor = connection.cursor()
        # WAL lets the interface read while a scan writes.
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    migrate(engine)
    return engine


def migrate(engine: Engine) -> None:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
