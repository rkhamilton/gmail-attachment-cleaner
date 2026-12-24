"""Reading message and attachment details from Gmail over IMAP, without downloading attachments.

IMAP is far faster than the Gmail API for this: one request returns the details of hundreds of messages.
"""

import base64
import contextlib
import imaplib
import logging
import re
import ssl
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.errors import HeaderParseError
from email.header import decode_header, make_header
from typing import Protocol
from urllib.parse import unquote

import certifi

from .google import Intercepted

log = logging.getLogger(__name__)

HOST = "imap.gmail.com"
PORT = imaplib.IMAP4_SSL_PORT
TIMEOUT = 60
ALL_UNREADABLE = 100  # this many emails at once, with none readable, isn't about the emails
DETAILS = "(UID X-GM-MSGID X-GM-THRID X-GM-LABELS FLAGS INTERNALDATE RFC822.SIZE ENVELOPE BODYSTRUCTURE)"
LABELS = "(UID X-GM-LABELS FLAGS)"

_TOKEN = re.compile(rb'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|\{(\d+)\}\r\n|([^\s()"]+))', re.S)


class AllMailHidden(Exception):
    """Gmail isn't showing the All Mail folder over IMAP."""


class Throttled(Exception):
    """Gmail says that this account is over its limit, so the app must stop for now."""


@dataclass
class Attachment:
    part: str  # the IMAP part number, used later to download it
    name: str
    content_type: str
    size: int  # decoded size, estimated from the encoded size
    inline: bool  # shown inside the message text
    encoding: str  # Content-Transfer-Encoding, needed to unpack a download: usually "base64"


@dataclass
class TextPart:
    """A part holding the message's own text, plain or HTML."""

    part: str
    subtype: str  # "plain" or "html"
    charset: str
    encoding: str
    size: int  # as stored, encoded


@dataclass
class UntouchedPart:
    """A part that is neither the message's text nor a file to clean. Every copy has it exactly as it is."""

    part: str


@dataclass
class Recipient:
    field: str  # "to", "cc" or "bcc" (Bcc is known only in the sender's own copy)
    name: str
    address: str


@dataclass
class MessageDetails:
    uid: int
    id: str  # the Gmail API message ID
    thread_id: str
    date: datetime
    sender_name: str
    sender_address: str
    subject: str
    size: int
    labels: list[str]
    read: bool
    attachments: list[Attachment] = field(default_factory=list)
    text_parts: list[TextPart] = field(default_factory=list)
    recipients: list[Recipient] = field(default_factory=list)


@dataclass
class LabelState:
    labels: list[str]
    read: bool


@dataclass
class Outline:
    """How a message is put together, without its contents: enough to rebuild it from the parts kept."""

    id: str  # the Gmail API message ID
    attachments: list[Attachment]
    text_parts: list[TextPart]
    groups: dict[str, str]  # multipart parts: number to subtype ("mixed"). "" is the whole message.
    content_ids: dict[str, str]  # part number to Content-ID, by which the text shows a picture
    sizes: dict[str, int]  # part number to its size in bytes, exactly as stored (still encoded)
    boundaries: dict[str, bytes]  # group to what Gmail reads as the divider between its parts, if it says
    untouched: list[str] = field(default_factory=list)  # the numbers of its UntouchedParts

    def kept(self) -> list[str]:
        """The parts that a copy without the files still has."""
        return [*(text.part for text in self.text_parts), *self.untouched]

    def children(self, group: str) -> list[str]:
        """The parts directly inside a group, in order."""
        parts = [*(g for g in self.groups if g), *self.sizes]
        inside = [part for part in parts if part.rpartition(".")[0] == group]
        return sorted(inside, key=lambda part: int(part.rpartition(".")[2]))


@dataclass(frozen=True)
class Section:
    """A part of a message to download: its IMAP part number, and how many bytes from where, or all of it.

    "HEADER" is the message's own header, and "2.MIME" the header of part 2. "" is the whole message.
    """

    part: str
    length: int | None = None
    start: int = 0  # only with a length

    def request(self) -> str:
        return f"BODY.PEEK[{self.part}]" + (f"<{self.start}.{self.length}>" if self.length else "")

    def answer(self) -> bytes:
        """How Gmail names it in the reply."""
        return f"BODY[{self.part}]".encode() + (b"<%d>" % self.start if self.length else b"")


HEADER = Section("HEADER")
HEADER_START = 16_384  # bytes read from the start of an email to get its header. Few are longer.
START = Section("", HEADER_START)  # what was read for that. Longer if the header is.
LONGEST_HEADER = 1_000_000  # the app doesn't ask for more after this


def header_end(raw: bytes) -> int | None:
    """Where an email's header ends, after the empty line that ends it, or None if that isn't there."""
    end = re.search(rb"(?:\A|\r?\n)\r?\n", raw)
    return end.end() if end else None


class Mailbox(Protocol):
    """Gmail's All Mail folder, read-only. Replaced by a fake in tests."""

    uidvalidity: int
    # The folder's modification sequence when it was opened (CONDSTORE), or None if Gmail didn't give one.
    highest_modseq: int | None
    # Bytes received so far on this connection.
    received: int

    # Every request, and close(), raises Throttled as soon as Gmail says that the account is over its limit.

    def search(self, query: str) -> list[int]: ...

    def details(self, uids: list[int]) -> list[MessageDetails]: ...

    def label_states(self, uids: list[int]) -> dict[int, LabelState]: ...

    def changed_since(self, modseq: int) -> dict[int, LabelState]:
        """Labels and read state of every message changed after the given modification sequence."""
        ...

    def outlines(self, uids: list[int]) -> dict[int, Outline]: ...

    def parts(self, uids: list[int], sections: list[Section]) -> dict[int, dict[Section, bytes]]:
        """The same parts of several messages, as stored (still encoded), in one request.

        A message that lacks a part is left out of its answer. With HEADER comes START too.
        """
        ...

    def reselect(self) -> None:
        """Open All Mail again, so uidvalidity and highest_modseq are current."""
        ...

    def close(self) -> None: ...


class _Imap(imaplib.IMAP4_SSL):
    """imaplib, connected to Gmail and nothing else, and stopping at the first sign that the account is over
    its limit. imaplib doesn't always pass that on, and would go on to send more, if only to sign out."""

    throttled = False

    def __init__(self):
        # By itself, imaplib accepts any server. These are the authorities that the API's requests trust too.
        trusted = ssl.create_default_context(cafile=certifi.where())
        try:
            super().__init__(HOST, PORT, ssl_context=trusted, timeout=TIMEOUT)
        except ssl.SSLCertVerificationError as error:
            # Python's error is also a ValueError, which elsewhere means that a file is damaged.
            raise Intercepted() from error

    def _get_tagged_response(self, tag, expect_bye=False):
        typ, data = super()._get_tagged_response(tag, expect_bye)
        for item in data or ():
            if isinstance(item, bytes):
                self._stop_if_throttled(item.decode(errors="replace"))
        return typ, data

    def _append_untagged(self, typ, dat):
        # Everything else that Gmail sends comes through here. BYE is what it says as it hangs up. What is in
        # an email never comes as one of these.
        if typ in ("OK", "BYE", "NO", "BAD") and isinstance(dat, bytes):
            self._stop_if_throttled(dat.decode(errors="replace"))
        super()._append_untagged(typ, dat)

    def _stop_if_throttled(self, answer: str) -> None:
        """Stop if this is one of the ways in which Gmail says that the account is over its limit.

        Google documents none of them. The first was seen with the test account. The others come from the
        reports of other programs: "[OVERQUOTA] Account exceeded command or bandwidth limits".
        """
        if any(sign in answer.lower() for sign in ("[throttled]", "[overquota]", "bandwidth limits")):
            self.throttled = True
            raise Throttled(answer)


class ImapMailbox:
    """Every request costs Gmail's allowance for the account, so the app sends as few as it can."""

    has_read_parts = False  # on this connection

    def __init__(self, address: str, access_token: str):
        self.imap = _Imap()
        self.received = 0
        try:
            auth = f"user={address}\x01auth=Bearer {access_token}\x01\x01".encode()
            self.imap.authenticate("XOAUTH2", lambda _: auth)
            self.condstore = self._enable_condstore()
            self.folder = self._find_all_mail()
            self.reselect()
        except BaseException:
            self.close()
            raise

    def _enable_condstore(self) -> bool:
        # imaplib's enable() checks the capabilities from before signing in, where Gmail doesn't list ENABLE.
        try:
            status, _ = self.imap._simple_command("ENABLE", "CONDSTORE")
        except imaplib.IMAP4.error:
            return False
        return status == "OK"

    def _find_all_mail(self) -> str:
        # The folder's name depends on the account's language, so find it by its flag.
        _, folders = self.imap.list()
        for line in folders:
            if not isinstance(line, bytes):
                continue
            flags, _, name = parse(line)
            if any(flag.lower() == rb"\all" for flag in flags):
                quoted = name.replace(b"\\", b"\\\\").replace(b'"', b'\\"')
                return f'"{quoted.decode()}"'
        raise AllMailHidden()

    def reselect(self) -> None:
        status, detail = self.imap.select(self.folder, readonly=True)
        if status != "OK":
            raise imaplib.IMAP4.error(f"could not open All Mail: {detail}")
        _, uidvalidity = self.imap.response("UIDVALIDITY")
        _, modseq = self.imap.response("HIGHESTMODSEQ")
        self.uidvalidity = int(uidvalidity[0])
        self.highest_modseq = int(modseq[0]) if self.condstore and modseq and modseq[0] else None

    def search(self, query: str) -> list[int]:
        quoted = query.replace("\\", "\\\\").replace('"', '\\"')
        status, data = self.imap.uid("SEARCH", "X-GM-RAW", f'"{quoted}"')
        if status != "OK" or not data or data[0] is None:
            # Not the same as finding nothing, after which a scan would take every email out of the index.
            raise imaplib.IMAP4.error(f"SEARCH refused or not answered: {data!r}"[:300])
        self.received += len(data[0])
        return [int(uid) for uid in data[0].split()]

    def details(self, uids: list[int]) -> list[MessageDetails]:
        return readable_details(self._fetch(uid_set(uids), DETAILS))

    def label_states(self, uids: list[int]) -> dict[int, LabelState]:
        return _label_states(self._fetch(uid_set(uids), LABELS))

    def changed_since(self, modseq: int) -> dict[int, LabelState]:
        return _label_states(self._fetch("1:*", f"{LABELS} (CHANGEDSINCE {modseq})"))

    def outlines(self, uids: list[int]) -> dict[int, Outline]:
        found = {}
        for response in self._fetch(uid_set(uids), "(UID X-GM-MSGID BODYSTRUCTURE)"):
            try:
                values = _values(response)
                found[int(values[b"UID"])] = parse_outline(values)
            except Exception as error:  # one odd email must not fail the others in the same request
                log.warning("Couldn't read how an email is built: %r, %s", error, _shape(response))
        return found

    def parts(self, uids: list[int], sections: list[Section]) -> dict[int, dict[Section, bytes]]:
        if HEADER not in sections:
            return self._parts(uids, sections)
        # Don't simplify this to BODY[HEADER]. Gmail doesn't send that as it is stored: a letter such as ü
        # that isn't encoded becomes U+FFFD, or the whole line is encoded, along with the addresses in it.
        # The copy would keep the damage, and the original goes to Trash. RFC822.HEADER and HEADER.FIELDS do
        # the same. The start of the whole email comes as it is stored. Found with the test account in 2026.
        found = self._parts(uids, [START if section == HEADER else section for section in sections])
        for uid, parts in found.items():
            data, length = parts.pop(START, b""), HEADER_START
            while (end := header_end(data)) is None and len(data) >= length and length < LONGEST_HEADER:
                length *= 8  # rare: the header is longer than that
                more = Section("", length)
                data = self._parts([uid], [more]).get(uid, {}).get(more, b"")
            if end is not None:  # or it is left out, as a part that is missing
                parts |= {HEADER: data[:end], START: data}
        return found

    def _parts(self, uids: list[int], sections: list[Section]) -> dict[int, dict[Section, bytes]]:
        fields = "(UID " + " ".join(section.request() for section in sections) + ")"
        found = {
            int(values[b"UID"]): {
                section: values[section.answer()]
                for section in sections
                if values.get(section.answer()) is not None
            }
            for values in map(_values, self._fetch(uid_set(uids), fields))
        }
        # An email gets a new UID when it comes back from Trash. If this connection has read the start of it
        # before, Gmail may answer with its old UID. Found with the test account in 2026. Don't guess which
        # email such an answer belongs to: a new connection gets the right UID, and the reader opens one
        # after an abort. If this one is new already, that wouldn't help, so the email is just left out.
        asked, first = set(uids), not self.has_read_parts
        self.has_read_parts = True
        if not first and asked - found.keys() and found.keys() - asked:
            raise imaplib.IMAP4.abort("Gmail answered with UIDs that weren't asked for")
        return {uid: parts for uid, parts in found.items() if uid in asked}

    def _fetch(self, uids: str, fields: str) -> list[bytes]:
        if not uids:
            return []
        status, data = self.imap.uid("FETCH", uids, fields)
        if status != "OK":
            # Gmail refused the request: not the same as an empty answer, which would be saved as one.
            raise imaplib.IMAP4.error(f"FETCH refused: {data!r}"[:300])
        responses = list(_responses(data))
        self.received += sum(map(len, responses))
        return responses

    def close(self) -> None:
        try:
            # Once throttled, not even LOGOUT is sent: the connection is just closed.
            with contextlib.suppress(OSError, imaplib.IMAP4.error):
                if not self.imap.throttled:
                    self.imap.logout()
        finally:
            with contextlib.suppress(OSError):
                self.imap.shutdown()


def uid_set(uids: list[int]) -> str:
    """UIDs in IMAP's compact form, with runs as ranges: 1:3,7,9:10."""
    parts, ordered = [], sorted(set(uids))
    start = previous = None
    for uid in [*ordered, None]:
        if start is not None and uid == previous + 1:
            previous = uid
            continue
        if start is not None:
            parts.append(str(start) if start == previous else f"{start}:{previous}")
        start = previous = uid
    return ",".join(parts)


def batches(uids: list[int], size: int, max_chars: int = 7000) -> Iterator[list[int]]:
    """Batches of at most `size` UIDs whose compact form fits on one command line.

    Gmail doesn't publish its line limit; RFC 7162 asks clients to keep commands under 8192 bytes.
    """
    batch: list[int] = []
    done = 0  # length of the ranges before the current one, with their commas
    start = previous = 0
    for uid in sorted(set(uids)):
        extends = bool(batch) and uid == previous + 1
        run = f"{start}:{uid}" if extends else str(uid)
        length = (done if extends else done + _run_length(batch, start, previous)) + len(run)
        if batch and (len(batch) >= size or length > max_chars):
            yield batch
            batch, done, extends = [], 0, False
        if not extends:
            done += _run_length(batch, start, previous)
            start = uid
        batch.append(uid)
        previous = uid
    if batch:
        yield batch


def _run_length(batch: list[int], start: int, end: int) -> int:
    """Length of the range start:end in a UID set, with the comma after it. Zero before the first."""
    if not batch:
        return 0
    return len(str(start) if start == end else f"{start}:{end}") + 1


def _label_states(responses: list[bytes]) -> dict[int, LabelState]:
    states = {}
    for response in responses:
        values = _values(response)
        states[int(values[b"UID"])] = _label_state(values)
    return states


def _responses(data):
    """imaplib splits a response wherever it contains a literal. Join the pieces again."""
    current = b""
    for piece in data:
        if piece is None:
            continue
        start = piece[0] if isinstance(piece, tuple) else piece
        if re.match(rb"\d+ \(", start) and current:
            yield current
            current = b""
        current += piece[0] + b"\r\n" + piece[1] if isinstance(piece, tuple) else piece
    if current:
        yield current


def parse(text: bytes) -> list:
    """Parse an IMAP response into nested lists of bytes, with None for NIL."""
    stack, position = [[]], 0
    while match := _TOKEN.match(text, position):
        position = match.end()
        opened, closed, quoted, literal, atom = match.groups()
        if opened:
            stack.append([])
        elif closed:
            done = stack.pop()
            stack[-1].append(done)
        elif quoted is not None:
            stack[-1].append(re.sub(rb"\\(.)", rb"\1", quoted))
        elif literal:
            end = position + int(literal)
            stack[-1].append(text[position:end])
            position = end
        else:
            stack[-1].append(None if atom.upper() == b"NIL" else atom)
    if len(stack) != 1 or text[position:].strip():
        raise ValueError(f"could not parse the IMAP response near {text[position : position + 80]!r}")
    return stack[0]


def _values(response: bytes) -> dict:
    _, pairs = parse(response)
    return {pairs[i].upper(): pairs[i + 1] for i in range(0, len(pairs), 2)}


def _label_state(values: dict) -> LabelState:
    return LabelState(
        labels=[decode_label(label) for label in values[b"X-GM-LABELS"]],
        read=any(flag.lower() == rb"\seen" for flag in values[b"FLAGS"]),
    )


def readable_details(responses: list[bytes]) -> list[MessageDetails]:
    """The messages the app can make sense of. One odd email must not keep the person from all the others.

    One left out isn't listed, so it is never changed.
    """
    found, problem = [], None
    for response in responses:
        try:
            found.append(parse_details(response))
        except Exception as error:
            problem = error
            log.warning("Left out an email that couldn't be read: %r, %s", error, _shape(response))
    if problem and not found and len(responses) >= ALL_UNREADABLE:
        raise problem  # it isn't the emails: Gmail's answers have changed, or the app is wrong about them
    return found


def _shape(response: bytes) -> str:
    """How an email is built, to log without anything it says."""

    def shape(value) -> str:
        if isinstance(value, list):
            return "(" + " ".join(map(shape, value)) + ")"
        return "NIL" if value is None else "x"

    try:
        return shape(_values(response).get(b"BODYSTRUCTURE"))
    except Exception:
        return "not in the usual form"


def parse_details(response: bytes) -> MessageDetails:
    values = _values(response)
    envelope = values[b"ENVELOPE"]
    sender = (envelope[2] or envelope[3] or [[None] * 4])[0]
    state = _label_state(values)
    parts = list(_parts(values[b"BODYSTRUCTURE"], ""))
    return MessageDetails(
        uid=int(values[b"UID"]),
        id=f"{int(values[b'X-GM-MSGID']):x}",
        thread_id=f"{int(values[b'X-GM-THRID']):x}",
        date=datetime.strptime(values[b"INTERNALDATE"].decode().strip(), "%d-%b-%Y %H:%M:%S %z").astimezone(
            UTC
        ),
        sender_name=_text(sender[0]),
        sender_address=_address(sender),
        subject=_text(envelope[1]),
        size=int(values[b"RFC822.SIZE"]),
        labels=state.labels,
        read=state.read,
        attachments=[part for part in parts if isinstance(part, Attachment)],
        text_parts=[part for part in parts if isinstance(part, TextPart)],
        recipients=[
            Recipient(name, _text(address[0]), _address(address))
            for name, index in (("to", 5), ("cc", 6), ("bcc", 7))
            for address in envelope[index] or []
            # Group syntax ("Team: a, b;") brackets its members with entries that have no host.
            if address[3] is not None
        ],
    )


def parse_outline(values: dict) -> Outline:
    structure = values[b"BODYSTRUCTURE"]
    parts = list(_parts(structure, ""))
    groups: dict[str, str] = {}
    content_ids: dict[str, str] = {}
    sizes: dict[str, int] = {}
    boundaries: dict[str, bytes] = {}

    def look(body: list, section: str) -> None:
        if _is_group(body):
            children, (subtype, *details) = _opened(body)
            groups[section] = subtype.decode().lower()
            about = (details[0] if details else None) or []
            for name, value in zip(about[::2], about[1::2], strict=False):
                if name and name.lower() == b"boundary" and value:
                    boundaries[section] = value
            for number, child in enumerate(children, 1):
                look(child, f"{section}.{number}" if section else str(number))
            return
        sizes[section or "1"] = int(body[6] or 0)
        if body[3]:
            content_ids[section or "1"] = body[3].decode("utf-8", "replace").strip().strip("<>")

    look(structure, "")
    return Outline(
        id=f"{int(values[b'X-GM-MSGID']):x}",
        attachments=[part for part in parts if isinstance(part, Attachment)],
        text_parts=[part for part in parts if isinstance(part, TextPart)],
        groups=groups,
        content_ids=content_ids,
        sizes=sizes,
        boundaries=boundaries,
        untouched=[part.part for part in parts if isinstance(part, UntouchedPart)],
    )


def is_whole(data: bytes, size: int | None) -> bool:
    """Whether a part downloaded over IMAP is as long as Gmail says, so that none of it is missing.

    Gmail gives the size as stored. If the lines are stored with bare line feeds, it sends each one a byte
    longer than that. Found with the test account.
    """
    return size in (len(data), len(data) - data.count(b"\r\n"))


def _address(address: list) -> str:
    """An envelope address (name, route, mailbox, host) as mailbox@host."""
    mailbox, host = _text(address[2]), _text(address[3])
    return f"{mailbox}@{host}" if host else mailbox


def _is_group(body: list) -> bool:
    """Whether this is a group of parts. An empty one starts with its subtype, then its parameters."""
    return isinstance(body[0], list) or isinstance(body[1], list)


def _opened(group: list) -> tuple[list[list], list]:
    """A group's parts, and what follows them: its subtype, its parameters, and other details.

    Raises ValueError if another part comes after the subtype, because the app would leave it out.
    """
    end = next((i for i, item in enumerate(group) if not isinstance(item, list)), len(group))
    if any(isinstance(item, list) and _is_part(item) for item in group[end:]):
        raise ValueError("a part follows its group's type")
    return group[:end], group[end:]


def _is_part(item: list) -> bool:
    """Whether a list describes a part, which has its size in seventh place, or a group of them, not a detail
    such as a parameter."""
    return bool(item) and (isinstance(item[0], list) or (len(item) > 6 and (item[6] or b"").isdigit()))


def is_invitation(content_type: str, name: str) -> bool:
    """Whether a part is a meeting invitation, which the app never touches."""
    return content_type in ("text/calendar", "application/ics") or name.lower().endswith(".ics")


def _parts(body: list, section: str):
    """The message's attachments, the parts holding its text, and those never touched, in order."""
    if _is_group(body):
        for number, child in enumerate(_opened(body)[0], 1):
            yield from _parts(child, f"{section}.{number}" if section else str(number))
        return
    kind, subtype = body[0].decode().lower(), body[1].decode().lower()
    content_id, encoding, size = body[3], (body[5] or b"").lower(), int(body[6] or 0)
    # A forwarded email (message/rfc822) carries its own envelope and structure here. It counts as one file.
    extensions = body[10:] if kind == "message" and subtype == "rfc822" else body[7:]
    disposition = next(
        (
            item
            for item in extensions
            if isinstance(item, list)
            and item
            and isinstance(item[0], bytes)
            and item[0].lower() in (b"attachment", b"inline")
        ),
        None,
    )
    is_attachment = bool(disposition) and disposition[0].lower() == b"attachment"
    parameters = _parameters(disposition[1] if disposition and len(disposition) > 1 else None)
    content_parameters = _parameters(body[2])
    name = parameters.get("filename") or content_parameters.get("name") or ""
    if is_invitation(f"{kind}/{subtype}", name):
        yield UntouchedPart(section or "1")
        return
    if kind == "text" and not name and not is_attachment:
        # The message text itself, kept so its start can be shown without downloading the attachments.
        yield TextPart(
            part=section or "1",
            subtype=subtype,
            charset=content_parameters.get("charset", "").lower(),
            encoding=encoding.decode(),
            size=size,
        )
        return
    yield Attachment(
        part=section or "1",
        name=name,
        content_type=f"{kind}/{subtype}",
        size=_decoded_size(size, encoding),
        inline=bool(content_id) and not is_attachment,
        encoding=encoding.decode(),
    )


def _decoded_size(size: int, encoding: bytes) -> int:
    # Base64 turns 57 bytes into a 78-byte line, counting the line ending.
    return round(size * 57 / 78) if encoding == b"base64" else size


def _parameters(pairs) -> dict[str, str]:
    """Parameter names to values, including the extended and split forms of RFC 2231."""
    pieces: dict[str, list] = {}
    plain: dict[str, bytes] = {}  # those in the simple form. Many programs send a name in both.
    for i in range(0, len(pairs or []) - 1, 2):
        raw = pairs[i] or b""
        key, star, rest = raw.decode("ascii", "replace").lower().partition("*")
        if not star:
            plain.setdefault(key, pairs[i + 1] or b"")
            continue
        extended = rest.endswith("*") or (not rest and raw.endswith(b"*"))
        pieces.setdefault(key, []).append((int(rest.rstrip("*") or 0), extended, pairs[i + 1] or b""))
    result = {key: _text(value) for key, value in plain.items()}
    for key, parts in pieces.items():
        parts.sort(key=lambda part: part[0])
        value = b"".join(part[2] for part in parts)
        if any(part[1] for part in parts) and value.count(b"'") >= 2:
            charset, _, encoded = value.decode("ascii", "replace").split("'", 2)
            try:
                result[key] = unquote(encoded, encoding=charset or "utf-8", errors="replace")
            except LookupError:
                result[key] = unquote(encoded, errors="replace")
        else:
            result[key] = _text(value)
    return result


def _text(value: bytes | None) -> str:
    if not value:
        return ""
    text = value.decode("utf-8", "replace")
    try:
        return str(make_header(decode_header(text)))
    except LookupError, UnicodeError, ValueError, HeaderParseError:
        return text


def decode_label(value: bytes) -> str:
    """Gmail label names over IMAP use modified UTF-7 (RFC 3501) for letters outside ASCII."""

    def replace(match: re.Match) -> str:
        encoded = match.group(1)
        if not encoded:
            return "&"
        data = encoded.replace(",", "/")
        return base64.b64decode(data + "=" * (-len(data) % 4)).decode("utf-16-be")

    return re.sub(r"&([^-]*)-", replace, value.decode("ascii", "replace"))
