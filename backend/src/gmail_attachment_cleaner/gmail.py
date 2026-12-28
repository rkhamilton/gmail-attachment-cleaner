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

from .email_parts import MARKER
from .google import NetworkError, SignInExpired, authorization, network_error
from .options import GOOGLES_DOWNLOADS, GOOGLES_UPLOADS, Limits, Transfers
from .reader import PauseFile, next_pause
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
    "getProfile", "messages.get", "messages.get.raw", "messages.insert", "messages.list", "messages.modify",
    "messages.trash", "messages.untrash", "threads.get",
]  # fmt: skip
UNITS: dict[Method, int] = {
    "getProfile": 1,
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
# The most in a day is the person's choice: see Transfers in options.py. Google publishes nothing by the hour.
DOWNLOADS_PER_HOUR = 500_000_000
DAY = 24 * 3600
HOUR = 3600
SLOT = 60  # seconds: what is downloaded in the same minute is counted together
SMALL_ANSWER = 2000  # bytes, about, for a request that downloads no contents
SET_ASIDE = ("in:snoozed", "is:muted")
_WITH_MARK = [("format", "metadata"), ("metadataHeaders", MARKER)]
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
    try:
        response = requests.request(
            request.method,
            request.url,
            params=request.params,
            headers={"Content-Type": request.content_type} if request.content_type else {},
            data=request.body,
            auth=authorization(request.token),
            timeout=TIMEOUT,
        )
    except requests.RequestException as error:
        raise network_error(error) from error
    return Response(
        response.status_code, response.content, {k.lower(): v for k, v in response.headers.items()}
    )


type Limit = Literal["google", "hour", "day"]  # Google pushed back, or the app's own allowance is used up


class LimitReached(Exception):
    """The app isn't using the Gmail API until `until`."""

    def __init__(self, until: datetime, limit: Limit = "google"):
        super().__init__(until)
        self.until = until
        self.limit: Limit = limit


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

    @property
    def in_spam(self) -> bool:
        return "SPAM" in self.labels


class Usage:
    """What the app has used of Google's limits. Saved with each request, so a restart doesn't reset it."""

    def __init__(self, path: Path, now: float):
        self.path = path
        try:
            saved = json.loads(path.read_text()) if path.exists() else {}
        except ValueError:
            # Unknown, so assume that all Google allows in a minute and in a day is used up.
            log.warning("The record of what the app has used couldn't be read")
            saved = {
                "units": [[now, UNITS_PER_MINUTE]],
                "uploads": [[now, GOOGLES_UPLOADS]],
                "downloads": [[now, GOOGLES_DOWNLOADS]],
            }
        self.units: list[list[float]] = saved.get("units", [])  # [when, units]
        self.uploads: list[list[float]] = saved.get("uploads", [])  # [when, bytes]
        self.downloads: list[list[float]] = saved.get("downloads", [])  # [start of the slot, bytes]
        self.total = 0  # units since the app started

    # Looking changes nothing here, because the interface's threads look while a run is recording.

    def wait_for_units(self, units: int, now: float) -> float:
        """Seconds until this many units fit in the minute before."""
        return _wait(_since(self.units, now, MINUTE), units, UNITS_PER_MINUTE, MINUTE, now)

    def wait_for_day(self, download: int, upload: int, limits: Limits, now: float) -> float:
        """Seconds until this many bytes fit in the 24 hours before."""
        day = DAY + SLOT
        downloads, uploads = _since(self.downloads, now, day), _since(self.uploads, now, DAY)
        return max(
            _wait(downloads, download, limits.downloads, day, now) if download else 0.0,
            _wait(uploads, upload, limits.uploads, DAY, now) if upload else 0.0,
        )

    def wait_for_hour(self, download: int, now: float) -> float:
        hour = HOUR + SLOT
        return _wait(_since(self.downloads, now, hour), download, DOWNLOADS_PER_HOUR, hour, now)

    def last_hour(self, now: float) -> float:
        """Bytes downloaded in it."""
        return sum(size for _, size in _since(self.downloads, now, HOUR + SLOT))

    def record(self, units: int, uploaded: int, expected: int, now: float) -> None:
        """Count a request about to be sent, whose answer is expected to be this many bytes."""
        self.units = _since(self.units, now, MINUTE)
        self.uploads = _since(self.uploads, now, DAY)
        self.downloads = _since(self.downloads, now, DAY + SLOT)
        self.total += units
        self.units.append([now, units])
        if uploaded:
            self.uploads.append([now, uploaded])
        self._download(expected, now)
        self._save()

    def answered(self, expected: int, received: int, now: float) -> None:
        """Count what came, in place of what was expected. A request with no answer stays as expected."""
        if received != expected:
            self._download(received - expected, now)
            self._save()

    def _download(self, size: int, now: float) -> None:
        slot = now // SLOT * SLOT
        if self.downloads and self.downloads[-1][0] == slot:
            self.downloads[-1][1] += size
        else:
            self.downloads.append([slot, size])

    def _save(self) -> None:
        saved = {"units": self.units, "uploads": self.uploads, "downloads": self.downloads}
        write_private(self.path, json.dumps(saved).encode())


def _since(used: list[list[float]], now: float, period: float) -> list[list[float]]:
    """What was used in this time. A time in the future means the clock was put back: it counts as now."""
    return [[min(when, now), n] for when, n in used if when > now - period]


def _wait(used: list[list[float]], more: float, limit: float, period: float, now: float) -> float:
    # An email larger than a low limit goes once nothing else counts, or it could never go.
    over = sum(n for _, n in used) + min(more, limit) - limit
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
        address: str | None = None,
        limits: Callable[[], Limits] = lambda: Transfers().limits(),
    ):
        self.limits = limits  # those the person has chosen by now
        self.address = address  # whose mailbox this must be, checked before anything else is asked
        self._checked = address is None
        self.send = send
        self.access_token = access_token
        self.folder = folder  # the account's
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
        return None if found is None else _info(found)

    def copy(self, message_id: str, mark: str) -> Info | None:
        """The same, and also None if it isn't the copy that the app added with this mark. Costs the same."""
        found = self._call("messages.get", "GET", f"/messages/{message_id}", _WITH_MARK)
        info = None if found is None else _info(found)
        return info if info and _has_mark(found, mark) else None

    def raw(self, message_id: str, size: int) -> tuple[Info, bytes] | None:
        """A whole email of about this size, exactly as Gmail stores it."""
        params = [("format", "raw")]
        found = self._call(
            "messages.get.raw", "GET", f"/messages/{message_id}", params, download=as_sent(size)
        )
        if found is None:
            return None
        info = _info(found)
        if "raw" not in found:
            raise NetworkError()
        return info, _decoded(found["raw"])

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
        refused = None
        try:
            thread = self._call("threads.get", "GET", f"/threads/{thread_id}", _WITH_MARK) or {}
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
            message = self._call("messages.get", "GET", f"/messages/{item['id']}", _WITH_MARK)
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
        download: int = 0,  # about how many bytes of contents it asks for
    ) -> dict | None:
        """One request, or None if Gmail says there is no such email."""
        if not self._checked and name != "getProfile":
            self._check_owner()
        with self._lock:
            for attempt in (1, 2):
                uploading = len(body or b"") if name == "messages.insert" else 0
                self._make_room(UNITS[name], uploading, download)
                if self._token is None:
                    self._token = self.access_token()
                response = Response(0)
                try:
                    response = self.send(
                        Request(method, base + path, self._token, params or [], content_type, body)
                    )
                    self.usage.answered(download or SMALL_ANSWER, len(response.body), self.clock())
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
            if _is_googles_404(response):
                return None
            # Taking it for Google's would end an undo for good.
            log.warning("Something other than Gmail answered %s with 404", name)
            raise NetworkError()
        if response.status == 401:
            raise SignInExpired()
        if response.status == 429 or (response.status == 403 and reason in LIMIT_REASONS):
            self._pushed_back(name, response, reason)
        log.warning("Gmail answered %s with %d %s", name, response.status, reason)
        if response.status >= 500:
            raise NetworkError()
        raise Refused(f"{name}: {response.status} {reason}")

    def _check_owner(self) -> None:
        """Requests go to whichever mailbox the sign-in is for, so make sure that it is this account's."""
        found = self._call("getProfile", "GET", "/profile")
        if not found or found.get("emailAddress", "").lower() != self.address.lower():
            log.error("The saved sign-in is for another account")
            raise SignInExpired()
        self._checked = True

    def wait_for_room(self, units: int) -> bool:
        """Wait until requests costing this much can follow each other without waiting. Returns whether it
        had to."""
        waited = False
        while wait := self.usage.wait_for_units(units, self.clock()):
            self.sleep(wait)
            waited = True
        return waited

    def check_allowance(self, download: int, upload: int) -> None:
        """Raise LimitReached unless this many bytes can go each way now, within the app's own limits."""
        if wait := self.usage.wait_for_day(download, upload, self.limits(), self.clock()):
            raise LimitReached(self._now() + timedelta(seconds=wait), "day")
        if wait := self.usage.wait_for_hour(download, self.clock()) if download else 0:
            raise LimitReached(self._now() + timedelta(seconds=wait), "hour")

    def allowance_at(self, download: int, upload: int) -> datetime:
        """When enough of the day's allowance is free for this much, or nearly all of it for more."""
        limits = self.limits()
        most_down, most_up = limits.downloads * 9 // 10, limits.uploads * 9 // 10
        wait = self.usage.wait_for_day(min(download, most_down), min(upload, most_up), limits, self.clock())
        return self._now() + timedelta(seconds=wait)

    def fits_today(self, download: int, upload: int) -> bool:
        """Whether this much can go each way without waiting for the day's allowance."""
        limits = self.limits()
        if download > limits.downloads or upload > limits.uploads:
            return False
        return not self.usage.wait_for_day(download, upload, limits, self.clock())

    def downloaded_in_last_hour(self) -> float:
        return self.usage.last_hour(self.clock())

    def _make_room(self, units: int, uploading: int, downloading: int) -> None:
        """Wait until the request fits in Google's limits, and count it."""
        if until := self.paused_until:
            raise LimitReached(until)
        if uploading or downloading:
            self.check_allowance(downloading, uploading)
        self.wait_for_room(units)
        self.usage.record(units, uploading, downloading or SMALL_ANSWER, self.clock())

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


def as_sent(size: int) -> int:
    """How many bytes the API sends for this many of contents: it encodes them, as base64 text."""
    return size * 4 // 3 + SMALL_ANSWER


def _decoded(encoded: str) -> bytes:
    """Raises ValueError for anything but base64. Python would otherwise skip it, or return wrong bytes."""
    return base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)


def _info(message: dict) -> Info:
    """Raises NetworkError if a field that every email has is missing. The email may still be there, so this
    mustn't count as an answer. (One without labels is archived.)"""
    try:
        return Info(
            id=message["id"],
            thread_id=message["threadId"],
            labels=frozenset(message.get("labelIds", [])),
            date=datetime.fromtimestamp(int(message["internalDate"]) / 1000, UTC),
        )
    except (KeyError, TypeError, ValueError) as error:
        log.warning("Gmail described an email without %r", error)
        raise NetworkError() from None


def _has_mark(message: dict, mark: str) -> bool:
    headers = message.get("payload", {}).get("headers", [])
    return any(h["name"].lower() == MARKER.lower() and h["value"].strip() == mark for h in headers)


def _is_copy(message: dict, mark: str) -> bool:
    return _has_mark(message, mark) and "TRASH" not in message.get("labelIds", [])


def _is_googles_404(response: Response) -> bool:
    """Whether Gmail itself says that there is no such email, not a page from something on the network."""
    try:
        return json.loads(response.body)["error"]["code"] == 404
    except ValueError, KeyError, TypeError:
        return False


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
