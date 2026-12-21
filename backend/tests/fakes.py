"""Stand-ins for Google and Gmail's IMAP folder, so tests run without a network."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from gmail_attachment_cleaner.google import Key, PendingSignIn, SignInExpired, SignInProblem
from gmail_attachment_cleaner.imap import (
    Attachment,
    LabelState,
    MessageDetails,
    Recipient,
    Section,
    TextPart,
)

ADDRESS = "person@example.com"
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


class FakeGoogle:
    def __init__(self):
        self.address_of_account = ADDRESS
        self.exchange_problem: str | None = None
        self.api_enabled = True
        self.sign_in_expired = False

    def authorization_url(self, key: Key, redirect_uri: str, state: str, code_challenge: str) -> str:
        return f"https://accounts.example/auth?state={state}&redirect_uri={redirect_uri}"

    def exchange_code(self, key: Key, code: str, redirect_uri: str, code_verifier: str) -> PendingSignIn:
        if self.exchange_problem:
            raise SignInProblem(self.exchange_problem)
        return PendingSignIn(key, "refresh-token", "access-token")

    def address(self, access_token: str) -> str:
        if not self.api_enabled:
            raise SignInProblem("api_not_enabled")
        return self.address_of_account

    def access_token(self, key: Key, refresh_token: str) -> str:
        if self.sign_in_expired:
            raise SignInExpired()
        return "access-token"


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


class FakeGmail:
    """The All Mail folder of one account. open() returns a connection to it, like ImapMailbox."""

    def __init__(self, messages=(), uidvalidity=1):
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
        self.opened = 0  # connections opened
        self.closed = 0  # connections closed

    def open(self, address: str = ADDRESS, access_token: str = "access-token") -> FakeMailbox:
        self._maybe_fail()
        self.opened += 1
        return FakeMailbox(self)

    def relabel(self, uid: int, labels: list[str], read: bool) -> None:
        self.messages[uid] = replace(self.messages[uid], labels=labels, read=read)
        self.highest_modseq += 1
        self.modseqs[uid] = self.highest_modseq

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

    def parts(self, uids: list[int], sections: list[Section]) -> dict[int, dict[Section, bytes]]:
        self.gmail._maybe_fail()
        self.gmail.part_requests.append((sorted(uids), sections))
        found = {}
        for uid in uids:
            stored = self.gmail.contents.get(uid, {})
            answer = {
                section: stored[section.part][: section.length] if section.length else stored[section.part]
                for section in sections
                if section.part in stored
            }
            if uid in self.gmail.messages:
                found[uid] = answer
                self.received += sum(map(len, answer.values()))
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
        return [self.gmail.messages[uid] for uid in uids if uid in self.gmail.messages]

    def label_states(self, uids: list[int]) -> dict[int, LabelState]:
        self.gmail._maybe_fail()
        self.gmail.label_requests += 1
        return {uid: LabelState(m.labels, m.read) for uid in uids if (m := self.gmail.messages.get(uid))}

    def close(self) -> None:
        self.closed = True
        self.gmail.closed += 1
