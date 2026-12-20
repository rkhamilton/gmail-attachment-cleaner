"""Sign-in, the test-account guard, Gmail API and IMAP access, and the ledger."""

import imaplib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials

SCOPES = ["https://mail.google.com/"]
API = "https://gmail.googleapis.com/gmail/v1/users/me"
UPLOAD_API = "https://gmail.googleapis.com/upload/gmail/v1/users/me"

PRIVATE = Path(__file__).resolve().parents[2] / "scratch" / "google-api-test"
CLIENT_FILE = PRIVATE / "client.json"
TOKEN_FILE = PRIVATE / "token.json"
ACCOUNT_FILE = PRIVATE / "account.json"
LEDGER_FILE = PRIVATE / "ledger.jsonl"
ORIGINALS = PRIVATE / "originals"

BULK_LABEL = "Speed test"


def stop(message):
    sys.exit(f"Stopped: {message}")


def write_private(path, text):
    """Write a file that only this user can read."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


class Gmail:
    """The Gmail API, for the test account only."""

    def __init__(self, creds):
        self.creds = creds
        self.http = AuthorizedSession(creds)

    def call(self, method, path, *, base=API, allow_404=False, **kwargs):
        # Only reads are retried after a server error. Repeating a write that
        # may have succeeded could create a second copy of a message.
        for attempt in range(8):
            response = self.http.request(method, base + path, timeout=120, **kwargs)
            if response.ok:
                return response.json() if response.content else {}
            if response.status_code == 404 and allow_404:
                return None
            rate_limited = response.status_code == 429 or (
                response.status_code == 403 and "ateLimitExceeded" in response.text
            )
            server_error = response.status_code >= 500 and method == "GET"
            if not (rate_limited or server_error):
                break
            time.sleep(min(2**attempt, 30))
        raise RuntimeError(f"{method} {path} failed: {response.status_code} {response.text[:500]}")

    def profile(self):
        return self.call("GET", "/profile")

    def message(self, message_id, fmt="minimal"):
        """A message, or None if it no longer exists."""
        return self.call("GET", f"/messages/{message_id}", params={"format": fmt}, allow_404=True)

    def search(self, query, limit=None):
        ids, token = [], None
        while True:
            params = {"q": query, "maxResults": 500}
            if token:
                params["pageToken"] = token
            page = self.call("GET", "/messages", params=params)
            ids += [m["id"] for m in page.get("messages", [])]
            token = page.get("nextPageToken")
            if not token or (limit and len(ids) >= limit):
                return ids[:limit]

    def insert(self, raw, label_ids, thread_id=None):
        """Add a message to the mailbox, dated by its Date header. Sends nothing."""
        metadata = {"labelIds": sorted(label_ids)}
        if thread_id:
            metadata["threadId"] = thread_id
        boundary = f"upload-{os.urandom(16).hex()}"
        body = b"".join([
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode(),
            json.dumps(metadata).encode(),
            f"\r\n--{boundary}\r\nContent-Type: message/rfc822\r\n\r\n".encode(),
            raw,
            f"\r\n--{boundary}--\r\n".encode(),
        ])
        return self.call(
            "POST", "/messages", base=UPLOAD_API,
            params={"uploadType": "multipart", "internalDateSource": "dateHeader"},
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
            data=body,
        )

    def label_names(self):
        """Label ID to name."""
        return {item["id"]: item["name"] for item in self.call("GET", "/labels")["labels"]}

    def ensure_label(self, name):
        for label_id, existing in self.label_names().items():
            if existing == name:
                return label_id
        return self.call("POST", "/labels", json={"name": name})["id"]


def load_credentials():
    if not TOKEN_FILE.exists():
        stop("not signed in. Run signin.py first.")
    creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds.valid:
        creds.refresh(Request())
        write_private(TOKEN_FILE, creds.to_json())
    return creds


def test_address():
    if not ACCOUNT_FILE.exists():
        stop("no test account recorded. Run signin.py first.")
    return json.loads(ACCOUNT_FILE.read_text())["address"]


def connect():
    """The Gmail API, after checking that this is the test account."""
    gmail = Gmail(load_credentials())
    actual, expected = gmail.profile()["emailAddress"], test_address()
    if actual.lower() != expected.lower():
        stop(f"signed in as {actual}, but the test account is {expected}.")
    return gmail


def connect_imap():
    """IMAP with the 'All Mail' folder open read-only."""
    address = test_address()
    creds = load_credentials()
    imap = imaplib.IMAP4_SSL("imap.gmail.com", timeout=120)
    imap.authenticate("XOAUTH2", lambda _: f"user={address}\x01auth=Bearer {creds.token}\x01\x01".encode())
    # The folder's name depends on the account's language, so find it by its flag.
    _, folders = imap.list()
    for folder in folders:
        if rb"\All" in folder:
            name = folder.rsplit(b' "/" ', 1)[1].decode()
            status, detail = imap.select(name, readonly=True)
            if status != "OK":
                stop(f"could not open {name}: {detail}")
            return imap
    stop("IMAP doesn't show the All Mail folder. In Gmail, open Settings, Labels, and tick 'Show in IMAP' for All Mail.")


def record(event, **fields):
    """Append to the ledger. Scripts only delete messages that are listed here."""
    LEDGER_FILE.parent.mkdir(parents=True, exist_ok=True)
    entry = {"event": event, "at": datetime.now(timezone.utc).isoformat(), **fields}
    with LEDGER_FILE.open("a") as f:
        f.write(json.dumps(entry) + "\n")


def ledger():
    if not LEDGER_FILE.exists():
        return []
    return [json.loads(line) for line in LEDGER_FILE.read_text().splitlines()]


def report(checks):
    """Print named checks as (passed, detail). True if all passed."""
    for name, (passed, detail) in checks.items():
        print(f"  {'PASS' if passed else 'FAIL'}  {name}{f': {detail}' if detail else ''}")
    return all(passed for passed, _ in checks.values())
