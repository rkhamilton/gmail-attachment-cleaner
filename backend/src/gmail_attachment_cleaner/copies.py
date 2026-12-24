"""The copies that replace emails: reading what they need from Gmail, building them, and checking them.

What an email's copy is made of comes from rebuild.py. When it is added, and what happens to the original,
is up to cleaner.py.

An email whose files are only removed is never downloaded, apart from its text. One whose photos and videos
are made smaller, or whose files are saved first, is downloaded whole through the API, and kept on the disk
until it is done, so an interruption never downloads it twice. So is each video made smaller, which takes too
long to do again whenever the copy is compared.
"""

import imaplib
import json
import logging
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email import message_from_bytes
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, selectinload

from .compare import lost
from .database import Cleaned, Message
from .email_parts import MARKER, Email, sections
from .files import unnamed
from .gmail import Gmail, Info
from .imap import Attachment, Outline, Section, header_end
from .marks import Reason
from .options import DownsizeSettings, Options
from .reader import GmailReader, Priority
from .rebuild import Built, Smaller, with_smaller, without_attachments
from .records import note_downsized
from .safety import CannotRebuild
from .saving import SPARE, DiskProblem
from .shrink import LeftAlone, shrink
from .storage import write_private
from .video import shrink_video

log = logging.getLogger(__name__)

SAME_DATE = timedelta(hours=1)
# Kept as the reason while a copy that Gmail put in another conversation is replaced. Seen once in seven
# copies on the test account, and the same copy added again went to the right one.
MISPLACED = "conversation"
HEADERS = (
    *("From", "To", "Cc", "Bcc", "Reply-To", "Subject", "Date", "In-Reply-To", "References"),
    *("MIME-Version", "Content-Type", "Content-Transfer-Encoding"),  # without which it can't be read
)

type Action = Literal["remove", "downsize"]


class Failure(Exception):
    """This email can't be cleaned or put back, and is left as it was."""

    def __init__(self, reason: Reason):
        super().__init__(reason)
        self.reason: Reason = reason


class NothingSmaller(Exception):
    """None of the email's photos and videos came out smaller, so it stays as it is. Not a failure."""

    def __init__(self, reason: Reason):
        super().__init__(reason)
        self.reason: Reason = reason


@dataclass(frozen=True)
class Job:
    """What to do to one email, and the mark that its copy carries."""

    message_id: str
    mark: str
    downsize: DownsizeSettings | None = None  # None to remove its files
    options: Options = Options()

    @property
    def whole(self) -> bool:
        """Whether it takes the whole email, files included."""
        return self.downsize is not None or self.options.save


@dataclass(frozen=True)
class File:
    part: str
    name: str
    data: bytes


@dataclass
class _Indexed:
    """An email as the index has it."""

    uid: int
    size: int
    files: list[tuple[str, int]]  # part and size of each attachment in the index
    photos: set[str]  # the parts that Downsize is tried on
    videos: set[str]


class Copies:
    """Reads the parts of emails that are kept, several emails at a time, and builds their copies.

    Making a video smaller can take minutes. `check` is called often meanwhile, and while a photo is checked
    for damage. What it raises ends that. `on_video` is told when a video begins and ends.
    """

    def __init__(
        self,
        engine: Engine,
        reader: GmailReader,
        gmail: Gmail,
        check: Callable[[], None] = lambda: None,
        on_video: Callable[[bool], None] = lambda making: None,
    ):
        self.engine = engine
        self.reader = reader
        self.gmail = gmail
        self.check = check
        self.on_video = on_video
        self.folder = gmail.folder / "cleaning"
        self._found: dict[str, Email] = {}  # an email's contents never change
        # The latest that took a whole email:
        self._outline: Outline | None = None
        self._built: tuple[Job, Built] | None = None

    def says(self, message_id: str) -> str:
        """What an email will say without its files, for the person to see beforehand."""
        email = self._pieces(message_id, [], Priority.ASKED)
        try:
            return without_attachments(email, "preview").text
        except CannotRebuild as cannot:
            raise Failure(cannot.reason) from None

    def build(self, job: Job, upcoming: list[str] | None = None) -> Built:
        """The copy. The same job always gives the same one, so it can be built again to compare."""
        if self._built and self._built[0] == job:
            return self._built[1]
        if job.whole:
            email = self._whole(job.message_id)
        else:
            email = self._pieces(job.message_id, upcoming or [], Priority.RUN)
        try:
            if job.downsize:
                built = with_smaller(email, self._smaller(email, job.downsize), job.mark)
            else:
                built = without_attachments(email, job.mark)
        except CannotRebuild as cannot:
            raise Failure(cannot.reason) from None
        if problem := lost(email, built):
            log.error("A copy would have lost something of its original: %s", problem)
            raise Failure("check")
        if job.whole:
            self._built = (job, built)
        return built

    def originals(self, job: Job) -> list[File]:
        """The files that the copy no longer has, or has smaller, as they were."""
        email = self._whole(job.message_id)
        changed = {file.part for file in self.build(job).files}
        return [
            File(a.part, a.name or unnamed(a.content_type), _contents(email, a))
            for a in email.outline.attachments
            if a.part in changed
        ]

    def has(self, message_id: str) -> bool:
        """Whether the whole email is downloaded already."""
        return self._file(message_id).exists()

    def clear(self) -> None:
        """Remove what was downloaded and made, once its email is done."""
        self._built = None
        if self.folder.is_dir():
            for path in self.folder.iterdir():
                try:
                    if path.is_dir():  # a video's, if the app ended while making it
                        shutil.rmtree(path)
                    else:
                        path.unlink(missing_ok=True)
                except OSError as error:
                    log.info("Couldn't remove a download: %r", error)

    # Whole emails

    def _file(self, message_id: str):
        return self.folder / f"{message_id}.eml"

    def _whole(self, message_id: str) -> Email:
        """All of an email. What Gmail describes over IMAP is still what decides which part is which."""
        if self._outline is None or self._outline.id != message_id:
            indexed = self._index([message_id]).get(message_id)
            outlines = self._outlines([indexed.uid], Priority.RUN) if indexed else {}
            if not outlines:
                raise Failure("unreadable" if indexed else "changed")
            self._outline = outlines[indexed.uid]
        size = self._check(message_id, self._outline).size
        path = self._file(message_id)
        raw = path.read_bytes() if path.exists() else b""
        if len(raw) != size:
            answer = self.gmail.raw(message_id, size)
            if answer is None:
                raise Failure("changed")
            raw = answer[1]
            if len(raw) != size:
                log.warning("Gmail sent %d bytes of an email of %d", len(raw), size)
                raise Failure("unreadable")
            _keep(path, raw)
        email = Email.from_raw(self._outline, raw)
        if not email.agrees():
            log.warning("An email's parts aren't as Gmail describes them")
            raise Failure("unreadable")
        return email

    def _smaller(self, email: Email, settings: DownsizeSettings) -> dict[str, Smaller]:
        message_id = email.outline.id
        indexed = self._index([message_id])[message_id]
        if "" not in email.outline.groups:  # an email that is one file has nowhere for a note
            raise NothingSmaller("unshrinkable")
        smaller, reasons = {}, set()
        for a in email.outline.attachments:
            if a.part not in indexed.photos | indexed.videos:
                continue
            video = a.part in indexed.videos
            make = self._video if video else self._photo
            try:
                data = _contents(email, a)
                smaller[a.part] = Smaller(make(message_id, a.part, data, settings), len(data), video)
            except LeftAlone as left:
                reasons.add(left.why)
            except Failure as failure:  # it stays as it is, and the others are still made smaller
                reasons.add(failure.reason)
        if not smaller:
            raise NothingSmaller("small" if reasons <= {"small"} else "unshrinkable")
        return smaller

    def _photo(self, message_id: str, part: str, data: bytes, settings: DownsizeSettings) -> bytes:
        def make() -> bytes:
            return shrink(data, settings.megapixels, settings.quality, self.folder, self.check)

        return self._noted(message_id, part, data, settings, make)

    def _video(self, message_id: str, part: str, data: bytes, settings: DownsizeSettings) -> bytes:
        """Made only once, or found to be better left alone only once. Either is kept until its email is
        done."""
        kept = self.folder / f"{message_id}.{part}.{settings.video_size}.{settings.video_quality}.video"
        left_alone = kept.with_suffix(".left")
        if left_alone.exists():
            raise LeftAlone(left_alone.read_text())
        if kept.exists():
            return kept.read_bytes()
        if shutil.disk_usage(self.folder).free < 3 * len(data) + SPARE:  # or ffmpeg would only seem to fail
            raise DiskProblem("no_room")

        def make() -> bytes:
            return shrink_video(data, settings.video_size, settings.video_quality, self.folder, self.check)

        self.on_video(True)
        try:
            made = self._noted(message_id, part, data, settings, make)
        except LeftAlone as left:
            _keep(left_alone, left.why.encode())
            raise
        finally:
            self.on_video(False)
        _keep(kept, made)
        return made

    def _noted(
        self, message_id: str, part: str, data: bytes, settings: DownsizeSettings, make: Callable[[], bytes]
    ) -> bytes:
        """Make a file smaller, and keep a record of how it went."""
        began, made, why = time.monotonic(), None, None
        try:
            made = make()
            return made
        except LeftAlone as left:
            why = left.why
            raise
        finally:
            if made or why:  # not if the person stopped it
                with Session(self.engine) as session:
                    size, took = len(made) if made else None, time.monotonic() - began
                    note_downsized(session, message_id, part, data, settings, size, why, took)
                    session.commit()

    # Only the parts that are kept

    def _pieces(self, message_id: str, upcoming: list[str], priority: Priority) -> Email:
        email = self._found.get(message_id)
        if email is None:
            ids = [message_id, *(i for i in upcoming if i != message_id)]
            found = self._read(ids, priority)
            if message_id not in found and len(ids) > 1:
                found |= self._read([message_id], priority)  # one bad email mustn't fail the others
            if message_id not in found:
                raise Failure("unreadable")
            if priority == Priority.RUN:
                self._found = found
            email = found[message_id]
        self._check(message_id, email.outline)
        return email

    def _check(self, message_id: str, outline: Outline) -> _Indexed:
        """Gmail must describe the email as the index does, because that is what the person saw."""
        indexed = self._index([message_id]).get(message_id)
        # Not their names: the app may have learned to read one better since.
        files = [(a.part, a.size) for a in outline.attachments]
        if indexed is None or outline.id != message_id or files != indexed.files:
            raise Failure("changed")
        return indexed

    def _index(self, ids: list[str]) -> dict[str, _Indexed]:
        with Session(self.engine) as session:
            return {
                m.id: _Indexed(
                    m.uid,
                    m.size,
                    [(a.part, a.size) for a in m.attachments],
                    {a.part for a in m.attachments if a.photo},
                    {a.part for a in m.attachments if a.video},
                )
                for m in session.scalars(
                    select(Message).where(Message.id.in_(ids)).options(selectinload(Message.attachments))
                )
            }

    def _outlines(self, uids: list[int], priority: Priority) -> dict[int, Outline]:
        try:
            return self.reader.call(priority, lambda m: m.outlines(uids))
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error as error:
            log.warning("Gmail refused to describe emails for a run: %r", error)
            return {}

    def _read(self, ids: list[str], priority: Priority) -> dict[str, Email]:
        uids = {indexed.uid: (message_id, indexed.size) for message_id, indexed in self._index(ids).items()}
        found = {}
        outlines = self._outlines(list(uids), priority)
        try:
            groups: dict[frozenset[Section], list[int]] = {}
            for uid, outline in outlines.items():
                groups.setdefault(frozenset(sections(outline)), []).append(uid)
            for wanted, group in groups.items():
                parts = self.reader.call(
                    priority, lambda m, group=group, wanted=wanted: m.parts(group, list(wanted))
                )
                for uid in group:
                    if uid not in uids or uid not in parts:
                        continue
                    message_id, size = uids[uid]
                    email = Email(outlines[uid], parts[uid], size)
                    if not email.arrived_whole():
                        log.warning("Gmail sent parts of an email that aren't as long as it says")
                        continue
                    found[message_id] = email
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error as error:
            log.warning("Gmail refused to read emails for a run: %r", error)
        return found


def _keep(path: Path, data: bytes) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_private(path, data)
    except OSError as error:
        log.warning("Couldn't keep an email's files: %r", error)
        raise DiskProblem("no_room") from error


def _contents(email: Email, attachment: Attachment) -> bytes:
    """A file as it was attached. Raises Failure unless it is certain that this is all of it."""
    data = email.decoded(attachment.part, attachment.encoding)
    if data is None:
        raise Failure("damaged")
    if attachment.size and not data:
        raise Failure("unreadable")
    return data


def same_date(header: str | None, date: datetime) -> bool:
    try:
        written = parsedate_to_datetime(header)
    except TypeError, ValueError, AttributeError:
        return False
    if written.tzinfo is None:
        written = written.replace(tzinfo=UTC)
    return abs(written - date) <= SAME_DATE


def differences(row: Cleaned, built: Built, copy: Info, raw: bytes) -> list[str]:
    """What is wrong with a copy as Gmail has it: nothing, if the original can go to Trash."""
    problems = []
    if copy.thread_id != row.thread_id:
        problems.append(MISPLACED)
    if copy.labels != set(json.loads(row.labels)):
        problems.append("labels")
    if abs(copy.date - row.date) > SAME_DATE:
        problems.append("date")
    # The rest exactly, line endings included, because Gmail stores an added email almost as it is. It puts a
    # Received field at the start, adds a missing Message-ID, and leaves out lines that aren't header fields.
    # Found with the test account in 2026.
    ours_from, theirs_from = header_end(built.raw), header_end(raw)
    if ours_from is None or theirs_from is None:
        return [*problems, "contents"]
    ours, theirs = built.raw[:ours_from], raw[:theirs_from]
    names = [*HEADERS, MARKER, *(["Message-ID"] if message_from_bytes(ours)["Message-ID"] else [])]
    problems += [name for name in names if _fields(ours, name) != _fields(theirs, name)]
    if built.raw[ours_from:] != raw[theirs_from:]:
        problems.append("contents")
    return problems


def _fields(header: bytes, name: str) -> list[bytes]:
    """The lines of each header field with this name, as they are. Python's email library makes all letters
    that aren't encoded look the same."""
    return re.findall(rb"(?im)^%s[ \t]*:[^\n]*\n(?:[ \t][^\n]*\n)*" % re.escape(name.encode()), header)
