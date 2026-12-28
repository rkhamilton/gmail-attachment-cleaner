import base64
import json
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer
from urllib.parse import parse_qs, urlparse

import pytest

from gmail_attachment_cleaner import gmail as module
from gmail_attachment_cleaner import google as sign_in
from gmail_attachment_cleaner.gmail import Gmail, LimitReached, Refused, Response
from gmail_attachment_cleaner.google import NetworkError, SignInExpired
from gmail_attachment_cleaner.options import Transfers

from .conftest import limit_a_day

START = datetime(2026, 12, 21, 12, tzinfo=UTC)
FOUND = {"id": "a", "threadId": "t", "internalDate": "0", "labelIds": ["INBOX"]}


def ok(data=FOUND) -> Response:
    return Response(200, json.dumps(data).encode())


def error(status: int, reason: str = "", message: str = "", headers=None) -> Response:
    body = {"error": {"code": status, "message": message, "errors": [{"reason": reason}]}}
    return Response(status, json.dumps(body).encode(), headers or {})


class Google:
    """Answers with what it's given, then with an email. Time passes only when the app sleeps."""

    def __init__(self, folder):
        self.folder = folder
        self.now = START.timestamp()
        self.answers: list[Response | Exception] = []
        self.sent: list[tuple[float, module.Request]] = []
        self.tokens = 0

    def open(self) -> Gmail:
        return Gmail(self.send, self.token, self.folder, clock=lambda: self.now, sleep=self.sleep)

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def token(self) -> str:
        self.tokens += 1
        return f"token-{self.tokens}"

    def send(self, request: module.Request) -> Response:
        self.sent.append((self.now, request))
        self.now += 0.1
        answer = self.answers.pop(0) if self.answers else ok()
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def google(tmp_path):
    return Google(tmp_path)


def busiest_minute(google: Google, units: int) -> int:
    times = [when for when, _ in google.sent]
    return max(sum(units for t in times if start <= t < start + 60) for start in times)


def test_nothing_is_changed_with_a_sign_in_for_another_account(google):
    gmail = Gmail(google.send, google.token, google.folder, address="pat@example.com")
    google.answers = [ok({"emailAddress": "other@example.com"})] * 2
    for _ in range(2):
        with pytest.raises(SignInExpired):
            gmail.trash("a")
    assert all(request.url.endswith("/profile") for _, request in google.sent)

    google.answers = [ok({"emailAddress": "Pat@example.com"})]
    assert gmail.trash("a") and gmail.trash("b")
    assert len(google.sent) == 5  # whose it is, asked only once more


def test_no_sixty_seconds_go_over_the_limit(google):
    gmail = google.open()
    for _ in range(300):
        gmail.info("a")
    assert busiest_minute(google, 20) <= 5000
    assert google.now - START.timestamp() < 90  # and it isn't much slower than allowed
    assert gmail.usage.total == 6000


def test_a_restart_does_not_reset_the_count(google):
    for _ in range(3):
        gmail = google.open()
        for _ in range(100):
            gmail.info("a")
    assert busiest_minute(google, 20) <= 5000


def test_failed_requests_count_too(google):
    gmail = google.open()
    google.answers = [error(500)]
    with pytest.raises(NetworkError):
        gmail.info("a")
    assert gmail.usage.total == 20


def test_uploads_stop_at_the_days_limit(google, monkeypatch):
    limit_a_day(monkeypatch, uploads=3000)
    gmail = google.open()
    gmail.insert(b"x" * 1500, [], "t")
    with pytest.raises(LimitReached) as limit:
        google.open().insert(b"x" * 1500, [], "t")
    assert len(google.sent) == 1
    assert limit.value.until == pytest.approx(START + timedelta(days=1), abs=timedelta(minutes=1))
    google.now = limit.value.until.timestamp() + 1
    google.open().insert(b"x" * 1500, [], "t")


def raw_email(size: int) -> Response:
    """An email as the API sends it, in an answer of exactly this many bytes."""
    around = len(ok({**FOUND, "raw": "", "pad": ""}).body)
    data = (size - around) // 4 * 4
    return ok({**FOUND, "raw": "A" * data, "pad": "x" * (size - around - data)})


# Each of these emails is 3 million bytes, which the API sends as 4 million and a little.
EMAIL, TRAVELS = 3_000_000, 4_002_000


def test_downloads_stop_at_the_days_limit(google, monkeypatch):
    limit_a_day(monkeypatch, downloads=10_000_000)
    for _ in range(2):
        google.answers = [raw_email(TRAVELS)]
        google.open().raw("a", EMAIL)  # started again each time
    with pytest.raises(LimitReached) as limit:
        google.open().raw("a", EMAIL)
    assert (len(google.sent), limit.value.limit) == (2, "day")
    a_day_later = START + timedelta(days=1)
    assert a_day_later <= limit.value.until <= a_day_later + timedelta(minutes=2)
    google.open().info("a")  # small requests go on
    google.now = limit.value.until.timestamp() + 1
    google.answers = [raw_email(TRAVELS)]
    google.open().raw("a", EMAIL)


def test_downloads_wait_at_the_hours_limit(google, monkeypatch):
    monkeypatch.setattr(module, "DOWNLOADS_PER_HOUR", 5_000_000)
    google.answers = [raw_email(TRAVELS)]
    google.open().raw("a", EMAIL)
    with pytest.raises(LimitReached) as limit:
        google.open().raw("a", EMAIL)
    assert limit.value.limit == "hour"
    assert START + timedelta(hours=1) <= limit.value.until <= START + timedelta(hours=1, minutes=2)


def downloaded(gmail: Gmail) -> float:
    return sum(size for _, size in gmail.usage.downloads)


def test_what_came_is_counted_and_a_download_with_no_answer_in_full(google):
    gmail = google.open()
    google.answers = [raw_email(5_000_000), NetworkError()]
    gmail.raw("a", EMAIL)
    assert downloaded(gmail) == 5_000_000
    with pytest.raises(NetworkError):
        gmail.raw("a", EMAIL)
    assert downloaded(google.open()) == 5_000_000 + TRAVELS


def test_when_there_is_room_for_the_rest(google, monkeypatch):
    limit_a_day(monkeypatch, downloads=10_000_000)
    gmail = google.open()
    for hours in (0, 5):
        google.now = START.timestamp() + hours * 3600
        google.answers = [raw_email(TRAVELS)]
        gmail.raw("a", EMAIL)
    assert gmail.allowance_at(1_000_000, 0) == datetime.fromtimestamp(google.now, UTC)
    # For four million, the first must be a day old. For more than fits in a day, so must the second.
    minute = timedelta(minutes=2)
    assert START + timedelta(days=1) <= gmail.allowance_at(4_000_000, 0) <= START + timedelta(days=1) + minute
    late = START + timedelta(days=1, hours=5)
    assert late <= gmail.allowance_at(90_000_000, 0) <= late + minute


def test_limits_chosen_later_apply_to_what_was_used_before(google):
    chosen = [95]
    gmail = Gmail(
        google.send,
        google.token,
        google.folder,
        clock=lambda: google.now,
        limits=lambda: Transfers(percent=chosen[0]).limits(),
    )
    gmail.usage.record(0, 0, 1_600_000_000, google.now)
    google.now += 2 * 3600  # so that only the day's limit counts
    gmail.check_allowance(300_000_000, 0)
    chosen[0] = 60
    with pytest.raises(LimitReached) as limit:
        gmail.check_allowance(1_000_000, 0)
    assert limit.value.limit == "day"


def test_the_highest_choice_stays_under_what_google_publishes():
    limits = Transfers(percent=100).limits()
    assert (limits.downloads, limits.uploads) == (2_475_000_000, 495_000_000)


def test_an_email_larger_than_a_low_limit_goes_only_once_nothing_else_counts(google, monkeypatch):
    limit_a_day(monkeypatch, uploads=3000)
    google.open().insert(b"x" * 5000, [], "t")
    with pytest.raises(LimitReached) as limit:
        google.open().insert(b"x" * 5000, [], "t")
    google.now = limit.value.until.timestamp() + 1
    google.open().insert(b"x" * 5000, [], "t")


@pytest.mark.parametrize(
    "answer",
    [error(429), *(error(403, reason) for reason in module.LIMIT_REASONS)],
)
def test_nothing_is_sent_after_google_pushes_back(google, answer):
    gmail = google.open()
    google.answers = [answer]
    with pytest.raises(LimitReached) as limit:
        gmail.info("a")
    assert limit.value.until >= START + timedelta(hours=1)
    for again in (gmail, google.open()):  # after a restart too
        with pytest.raises(LimitReached):
            again.trash("a")
    assert len(google.sent) == 1
    google.now = limit.value.until.timestamp() + 1
    assert gmail.info("a")


def test_pauses_grow_until_a_day_goes_by_without_trouble(google):
    gmail = google.open()
    hours = []
    for _ in range(3):
        google.answers = [error(429)]
        with pytest.raises(LimitReached) as limit:
            gmail.info("a")
        hours.append(round((limit.value.until.timestamp() - google.now) / 3600))
        google.now = limit.value.until.timestamp() + 1
    google.now += 25 * 3600
    google.answers = [error(429)]
    with pytest.raises(LimitReached) as limit:
        gmail.info("a")
    hours.append(round((limit.value.until.timestamp() - google.now) / 3600))
    assert hours == [1, 2, 4, 1]


@pytest.mark.parametrize(
    "answer",
    [
        error(429, message="User-rate limit exceeded.  Retry after 2026-12-21T18:00:00.000Z"),
        error(429, headers={"retry-after": str(6 * 3600)}),
        error(429, headers={"retry-after": "Mon, 21 Dec 2026 18:00:00 GMT"}),
    ],
)
def test_the_time_google_gives_is_kept(google, answer):
    google.answers = [answer]
    with pytest.raises(LimitReached) as limit:
        google.open().info("a")
    assert limit.value.until == pytest.approx(START + timedelta(hours=6), abs=timedelta(seconds=2))


def test_an_hourly_token_is_renewed_once(google):
    gmail = google.open()
    google.answers = [error(401)]
    assert gmail.info("a")
    assert [r.token for _, r in google.sent] == ["token-1", "token-2"]
    google.answers = [error(401), error(401)]
    with pytest.raises(SignInExpired):
        gmail.info("a")


def test_a_missing_email_is_none_and_other_refusals_say_so(google):
    gmail = google.open()
    google.answers = [error(404), error(404), error(400, "invalidArgument"), error(403, "forbidden")]
    assert gmail.info("a") is None
    assert gmail.trash("a") is False
    for _ in range(2):
        with pytest.raises(Refused):
            gmail.modify("a", {"X"}, set())
    assert gmail.paused_until is None


@pytest.mark.parametrize("page", [b"", b"<html>Not found</html>", b'"Not found"', b'{"error": "not found"}'])
def test_a_404_that_is_not_gmails_never_makes_an_email_seem_gone(google, page):
    """Such as from an office network that looks into the connection."""
    google.answers = [Response(404, page)]
    with pytest.raises(NetworkError):
        google.open().info("a")


@pytest.mark.parametrize(
    "look",
    [lambda g: g.info("a"), lambda g: g.copy("a", "mark"), lambda g: g.raw("a", 10)],
    ids=["info", "copy", "raw"],
)
@pytest.mark.parametrize("missing", [["id"], ["threadId"], ["internalDate"], [*FOUND, "raw"]], ids=str)
def test_an_answer_that_leaves_something_out_never_makes_an_email_seem_gone(google, look, missing):
    google.answers = [ok({k: v for k, v in {**FOUND, "raw": "YQ"}.items() if k not in missing})]
    with pytest.raises(NetworkError):
        look(google.open())


def test_a_whole_email_is_read_exactly_or_not_at_all(google):
    google.answers = [ok({**FOUND, "raw": raw}) for raw in ("_-8", "_-8=", "YQ==Yg==", "YWJj!!!!")]
    gmail = google.open()
    assert [gmail.raw("a", 10)[1] for _ in range(2)] == [b"\xff\xef"] * 2
    for _ in range(2):  # Python would return other bytes for these, and no error
        with pytest.raises(ValueError):
            gmail.raw("a", 10)


def test_trash_is_listed_page_by_page(google):
    google.answers = [
        ok({"messages": [{"id": "a"}, {"id": "b"}], "nextPageToken": "2"}),
        ok({"messages": [{"id": "c"}]}),
    ]
    assert google.open().trashed() == {"a", "b", "c"}
    assert ("pageToken", "2") in google.sent[1][1].params


@pytest.mark.parametrize("damage", ["", "{", "null-ish"])
def test_a_damaged_record_of_use_is_taken_as_a_busy_minute(google, damage):
    (google.folder / "gmail-api-usage.json").write_text(damage)
    gmail = google.open()
    for download, upload in ((1000, 0), (0, 1000)):  # and as a whole day's use
        with pytest.raises(LimitReached) as limit:
            gmail.check_allowance(download, upload)
        assert limit.value.limit == "day"
        assert limit.value.until >= START + timedelta(days=1)
    gmail.info("a")
    assert google.now - START.timestamp() >= 60


def test_a_damaged_pause_is_still_a_pause(google):
    (google.folder / "gmail-api-pause.json").write_text("")
    with pytest.raises(LimitReached):
        google.open().info("a")
    assert google.sent == []
    # Once it has passed, it's over, however often the app is started.
    saved = datetime.fromisoformat(json.loads((google.folder / "gmail-api-pause.json").read_text())["until"])
    google.now = saved.timestamp() + 1
    google.open().info("a")
    assert len(google.sent) == 1


def test_an_answer_cut_short_may_have_been_done(google):
    google.answers = [Response(200, b'{"id": "a', {})]
    with pytest.raises(NetworkError):
        google.open().trash("a")


@pytest.fixture
def web():
    """A real web server on this computer. It keeps each request and answers with what it's given."""
    asked, answers = [], []

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            url = urlparse(self.path)
            asked.append((self.command, url.path, parse_qs(url.query), dict(self.headers), body))
            status, headers, reply = answers.pop(0)
            self.send_response(status)
            for name, value in {**headers, "Content-Length": str(len(reply))}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(reply)

        do_GET = do_POST = answer

        def log_message(self, *args):
            pass

    server = TCPServer(("127.0.0.1", 0), Handler)  # HTTPServer looks up names on the local network
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    server.asked, server.answers = asked, answers
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def over_the_web(web, tmp_path):
    """The API client, sending through the real web library, but to the server above instead of Google."""

    def send(request):
        address = f"http://127.0.0.1:{web.server_address[1]}"
        return module.send_to_google(replace(request, url=address + urlparse(request.url).path))

    return Gmail(send, lambda: "the-token", tmp_path)


def test_requests_go_through_the_web_library_as_written(web, over_the_web):
    email = {"id": "a", "threadId": "t", "labelIds": ["INBOX"], "internalDate": "0"}
    raw = b"Subject: Caf\xe9\r\n\r\nHello\r\n"
    encoded = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    web.answers += [
        (200, {}, json.dumps({"id": "new"}).encode()),
        (200, {}, json.dumps({**email, "raw": encoded}).encode()),
        (200, {}, b"{}"),
        (200, {}, b""),
    ]
    assert over_the_web.insert(raw, ["INBOX"], "t") == "new"
    assert over_the_web.raw("a", len(raw))[1] == raw
    over_the_web.modify("a", {"X"}, set())
    assert over_the_web.trash("a")

    insert, get, modify, trash = web.asked
    assert insert[:3] == (
        "POST",
        "/upload/gmail/v1/users/me/messages",
        {"uploadType": ["multipart"], "internalDateSource": ["dateHeader"]},
    )
    assert insert[3]["Content-Type"].startswith("multipart/related; boundary=")
    assert raw in insert[4]  # byte for byte
    assert get[:3] == ("GET", "/gmail/v1/users/me/messages/a", {"format": ["raw"]})
    assert modify[3]["Content-Type"] == "application/json"
    assert json.loads(modify[4]) == {"addLabelIds": ["X"], "removeLabelIds": []}
    assert trash[:2] == ("POST", "/gmail/v1/users/me/messages/a/trash")
    assert {request[3]["Authorization"] for request in web.asked} == {"Bearer the-token"}


def test_another_sites_password_on_the_computer_is_never_sent(web, over_the_web, tmp_path, monkeypatch):
    netrc = tmp_path / "netrc"
    netrc.write_text("default login pat password secret-of-another-site\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    address = f"http://127.0.0.1:{web.server_address[1]}/"
    monkeypatch.setattr(sign_in, "PROFILE_URL", address)
    web.answers += [
        (200, {}, b"{}"),
        (200, {}, json.dumps({"emailAddress": "pat@example.com"}).encode()),
        (200, {}, json.dumps({"access_token": "a"}).encode()),
    ]
    over_the_web.trash("a")
    sign_in.RealGoogle().address("the-token")
    sign_in.RealGoogle().access_token(sign_in.Key("id", "secret", address, address), "refresh")
    sent = [request[3].get("Authorization") for request in web.asked]
    assert sent == ["Bearer the-token", "Bearer the-token", None]


def test_a_limit_is_recognised_over_the_web(web, over_the_web):
    web.answers.append((429, {"Retry-After": "7200"}, b"{}"))
    with pytest.raises(LimitReached) as limit:
        over_the_web.info("a")
    assert limit.value.until > datetime.now(UTC) + timedelta(minutes=119)
    assert len(web.asked) == 1  # the library doesn't try again by itself


def test_no_answer_is_a_network_problem(web, over_the_web):
    web.server_close()
    with pytest.raises(NetworkError):
        over_the_web.info("a")
