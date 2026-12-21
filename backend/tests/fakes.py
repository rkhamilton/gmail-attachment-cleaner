"""Stand-ins for Google, the keychain and Gmail's IMAP folder, so tests run without a network."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from gmail_attachment_cleaner.google import Key, PendingSignIn, SavedSignIns, SignInExpired, SignInProblem
from gmail_attachment_cleaner.imap import Attachment, LabelState, MessageDetails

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


class FakeSavedSignIns(SavedSignIns):
    def __init__(self):
        self.tokens: dict[str, str] = {}

    def get(self, address: str) -> str | None:
        return self.tokens.get(address.lower())

    def save(self, address: str, refresh_token: str) -> None:
        self.tokens[address.lower()] = refresh_token

    def delete(self, address: str) -> None:
        self.tokens.pop(address.lower(), None)


def message(uid: int, *, labels=("\\Inbox",), read=False, attachments=1, size=1000) -> MessageDetails:
    return MessageDetails(
        uid=uid,
        id=f"{uid:x}0",
        thread_id=f"{uid:x}0",
        date=datetime(2020, 1, 1, tzinfo=UTC) + timedelta(days=uid),
        sender_name="Pat",
        sender_address="pat@example.com",
        subject=f"Message {uid}",
        size=size,
        labels=list(labels),
        read=read,
        attachments=[
            Attachment(str(n + 2), f"file{n}.jpg", "image/jpeg", size // 2, False) for n in range(attachments)
        ],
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
        self.throttled = False
        self.highest_modseq = 100
        self.modseqs: dict[int, int] = {}  # UID to the modification sequence of its last change

    def open(self, address: str = ADDRESS, access_token: str = "access-token") -> FakeMailbox:
        self._maybe_fail()
        return FakeMailbox(self)

    def relabel(self, uid: int, labels: list[str], read: bool) -> None:
        self.messages[uid] = replace(self.messages[uid], labels=labels, read=read)
        self.highest_modseq += 1
        self.modseqs[uid] = self.highest_modseq

    def _maybe_fail(self) -> None:
        if self.failures:
            raise self.failures.pop(0)


class FakeMailbox:
    def __init__(self, gmail: FakeGmail):
        self.gmail = gmail
        self.uidvalidity = gmail.uidvalidity
        self.highest_modseq = gmail.highest_modseq if gmail.condstore else None
        self.throttled = gmail.throttled
        self.received = 0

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
        pass
