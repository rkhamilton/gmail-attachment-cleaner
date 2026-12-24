"""Stand-ins for Google and Gmail's IMAP folder, so tests run without a network."""

import base64
import itertools
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from email import message_from_bytes
from email.utils import format_datetime, parsedate_to_datetime
from urllib.parse import urlparse

from gmail_attachment_cleaner.gmail import Request, Response
from gmail_attachment_cleaner.google import Key, PendingSignIn, SignInExpired, SignInProblem
from gmail_attachment_cleaner.imap import (
    HEADER,
    START,
    Attachment,
    LabelState,
    MessageDetails,
    Outline,
    Recipient,
    Section,
    TextPart,
    is_invitation,
)

ADDRESS = "person@example.com"
FILE = b"QUJDRA=="  # an attachment as stored, unless a test gives its own
KEY_FILE = json.dumps(
    {
        "installed": {
            "client_id": "id.apps.googleusercontent.com",
            "client_secret": "secret",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }
).encode()


NOT_FOUND = Response(404, b'{"error": {"code": 404, "message": "Requested entity was not found."}}')


class FakeGoogle:
    """Both of an account's tokens are its address, so a test sees whose are used."""

    def __init__(self):
        self.address_of_account = ADDRESS
        self.exchange_problem: str | None = None
        self.api_enabled = True
        self.sign_in_expired = False

    def authorization_url(
        self, key: Key, redirect_uri: str, state: str, code_challenge: str, account: str | None
    ) -> str:
        return f"https://accounts.example/auth?state={state}&redirect_uri={redirect_uri}"

    def exchange_code(self, key: Key, code: str, redirect_uri: str, code_verifier: str) -> PendingSignIn:
        if self.exchange_problem:
            raise SignInProblem(self.exchange_problem)
        return PendingSignIn(key, self.address_of_account, self.address_of_account)

    def address(self, access_token: str) -> str:
        if not self.api_enabled:
            raise SignInProblem("api_not_enabled")
        return access_token

    def access_token(self, key: Key, refresh_token: str) -> str:
        if self.sign_in_expired:
            raise SignInExpired()
        return refresh_token


def message(
    uid: int,
    *,
    labels=("\\Inbox",),
    read=False,
    attachments=1,
    size=1000,
    files: list[tuple[str, str, int]] | None = None,  # (name, content type, size), instead of `attachments`
    sender=("Pat", "pat@example.com"),
    to: list[tuple[str, str]] | None = None,
    subject: str | None = None,
    date: datetime | None = None,
    thread: int | None = None,
) -> MessageDetails:
    if files is None:
        files = [(f"file{n}.jpg", "image/jpeg", size // 2) for n in range(attachments)]
    return MessageDetails(
        uid=uid,
        id=f"{uid:x}0",
        thread_id=f"{thread or uid:x}0",
        date=date or datetime(2020, 1, 1, tzinfo=UTC) + timedelta(days=uid),
        sender_name=sender[0],
        sender_address=sender[1],
        subject=f"Message {uid}" if subject is None else subject,
        size=size,
        labels=list(labels),
        read=read,
        attachments=[
            Attachment(str(n + 2), name, content_type, file_size, False, "base64")
            for n, (name, content_type, file_size) in enumerate(files)
        ],
        text_parts=[TextPart("1", "plain", "utf-8", "7bit", 120)],
        recipients=[Recipient("to", name, address) for name, address in (to or [("", ADDRESS)])],
    )


@dataclass
class Stored:
    """An email as the Gmail API sees it."""

    id: str
    thread_id: str
    labels: set[str]
    date: datetime
    raw: bytes | None  # None for the emails a test starts with: see FakeGmail._raw


# IMAP's names for Gmail's own labels, and the API's.
API_LABELS = {
    "\\Inbox": "INBOX",
    "\\Sent": "SENT",
    "\\Draft": "DRAFT",
    "\\Starred": "STARRED",
    "\\Important": "IMPORTANT",
}


class FakeGmail:
    """One account's mailbox. open() returns a connection to All Mail, like ImapMailbox, and send()
    answers the Gmail API. What changes through one shows in the other."""

    def __init__(self, messages=(), uidvalidity=1, address=ADDRESS):
        self.address = address
        self.messages: dict[int, MessageDetails] = {m.uid: m for m in messages}
        self.uidvalidity = uidvalidity
        self.failures: list[Exception] = []  # raised by the next calls, one each
        self.fetched: list[int] = []  # UIDs whose full details were requested
        self.label_requests = 0  # requests for the labels of a list of UIDs
        self.on_fetch = lambda: None
        self.condstore = True  # whether Gmail gives modification sequences
        self.requests = 0  # every request, including opening a connection
        self.highest_modseq = 100
        self.modseqs: dict[int, int] = {}  # UID to the modification sequence of its last change
        # The stored (encoded) bytes of each message's parts, by UID and part number.
        self.contents: dict[int, dict[str, bytes]] = {}
        self.part_requests: list[tuple[list[int], list[Section]]] = []
        self.cut_short: set[str] = set()  # parts that arrive without their end, or "whole" for whole emails
        self.opened = 0  # connections opened
        self.closed = 0  # connections closed
        # The API's side.
        self.stored = {m.id: _stored(m) for m in messages}
        self._copy_ids = (f"c{n:x}" for n in itertools.count(len(self.stored)))  # never used twice
        self.trashed: dict[str, MessageDetails] = {}  # emails with attachments, while in Trash
        self.sent: list[Request] = []  # every API request
        self.whole: list[str] = []  # the originals downloaded whole
        self.api_failures: list[Exception | Response | None] = []  # for the next requests; None lets one by
        self.set_aside: dict[str, set[str]] = {"in:snoozed": set(), "is:muted": set()}  # conversations
        self.set_aside_failures: list[Exception | Response | None] = []  # for the searches that find those
        self.lose_answers = False  # do what's asked, then fail as if the connection had dropped
        self.on_request: Callable[[str, Request], None] = lambda name, request: None  # before each is done
        self.alter_copy: Callable[[Stored], None] = lambda copy: None  # as if Gmail stored it differently

    def open(self, address: str = ADDRESS, access_token: str = "access-token") -> FakeMailbox:
        self._maybe_fail()
        self.opened += 1
        return FakeMailbox(self)

    def relabel(self, uid: int, labels: list[str], read: bool) -> None:
        self.messages[uid] = replace(self.messages[uid], labels=labels, read=read)
        self.highest_modseq += 1
        self.modseqs[uid] = self.highest_modseq

    # The Gmail API

    def outside_trash(self) -> dict[str, Stored]:
        return {i: m for i, m in self.stored.items() if "TRASH" not in m.labels}

    def send(self, request: Request) -> Response:
        parts = urlparse(request.url).path.partition("/users/me/")[2].split("/")
        if parts == ["profile"]:
            return _ok({"emailAddress": self.address})
        params = dict(request.params)
        verb = parts[2] if len(parts) > 2 else {"POST": "insert"}.get(request.method, "get")
        name = parts[0] + "." + ("list" if verb == "get" and len(parts) == 1 else verb)
        self.on_request(name, request)
        if (query := params.get("q")) in self.set_aside:
            # Apart from the rest, because it isn't a step in cleaning an email: one search serves many.
            if self.set_aside_failures and (failure := self.set_aside_failures.pop(0)):
                return _answer(failure)
            found = [m for m in self.outside_trash().values() if m.thread_id in self.set_aside[query]]
            return _ok({"messages": [{"id": m.id, "threadId": m.thread_id} for m in found]})
        self.sent.append(request)
        failure = self.api_failures.pop(0) if self.api_failures else None
        if failure and not self.lose_answers:
            return _answer(failure)
        response = self._answer(name, parts, params, request)
        return _answer(failure) if failure else response

    def _answer(self, name: str, parts: list[str], params: dict, request: Request) -> Response:
        if name == "messages.insert":
            about, raw = _uploaded(request)
            message = message_from_bytes(raw)
            copy = Stored(
                id=next(self._copy_ids),
                thread_id=about["threadId"],
                labels=set(about["labelIds"]),
                date=parsedate_to_datetime(message["Date"]),
                raw=raw,
            )
            self.stored[copy.id] = copy
            self.alter_copy(copy)
            return _ok({"id": copy.id})
        if name == "messages.list":
            if params.get("labelIds") == "TRASH":
                found = [m for m in self.stored.values() if "TRASH" in m.labels]
            else:
                found = [m for m in self.outside_trash().values() if _matches(m, params["q"])]
            return _ok({"messages": [{"id": m.id} for m in found]})
        if name == "threads.get":
            found = [m for m in self.stored.values() if m.thread_id == parts[1]]
            return _ok({"messages": [_described(m, params) for m in found]}) if found else NOT_FOUND
        message = self.stored.get(parts[1])
        if message is None:
            return NOT_FOUND
        if name == "messages.trash" and "TRASH" not in message.labels:
            # Gmail takes it out of Spam too, so untrashed it is in neither the Inbox nor Spam.
            message.labels = (message.labels - {"INBOX", "SPAM"}) | {"TRASH"}
            for uid, details in list(self.messages.items()):
                if details.id == message.id:
                    self.trashed[message.id] = self.messages.pop(uid)
                    self.contents[-uid] = self.contents.get(uid, {})
        elif name == "messages.untrash" and "TRASH" in message.labels:
            message.labels = message.labels - {"TRASH"}
            if details := self.trashed.pop(message.id, None):
                uid = max(self.messages, default=details.uid) + 100_000
                self.contents[uid] = self.contents.pop(-details.uid, {})
                self.messages[uid] = replace(details, uid=uid)
        elif name == "messages.get" and params.get("format") == "raw" and message.raw is None:
            self.whole.append(message.id)
            return _ok(_described(replace(message, raw=self._cut("whole", self._raw(message.id))), params))
        elif name == "messages.modify":
            change = json.loads(request.body)
            if not change["addLabelIds"] and not change["removeLabelIds"]:
                return Response(400)
            message.labels = (message.labels | set(change["addLabelIds"])) - set(change["removeLabelIds"])
        return _ok(_described(message, params))

    def _cut(self, part: str, data: bytes) -> bytes:
        if part not in self.cut_short:
            return data
        # Not easy to notice: a whole email still has all its parts, and base64 is still valid.
        return data[:-2] if part == "whole" else data[:-4]

    def _raw(self, message_id: str) -> bytes:
        """The whole of an email that the test started with, from what it shows over IMAP."""
        [details] = [m for m in self.messages.values() if m.id == message_id]
        return _joined(self.parts(details))

    def listed(self, details: MessageDetails) -> MessageDetails:
        """An email as Gmail lists it, with its true size: as the test says, or larger if its parts are. Its
        text has its true size too. An invitation isn't among its files."""
        stored = self._unfilled(details)
        texts = [replace(text, size=len(stored[text.part])) for text in details.text_parts]
        files = [a for a in details.attachments if not is_invitation(a.content_type, a.name)]
        size = max(details.size, len(_joined(stored)))
        return replace(details, size=size, text_parts=texts, attachments=files)

    def parts(self, details: MessageDetails) -> dict[str, bytes]:
        """Every part of an email as it is stored. Its first file ends with as many spaces as make the email
        as large as the test says. They change nothing in a file that is stored as base64."""
        stored = self._unfilled(details)
        if details.attachments:
            stored[details.attachments[0].part] += b" " * (details.size - len(_joined(stored)))
        return stored

    def _unfilled(self, details: MessageDetails) -> dict[str, bytes]:
        stored = self.headers(details)
        for a in details.attachments:
            stored[f"{a.part}.MIME"] = (
                f'Content-Type: {a.content_type}; name="{a.name}"\r\n'
                f'Content-Disposition: attachment; filename="{a.name}"\r\n'
                f"Content-Transfer-Encoding: {a.encoding}\r\n\r\n"
            ).encode()
            stored[a.part] = FILE
        return stored | self.contents.get(details.uid, {})

    def headers(self, details: MessageDetails) -> dict[str, bytes]:
        """The header of an email and of its text, and its text, unless a test gives its own."""
        header = (
            f"From: {details.sender_name} <{details.sender_address}>\r\nSubject: {details.subject}\r\n"
            f"Date: {format_datetime(details.date)}\r\nMessage-ID: <{details.id}@example.com>\r\n"
            'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="B"\r\n\r\n'
        )
        return {
            "HEADER": header.encode(),
            "1.MIME": b"Content-Type: text/plain; charset=utf-8\r\n\r\n",
            "1": f"Hello from {details.subject}".encode(),
        }

    def empty_trash(self) -> None:
        self.stored = self.outside_trash()

    def _maybe_fail(self) -> None:
        self.requests += 1
        if self.failures:
            raise self.failures.pop(0)


class FakeMailbox:
    def __init__(self, gmail: FakeGmail):
        self.gmail = gmail
        self.received = 0
        self.closed = False
        self._select()

    def _select(self) -> None:
        self.uidvalidity = self.gmail.uidvalidity
        self.highest_modseq = self.gmail.highest_modseq if self.gmail.condstore else None

    def reselect(self) -> None:
        self.gmail._maybe_fail()
        self._select()

    def outlines(self, uids: list[int]) -> dict[int, Outline]:
        self.gmail._maybe_fail()
        found = {}
        for uid in uids:
            if m := self.gmail.messages.get(uid):
                stored, listed = self.gmail.parts(m), self.gmail.listed(m)
                texts, files = listed.text_parts, listed.attachments
                sizes = {p.part: len(stored[p.part]) for p in [*texts, *m.attachments]}
                groups, edges = {"": "mixed"}, {"": b"B"}
                untouched = [a.part for a in m.attachments if a not in files]
                found[uid] = Outline(m.id, files, texts, groups, {}, sizes, edges, untouched)
        return found

    def parts(self, uids: list[int], sections: list[Section]) -> dict[int, dict[Section, bytes]]:
        self.gmail._maybe_fail()
        self.gmail.part_requests.append((sorted(uids), sections))
        found = {}
        for uid in uids:
            if m := self.gmail.messages.get(uid):
                stored = self.gmail.parts(m)
                found[uid] = {
                    s: self.gmail._cut(s.part, stored[s.part])[s.start :][: s.length]
                    for s in sections
                    if s.part in stored
                }
                self.received += sum(map(len, found[uid].values()))
                if HEADER in found[uid]:
                    found[uid][START] = _joined(stored)[: START.length]
        return found

    def changed_since(self, modseq: int) -> dict[int, LabelState]:
        self.gmail._maybe_fail()
        return {
            uid: LabelState(m.labels, m.read)
            for uid, m in self.gmail.messages.items()
            if self.gmail.modseqs.get(uid, 0) > modseq
        }

    def search(self, query: str) -> list[int]:
        assert query == "has:attachment"
        self.gmail._maybe_fail()
        return sorted(self.gmail.messages)

    def details(self, uids: list[int]) -> list[MessageDetails]:
        self.gmail._maybe_fail()
        self.gmail.fetched += uids
        self.gmail.on_fetch()
        return [self.gmail.listed(m) for uid in uids if (m := self.gmail.messages.get(uid))]

    def label_states(self, uids: list[int]) -> dict[int, LabelState]:
        self.gmail._maybe_fail()
        self.gmail.label_requests += 1
        return {uid: LabelState(m.labels, m.read) for uid in uids if (m := self.gmail.messages.get(uid))}

    def close(self) -> None:
        self.closed = True
        self.gmail.closed += 1


def _joined(parts: dict[str, bytes]) -> bytes:
    """An email, from its parts."""
    numbers = sorted(int(part) for part in parts if part.isdigit())
    inside = (b"--B\r\n" + parts[f"{n}.MIME"] + parts[str(n)] + b"\r\n" for n in numbers)
    return parts["HEADER"] + b"".join(inside) + b"--B--\r\n"


def _stored(m: MessageDetails) -> Stored:
    labels = {API_LABELS.get(label, f"Label_{label}") for label in m.labels}
    return Stored(m.id, m.thread_id, labels | (set() if m.read else {"UNREAD"}), m.date, None)


def _ok(data: dict) -> Response:
    return Response(200, json.dumps(data).encode())


def _answer(failure: Exception | Response) -> Response:
    if isinstance(failure, Exception):
        raise failure
    return failure


def _matches(message: Stored, query: str) -> bool:
    if dates := re.fullmatch(r"after:(\d+) before:(\d+)", query):
        return int(dates[1]) < message.date.timestamp() < int(dates[2])
    return bool(message.raw) and query.removeprefix("rfc822msgid:").encode() in message.raw


def _described(message: Stored, params: dict) -> dict:
    found = {
        "id": message.id,
        "threadId": message.thread_id,
        "labelIds": sorted(message.labels),
        "internalDate": str(int(message.date.timestamp() * 1000)),
    }
    if params.get("format") == "raw":
        found["raw"] = base64.urlsafe_b64encode(message.raw).decode().rstrip("=")
    if params.get("format") == "metadata" and message.raw:
        name = params["metadataHeaders"]
        value = message_from_bytes(message.raw)[name]
        found["payload"] = {"headers": [{"name": name, "value": value}] if value else []}
    return found


def _uploaded(request: Request) -> tuple[dict, bytes]:
    edge = b"--" + request.content_type.partition("boundary=")[2].encode()
    _, about, message, _ = request.body.split(edge)
    raw = message.partition(b"\r\n\r\n")[2].removesuffix(b"\r\n")
    return json.loads(re.search(rb"\{.*\}", about).group(0)), raw
