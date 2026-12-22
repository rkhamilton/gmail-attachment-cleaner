"""The Gmail API, which the app uses to change emails. (It reads them over IMAP: see reader.py.)

Google limits how much each person may use the API. Every request goes through one place here, which counts
its published cost before sending it, waits when a minute's allowance is used up, sends one request at a
time, and stops everything at the first sign that Google is slowing the account down.
"""

import base64
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

import requests

from .google import NetworkError, SignInExpired
from .reader import PauseFile, next_pause
from .rebuild import MARKER
from .records import Records
from .storage import write_private

log = logging.getLogger(__name__)

HOST = "https://gmail.googleapis.com"
API = f"{HOST}/gmail/v1/users/me"
UPLOAD_API = f"{HOST}/upload/gmail/v1/users/me"
TIMEOUT = 120

# What each request costs, in Google's quota units, as published on 2026-12-21:
# https://developers.google.com/workspace/gmail/api/guides/quotas
type Method = Literal[
    "messages.get", "messages.get.raw", "messages.insert", "messages.list", "messages.modify",
    "messages.trash", "messages.untrash", "threads.get",
]  # fmt: skip
UNITS: dict[Method, int] = {
    "messages.get": 20,
    "messages.get.raw": 60,
    "messages.insert": 25,
    "messages.list": 5,
    "messages.modify": 5,
    "messages.trash": 20,
    "messages.untrash": 5,
    "threads.get": 40,
}
UNITS_PER_MINUTE = 5000  # of the 6,000 Google allows each person
MINUTE = 61  # seconds, with one to spare
# Google gives 500 MB a day for uploads over IMAP, and says the API's limit equals it.
UPLOADS_PER_DAY = 250_000_000
DAY = 24 * 3600
SET_ASIDE = ("in:snoozed", "is:muted")
LIMIT_REASONS = ("rateLimitExceeded", "userRateLimitExceeded", "dailyLimitExceeded", "quotaExceeded")


@dataclass(frozen=True)
class Request:
    method: str
    url: str
    token: str
    params: list[tuple[str, str]] = field(default_factory=list)
    content_type: str | None = None
    body: bytes | None = None


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)


type Send = Callable[[Request], Response]  # raises NetworkError if no answer came


def send_to_google(request: Request) -> Response:
    headers = {"Authorization": f"Bearer {request.token}"}
    if request.content_type:
        headers["Content-Type"] = request.content_type
    try:
        response = requests.request(
            request.method,
            request.url,
            params=request.params,
            headers=headers,
            data=request.body,
            timeout=TIMEOUT,
        )
    except requests.RequestException as error:
        raise NetworkError() from error
    return Response(
        response.status_code, response.content, {k.lower(): v for k, v in response.headers.items()}
    )


class LimitReached(Exception):
    """The app isn't using the Gmail API until `until`: Google pushed back, or a day's uploads are used up."""

    def __init__(self, until: datetime, daily: bool = False):
        super().__init__(until)
        self.until = until
        self.daily = daily  # the app's own limit on a day's uploads, not a sign from Google


class Refused(Exception):
    """Gmail answered that it won't do this request."""


@dataclass(frozen=True)
class Info:
    id: str
    thread_id: str
    labels: frozenset[str]  # Gmail's label IDs, UNREAD included
    date: datetime  # Gmail's own date for it

    @property
    def in_trash(self) -> bool:
        return "TRASH" in self.labels


class Usage:
    """What the app has used of Google's limits. Saved with each request, so a restart doesn't reset it."""

    def __init__(self, path: Path, now: float):
        self.path = path
        try:
            saved = json.loads(path.read_text()) if path.exists() else {}
        except ValueError:
            # Unknown, so assume the last minute is used up, and half of the day's uploads: with another
            # whole day's worth, that still stays under what Google allows.
            log.warning("The record of what the app has used couldn't be read")
            saved = {"units": [[now, UNITS_PER_MINUTE]], "uploads": [[now, UPLOADS_PER_DAY // 2]]}
        self.units: list[list[float]] = saved.get("units", [])  # [when, units]
        self.uploads: list[list[float]] = saved.get("uploads", [])  # [when, bytes]
        self.total = 0  # units since the app started

    def _recent(self, now: float) -> None:
        # A time in the future means the clock was put back: count it as now.
        self.units = [[min(t, now), n] for t, n in self.units if t > now - MINUTE]
        self.uploads = [[min(t, now), n] for t, n in self.uploads if t > now - DAY]

    def wait_for_units(self, units: int, now: float) -> float:
        """Seconds until this many units fit in the minute before."""
        self._recent(now)
        return _wait(self.units, units, UNITS_PER_MINUTE, MINUTE, now)

    def wait_for_upload(self, size: int, now: float) -> float:
        self._recent(now)
        return _wait(self.uploads, size, UPLOADS_PER_DAY, DAY, now)

    def record(self, units: int, uploaded: int, now: float) -> None:
        self.total += units
        self.units.append([now, units])
        if uploaded:
            self.uploads.append([now, uploaded])
        write_private(self.path, json.dumps({"units": self.units, "uploads": self.uploads}).encode())


def _wait(used: list[list[float]], more: float, limit: float, period: float, now: float) -> float:
    over = sum(n for _, n in used) + more - limit
    for when, n in used:
        if over <= 0:
            break
        over -= n
        if over <= 0:
            return max(0.0, when + period - now)
    return 0.0


class Gmail:
    def __init__(
        self,
        send: Send,
        access_token: Callable[[], str],
        folder: Path,
        on_change: Callable[[], None] = lambda: None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        records: Records | None = None,
    ):
        self.send = send
        self.access_token = access_token
        self.usage = Usage(folder / "gmail-api-usage.json", clock())
        self.pause_file = PauseFile(folder / "gmail-api-pause.json")
        self.on_change = on_change
        self.clock = clock
        self.sleep = sleep
        self.records = records
        self._pause = self.pause_file.load()
        self._token: str | None = None
        self._lock = threading.Lock()

    @property
    def paused_until(self) -> datetime | None:
        pause = self._pause
        return pause.until if pause and pause.until > self._now() else None

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), UTC)

    # What the app asks of Gmail

    def info(self, message_id: str) -> Info | None:
        """An email's labels, conversation and date, or None if it no longer exists."""
        found = self._call("messages.get", "GET", f"/messages/{message_id}", [("format", "minimal")])
        return _info(found) if found else None

    def raw(self, message_id: str) -> tuple[Info, bytes] | None:
        found = self._call("messages.get.raw", "GET", f"/messages/{message_id}", [("format", "raw")])
        if not found:
            return None
        encoded = found["raw"]
        return _info(found), base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))

    def insert(self, raw: bytes, labels: list[str], thread_id: str) -> str:
        """Add an email to the mailbox, dated by its Date header. Sends nothing. Returns its ID.

        If this raises NetworkError, the email may have been added all the same.
        """
        edge = f"upload-{uuid4().hex}"
        about = json.dumps({"labelIds": labels, "threadId": thread_id})
        body = b"".join(
            [
                f"--{edge}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{about}\r\n".encode(),
                f"--{edge}\r\nContent-Type: message/rfc822\r\n\r\n".encode(),
                raw,
                f"\r\n--{edge}--\r\n".encode(),
            ]
        )
        found = self._call(
            "messages.insert",
            "POST",
            "/messages",
            [("uploadType", "multipart"), ("internalDateSource", "dateHeader")],
            base=UPLOAD_API,
            content_type=f"multipart/related; boundary={edge}",
            body=body,
        )
        if not found:
            raise Refused("messages.insert: 404")
        return found["id"]

    def trash(self, message_id: str) -> bool:
        """Move an email to Trash. False if it no longer exists. Doing it twice does no harm."""
        return self._call("messages.trash", "POST", f"/messages/{message_id}/trash") is not None

    def untrash(self, message_id: str) -> bool:
        return self._call("messages.untrash", "POST", f"/messages/{message_id}/untrash") is not None

    def modify(self, message_id: str, add: set[str], remove: set[str]) -> set[str] | None:
        """Change an email's labels. Returns those it has now, or None if it no longer exists."""
        body = json.dumps({"addLabelIds": sorted(add), "removeLabelIds": sorted(remove)}).encode()
        path = f"/messages/{message_id}/modify"
        found = self._call("messages.modify", "POST", path, content_type="application/json", body=body)
        return None if found is None else set(found.get("labelIds", []))

    def copies(self, mark: str, thread_id: str, message_id_header: str | None, date: datetime) -> list[str]:
        """The copies the app added with this mark that aren't in Trash.

        Looks in the conversation, which shows them at once, and everywhere, because Gmail sometimes puts
        one in another conversation.
        """
        params = [("format", "metadata"), ("metadataHeaders", MARKER)]
        refused = None
        try:
            thread = self._call("threads.get", "GET", f"/threads/{thread_id}", params) or {}
        except Refused as error:
            thread, refused = {}, error  # the search may still find it
        found = [m["id"] for m in thread.get("messages", []) if _is_copy(m, mark)]
        if message_id_header:
            query = f"rfc822msgid:{message_id_header.strip().strip('<>')}"
        else:  # a copy's date is within an hour of its original's
            when = int(date.timestamp())
            query = f"after:{when - 3660} before:{when + 3660}"
        for item in self._list([("q", query)]):
            if item["id"] in found:
                continue
            message = self._call("messages.get", "GET", f"/messages/{item['id']}", params)
            if message and _is_copy(message, mark):
                found.append(message["id"])
        if refused and not found:
            raise refused  # not finding it means nothing if one of the two places couldn't be looked in
        return found

    def trashed(self) -> set[str]:
        """The IDs of everything in Trash."""
        return {m["id"] for m in self._list([("labelIds", "TRASH"), ("includeSpamTrash", "true")])}

    def set_aside(self) -> set[str]:
        """The conversations the person has snoozed or muted. Only a search shows it: they aren't labels."""
        return {m["threadId"] for q in SET_ASIDE for m in self._list([("q", q)])}

    def _list(self, params: list[tuple[str, str]]) -> list[dict]:
        """Every email that matches, a page at a time."""
        found: list[dict] = []
        page = ""
        while True:
            asked = [*params, ("maxResults", "500"), *([("pageToken", page)] if page else [])]
            listed = self._call("messages.list", "GET", "/messages", asked) or {}
            found += listed.get("messages", [])
            page = listed.get("nextPageToken", "")
            if not page:
                return found

    # Sending

    def _call(
        self,
        name: Method,
        method: str,
        path: str,
        params: list[tuple[str, str]] | None = None,
        *,
        base: str = API,
        content_type: str | None = None,
        body: bytes | None = None,
    ) -> dict | None:
        """One request, or None if Gmail says there is no such email."""
        with self._lock:
            for attempt in (1, 2):
                self._make_room(UNITS[name], len(body or b"") if name == "messages.insert" else 0)
                if self._token is None:
                    self._token = self.access_token()
                response = Response(0)
                try:
                    response = self.send(
                        Request(method, base + path, self._token, params or [], content_type, body)
                    )
                finally:
                    if self.records:
                        self.records.transferred("api", "cleaning", len(response.body), len(body or b""))
                if response.status == 401 and attempt == 1:
                    self._token = None  # they last an hour
                    continue
                break
        if 200 <= response.status < 300:
            try:
                return json.loads(response.body) if response.body else {}
            except ValueError:
                raise NetworkError() from None  # the answer was cut short; what was asked may be done
        reason = _reason(response)
        if response.status == 404:
            return None
        if response.status == 401:
            raise SignInExpired()
        if response.status == 429 or (response.status == 403 and reason in LIMIT_REASONS):
            self._pushed_back(name, response, reason)
        log.warning("Gmail answered %s with %d %s", name, response.status, reason)
        if response.status >= 500:
            raise NetworkError()
        raise Refused(f"{name}: {response.status} {reason}")

    def wait_for_room(self, units: int) -> None:
        """Wait until requests costing this much can follow each other without waiting."""
        while wait := self.usage.wait_for_units(units, self.clock()):
            self.sleep(wait)

    def _make_room(self, units: int, uploading: int) -> None:
        """Wait until the request fits in Google's limits, and count it."""
        if until := self.paused_until:
            raise LimitReached(until)
        if wait := self.usage.wait_for_upload(uploading, self.clock()) if uploading else 0:
            raise LimitReached(self._now() + timedelta(seconds=wait), daily=True)
        self.wait_for_room(units)
        self.usage.record(units, uploading, self.clock())

    def _pushed_back(self, name: str, response: Response, reason: str) -> None:
        now = self._now()
        previous = self._pause
        if previous and previous.until < now - timedelta(days=1):
            previous = None  # a day went by without trouble
        self._pause = next_pause(previous, now, at_least=_retry_time(response, now))
        self.pause_file.save(self._pause)
        if self.records:
            units = round(sum(n for _, n in self.usage.units))
            self.records.pushed_back("api", f"{response.status} {reason}", self._pause.until, units)
        log.warning(
            "Google limited %s (%d %s); pausing until %s",
            name,
            response.status,
            reason,
            self._pause.until.isoformat(),
        )
        self.on_change()
        raise LimitReached(self._pause.until)


def _info(message: dict) -> Info:
    return Info(
        id=message["id"],
        thread_id=message["threadId"],
        labels=frozenset(message.get("labelIds", [])),
        date=datetime.fromtimestamp(int(message["internalDate"]) / 1000, UTC),
    )


def _is_copy(message: dict, mark: str) -> bool:
    headers = message.get("payload", {}).get("headers", [])
    marked = any(h["name"].lower() == MARKER.lower() and h["value"].strip() == mark for h in headers)
    return marked and "TRASH" not in message.get("labelIds", [])


def _reason(response: Response) -> str:
    try:
        errors = json.loads(response.body)["error"].get("errors") or [{}]
        return errors[0].get("reason", "")
    except ValueError, KeyError, AttributeError, TypeError:
        return ""


def _retry_time(response: Response, now: datetime) -> datetime | None:
    """When Google says to try again: in a header, or in the message ("Retry after 2026-12-21T20:00:00Z")."""
    after = response.headers.get("retry-after", "")
    if after.isdigit():
        return now + timedelta(seconds=int(after))
    try:
        if after:
            return parsedate_to_datetime(after)
        if found := re.search(rb"Retry after (\d{4}-[\d:.T-]+Z)", response.body):
            return datetime.fromisoformat(found.group(1).decode())
    except ValueError:
        pass
    return None
