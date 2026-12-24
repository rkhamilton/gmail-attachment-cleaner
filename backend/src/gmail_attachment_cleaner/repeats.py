"""Repeated files: files that an earlier email of the same conversation has too.

The list finds them by name and size, which costs nothing. That isn't proof: two versions of a form can have
the same size, and the earlier email may be deleted after the person has chosen. So just before an email from
that list is cleaned, `Repeats` asks Gmail whether each file really is still in an earlier email.
"""

import logging
from collections import defaultdict
from collections.abc import Callable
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


class Repeats:
    """`look` gives an email's labels as Gmail has them now, or None if it is gone."""

    def __init__(self, engine: Engine, reader: GmailReader, look: Callable[[str], Info | None]):
        self.engine = engine
        self.reader = reader
        self.look = look
        self._same: set[tuple[_File, _File]] = set()  # an email's contents never change

    def still_kept(self, message_id: str) -> bool:
        """Whether an earlier email has every file of this one, if it was chosen because one does."""
        with Session(self.engine) as session:
            decision = session.get(Decision, message_id)
            if decision is None or decision.status != "remove" or not decision.repeated:
                return True
            parts = session.execute(
                select(Message.uid, Attachment.part).join(Message.attachments).where(Message.id == message_id)
            ).all()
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
        keepers = defaultdict(list)
        for part, *keeper in found:
            keepers[part].append(_File(*keeper))
        return bool(parts) and all(
            any(self._keeps(keeper, _File(message_id, uid, part)) for keeper in keepers[part])
            for uid, part in parts
        )

    def _keeps(self, keeper: _File, file: _File) -> bool:
        info = self.look(keeper.message_id)
        if info is None or info.labels & NOT_KEPT:
            return False
        if (keeper, file) not in self._same:
            if not self._are_the_same(keeper, file):
                log.warning("Two files with the same name and size aren't surely the same")
                return False
            self._same.add((keeper, file))
        return True

    def _are_the_same(self, one: _File, other: _File) -> bool:
        """Small files are compared whole. Large ones by their size, start, middle, and end, because an email
        whose files are only removed is never downloaded."""
        outlines = self.reader.call(Priority.RUN, lambda m: m.outlines([one.uid, other.uid]))
        stored = [_stored(outlines.get(file.uid), file) for file in (one, other)]
        if None in stored or stored[0][0] != stored[1][0]:
            return False
        encoding, sizes = stored[0][0], [size for _, size in stored]
        if abs(sizes[0] - sizes[1]) > (2 if encoding == "base64" else 0):  # one line ending more, at the end
            return False
        middle = None if min(sizes) <= 3 * PIECE else min(sizes) // 2
        read = [self._read(file, size, middle) for file, size in zip((one, other), sizes, strict=True)]
        if None in read:
            return False
        if encoding != "base64":
            return read[0] == read[1]
        ours, theirs = ([b"".join(piece.split()) for piece in pieces] for pieces in read)
        if middle is not None:  # one may have a line ending more at the end, and so less before it
            last = min(len(ours[-1]), len(theirs[-1]))
            ours[-1], theirs[-1] = ours[-1][-last:], theirs[-1][-last:]
        return ours == theirs

    def _read(self, file: _File, size: int, middle: int | None) -> list[bytes] | None:
        """All of a file as it is stored, or three pieces of it. None if Gmail didn't send them whole."""
        if middle is None:
            sections = [Section(file.part)]
        else:
            # One byte more than there should be at the end, to notice if there is more than Gmail says.
            end = Section(file.part, PIECE + 1, size - PIECE)
            sections = [Section(file.part, PIECE), Section(file.part, PIECE, middle), end]
        answer = self.reader.call(Priority.RUN, lambda m: m.parts([file.uid], sections)).get(file.uid, {})
        pieces = [answer.get(section) for section in sections]
        if None in pieces:
            return None
        if middle is None:
            return pieces if is_whole(pieces[0], size) and (pieces[0] or not size) else None
        return pieces if all(len(piece) == PIECE for piece in pieces) else None


def _stored(outline: Outline | None, file: _File) -> tuple[str, int] | None:
    """How a file is encoded, and its size like that."""
    if outline is None or outline.id != file.message_id:
        return None
    for attachment in outline.attachments:
        if attachment.part == file.part and file.part in outline.sizes:
            return attachment.encoding, outline.sizes[file.part]
    return None
