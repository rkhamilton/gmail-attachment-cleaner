"""The copies that replace emails: reading what they need from Gmail, building them, and checking them.

What an email's copy is made of comes from rebuild.py. When it is added, and what happens to the original,
is up to runner.py.
"""

import imaplib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email import message_from_bytes
from email.utils import parsedate_to_datetime

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, selectinload

from .database import Cleaned, Message
from .gmail import Info
from .imap import Outline, Section
from .marks import Reason
from .reader import GmailReader, Priority
from .rebuild import MARKER, Built, CannotRebuild, sections, without_attachments

log = logging.getLogger(__name__)

SAME_DATE = timedelta(hours=1)
# Kept as the reason while a copy that Gmail put in another conversation is replaced. Seen once in seven
# copies on the test account, and the same copy added again went to the right one.
MISPLACED = "conversation"
HEADERS = ("From", "To", "Cc", "Bcc", "Reply-To", "Subject", "Date", "In-Reply-To", "References")


class Failure(Exception):
    """This email can't be cleaned or put back, and is left as it was."""

    def __init__(self, reason: Reason):
        super().__init__(reason)
        self.reason: Reason = reason


@dataclass
class _Email:
    uid: int
    files: list[tuple[str, str, int]]  # part, name and size of each attachment in the index


class Copies:
    """Reads the parts of emails that are kept, several emails at a time, and builds their copies."""

    def __init__(self, engine: Engine, reader: GmailReader):
        self.engine = engine
        self.reader = reader
        self._found: dict[str, tuple[Outline, dict[Section, bytes]]] = {}  # an email's contents never change

    def build(
        self,
        message_id: str,
        mark: str,
        upcoming: list[str] | None = None,
        priority: Priority = Priority.RUN,
    ) -> Built:
        email = self._found.get(message_id)
        if email is None:
            ids = [message_id, *(i for i in upcoming or [] if i != message_id)]
            found = self._read(ids, priority)
            if message_id not in found and len(ids) > 1:
                found |= self._read([message_id], priority)  # one bad email mustn't fail the others
            if message_id not in found:
                raise Failure("unreadable")
            if priority == Priority.RUN:
                self._found = found
            email = found[message_id]
        outline, parts = email
        indexed = self._emails([message_id]).get(message_id)
        files = [(a.part, a.name, a.size) for a in outline.attachments]
        if indexed is None or outline.id != message_id or files != indexed.files:
            raise Failure("changed")
        try:
            return without_attachments(outline, parts, mark)
        except CannotRebuild as cannot:
            raise Failure(cannot.reason) from None

    def _emails(self, ids: list[str]) -> dict[str, _Email]:
        with Session(self.engine) as session:
            return {
                m.id: _Email(m.uid, [(a.part, a.name, a.size) for a in m.attachments])
                for m in session.scalars(
                    select(Message).where(Message.id.in_(ids)).options(selectinload(Message.attachments))
                )
            }

    def _read(self, ids: list[str], priority: Priority) -> dict[str, tuple[Outline, dict[Section, bytes]]]:
        uids = {email.uid: message_id for message_id, email in self._emails(ids).items()}
        found = {}
        try:
            outlines = self.reader.call(priority, lambda m: m.outlines(list(uids)))
            groups: dict[frozenset[Section], list[int]] = {}
            for uid, outline in outlines.items():
                groups.setdefault(frozenset(sections(outline)), []).append(uid)
            for wanted, group in groups.items():
                parts = self.reader.call(
                    priority, lambda m, group=group, wanted=wanted: m.parts(group, list(wanted))
                )
                for uid in group:
                    if uid in uids and uid in parts:
                        found[uids[uid]] = (outlines[uid], parts[uid])
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error as error:
            log.warning("Gmail refused to read emails for a run: %r", error)
        return found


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
    ours, theirs = message_from_bytes(built.raw), message_from_bytes(raw)
    names = [*HEADERS, MARKER, *(["Message-ID"] if ours["Message-ID"] else [])]  # Gmail adds a missing one
    problems += [name for name in names if ours.get_all(name) != theirs.get_all(name)]
    if _body(raw) != _body(built.raw):
        problems.append("contents")
    return problems


def _body(raw: bytes) -> bytes:
    return raw.replace(b"\r\n", b"\n").partition(b"\n\n")[2].rstrip()
