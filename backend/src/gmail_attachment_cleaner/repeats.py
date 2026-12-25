"""Repeated files: files that an earlier email of the same conversation has too.

The list finds them by name and size, which costs nothing. That isn't proof: two versions of a form can have
the same size, and the earlier email may be deleted after the person has chosen. So just before an email from
that list is cleaned, `Repeats` asks Gmail whether each file really is still in an earlier email.
"""

import logging
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from sqlalchemy import ColumnElement, Engine, exists, select
from sqlalchemy.orm import Session, aliased

from .database import DRAFT, Attachment, Decision, Message, MessageLabel
from .gmail import Info
from .imap import Outline, Section, is_whole
from .marks import QUEUED
from .reader import GmailReader, Priority

log = logging.getLogger(__name__)

PIECE = 8192  # bytes read from the start, the middle, and the end of a large file
NOT_KEPT = {"TRASH", "SPAM", "DRAFT"}


def in_an_earlier_email(kept: bool = False) -> ColumnElement[bool]:
    """An earlier email of the conversation seems to have the attachment too, by name and size.

    With `kept`, only one that will still have it: not a draft, and not in Ready to clean.
    """
    earlier, same = aliased(Message), aliased(Attachment)
    return exists().where(*_matches(earlier, same, kept)).correlate(Message, Attachment)


def _matches(earlier, same, kept: bool) -> list[ColumnElement[bool]]:
    conditions = [
        earlier.thread_id == Message.thread_id,
        earlier.date < Message.date,
        same.message_id == earlier.id,
        same.name == Attachment.name,
        same.size == Attachment.size,
        Attachment.name != "",
    ]
    if kept:
        conditions += [
            earlier.id.not_in(select(Decision.message_id).where(Decision.status.in_(QUEUED))),
            earlier.id.not_in(select(MessageLabel.message_id).where(MessageLabel.label == DRAFT)),
        ]
    return conditions


@dataclass(frozen=True)
class _File:
    message_id: str
    uid: int
    part: str


class _Unread(Exception):
    """Gmail didn't send all of a file, or didn't say how it is stored, so it can't be compared."""

    def __init__(self, file: _File):
        super().__init__()
        self.file = file


class _Contents:
    """What has been read from Gmail to clean one email. An email's contents never change, so nothing is read
    twice, however many files share a name and size, and however often the email is checked or tried again."""

    def __init__(self, message_id: str, reader: GmailReader):
        self.message_id = message_id  # the email being cleaned
        self.reader = reader
        self._outlines: dict[int, Outline] = {}
        self._pieces: dict[tuple[_File, int | None], list[bytes]] = {}

    def outline(self, files: Iterable[_File]) -> None:
        """Ask how these files are stored, all in one request."""
        wanted = {file.uid: file.message_id for file in files if file.uid not in self._outlines}
        if wanted:
            found = self.reader.call(Priority.RUN, lambda m: m.outlines(sorted(wanted)))
            self._outlines |= {uid: o for uid, o in found.items() if wanted.get(uid) == o.id}

    def are_the_same(self, one: _File, other: _File) -> bool:
        """Small files are compared whole. Large ones by their size, start, middle, and end, because an email
        whose files are only removed is never downloaded. Raises _Unread if it can't be told."""
        (encoding, size), (other_encoding, other_size) = self._stored(one), self._stored(other)
        if encoding != other_encoding:
            return False
        sizes = [size, other_size]
        if abs(size - other_size) > (2 if encoding == "base64" else 0):  # one line ending more, at the end
            return False
        middle = None if min(sizes) <= 3 * PIECE else min(sizes) // 2
        ours, theirs = self._read(one, middle), self._read(other, middle)
        if encoding == "base64" and middle is not None:
            # One may have a line ending more at the end, and so less before it.
            last = min(len(ours[-1]), len(theirs[-1]))
            ours, theirs = ([*pieces[:-1], pieces[-1][-last:]] for pieces in (ours, theirs))
        return ours == theirs

    def _stored(self, file: _File) -> tuple[str, int]:
        """How a file is encoded, and its size like that."""
        outline = self._outlines.get(file.uid)
        if outline and outline.id == file.message_id:
            for attachment in outline.attachments:
                if attachment.part == file.part and file.part in outline.sizes:
                    return attachment.encoding, outline.sizes[file.part]
        raise _Unread(file)

    def _read(self, file: _File, middle: int | None) -> list[bytes]:
        """All of a file as it is stored, or three pieces of it. Line endings in base64 are left out."""
        if (file, middle) not in self._pieces:
            encoding, size = self._stored(file)
            pieces = self._download(file, size, middle)
            self._pieces[file, middle] = (
                [b"".join(piece.split()) for piece in pieces] if encoding == "base64" else pieces
            )
        return self._pieces[file, middle]

    def _download(self, file: _File, size: int, middle: int | None) -> list[bytes]:
        if middle is None:
            sections = [Section(file.part)]
        else:
            # One byte more than there should be at the end, to notice if there is more than Gmail says.
            end = Section(file.part, PIECE + 1, size - PIECE)
            sections = [Section(file.part, PIECE), Section(file.part, PIECE, middle), end]
        answer = self.reader.call(Priority.RUN, lambda m: m.parts([file.uid], sections)).get(file.uid, {})
        pieces = [answer.get(section) for section in sections]
        if None in pieces:
            raise _Unread(file)
        if middle is None:
            whole = is_whole(pieces[0], size) and (pieces[0] or not size)
        else:
            whole = all(len(piece) == PIECE for piece in pieces)
        if not whole:
            raise _Unread(file)
        return pieces


class Repeats:
    """`look` gives an email's labels as Gmail has them now, or None if it is gone."""

    def __init__(self, engine: Engine, reader: GmailReader, look: Callable[[str], Info | None]):
        self.engine = engine
        self.reader = reader
        self.look = look
        self._contents: _Contents | None = None  # for the latest email only, or it would fill the memory
        self._said: tuple[str, int, int] | None = None  # what the log says already

    def keepers(self, message_id: str) -> set[str] | None:
        """The earlier emails that have every file of this one between them, or None if they surely don't.

        An empty set if the email wasn't chosen from Repeated files, so it needs no earlier email.
        """
        with Session(self.engine) as session:
            decision = session.get(Decision, message_id)
            if decision is None or decision.status != "remove" or not decision.repeated:
                return set()
            files = [
                _File(message_id, *file)
                for file in session.execute(
                    select(Message.uid, Attachment.part)
                    .join(Message.attachments)
                    .where(Message.id == message_id)
                )
            ]
            earlier, same = aliased(Message), aliased(Attachment)
            found = session.execute(
                select(Attachment.part, earlier.id, earlier.uid, same.part)
                .select_from(Attachment)
                .join(Message, Attachment.message_id == Message.id)
                .join(earlier, earlier.thread_id == Message.thread_id)
                .join(same, same.message_id == earlier.id)
                .where(Message.id == message_id, *_matches(earlier, same, kept=True))
                .order_by(earlier.date, same.part)
            ).all()
        alike = defaultdict(list)
        for part, *file in found:
            alike[part].append(_File(*file))
        if not files or any(file.part not in alike for file in files):
            return None
        if self._contents is None or self._contents.message_id != message_id:
            self._contents = _Contents(message_id, self.reader)
        self._contents.outline({*files, *(file for others in alike.values() for file in others)})
        return self._find(files, alike)

    def _find(self, files: list[_File], alike: dict[str, list[_File]]) -> set[str] | None:
        """An earlier email for each file, among those with files that look alike."""
        keepers: set[str] = set()
        gone: set[str] = set()
        unread: set[_File] = set()
        different = 0

        def has(other: _File, file: _File) -> bool:
            nonlocal different
            if other.message_id in gone or unread & {file, other}:
                return False
            try:
                same = self._contents.are_the_same(file, other)
            except _Unread as failed:  # tried once now, and again the next time that the email is checked
                unread.add(failed.file)
                return False
            if not same:
                different += 1
                return False
            # Only now, so that Gmail is asked about few emails, and as late as possible.
            if other.message_id not in keepers and not self.is_there(other.message_id):
                gone.add(other.message_id)
                return False
            keepers.add(other.message_id)
            return True

        every = all(any(has(other, file) for other in alike[file.part]) for file in files)
        found = (self._contents.message_id, different, len(unread))
        if found[1:] != (0, 0) and found != self._said:  # an email is checked twice
            log.log(
                logging.WARNING if unread else logging.INFO,
                "Files with the same name and size: %d pairs differ, and %d files couldn't be read",
                different,
                len(unread),
            )
            self._said = found
        return keepers if every else None

    def is_there(self, message_id: str) -> bool:
        """Whether an earlier email is still in Gmail, outside Trash and Spam."""
        info = self.look(message_id)
        return info is not None and not info.labels & NOT_KEPT
