import json
from datetime import UTC, datetime, timedelta

import pytest

from gmail_attachment_cleaner import gmail as module
from gmail_attachment_cleaner.gmail import Gmail, LimitReached, Refused, Response
from gmail_attachment_cleaner.google import NetworkError, SignInExpired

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
    monkeypatch.setattr(module, "UPLOADS_PER_DAY", 3000)
    gmail = google.open()
    gmail.insert(b"x" * 1500, [], "t")
    with pytest.raises(LimitReached) as limit:
        google.open().insert(b"x" * 1500, [], "t")
    assert len(google.sent) == 1
    assert limit.value.until == pytest.approx(START + timedelta(days=1), abs=timedelta(minutes=1))
    google.now = limit.value.until.timestamp() + 1
    google.open().insert(b"x" * 1500, [], "t")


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
    google.open().info("a")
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
