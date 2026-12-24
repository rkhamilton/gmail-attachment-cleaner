import imaplib
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from gmail_attachment_cleaner import reader, scan
from gmail_attachment_cleaner.database import Decision, Message
from gmail_attachment_cleaner.google import Intercepted, SignInExpired
from gmail_attachment_cleaner.imap import AllMailHidden, Throttled
from gmail_attachment_cleaner.marks import Marks
from gmail_attachment_cleaner.reader import GmailReader, PauseFile
from gmail_attachment_cleaner.scan import Scanner, totals

from .conftest import wait_for
from .fakes import FakeGmail, message


class Run:
    """A scanner wired to a fake Gmail, recording what the interface would see."""

    def __init__(self, engine, gmail: FakeGmail):
        self.gmail = gmail
        self.phases: list[str] = []
        self.expired = False
        self.pause_file = PauseFile(Path(engine.url.database).parent / "gmail-pause.json")
        self.reader = GmailReader(gmail.open, self.pause_file)
        self.scanner = Scanner(engine, self.reader, self._changed, self._expired)

    def _changed(self):
        if self.scanner.progress:
            self.phases.append(self.scanner.progress.phase)

    def _expired(self):
        self.expired = True

    def scan(self):
        """Run a scan to the end."""
        self.scanner.start()
        self.scanner._thread.join(timeout=5)
        assert not self.scanner.running


def index(engine) -> dict[int, Message]:
    with Session(engine) as session:
        messages = session.scalars(
            select(Message).options(
                selectinload(Message.labels),
                selectinload(Message.attachments),
                selectinload(Message.text_parts),
                selectinload(Message.recipients),
            )
        )
        return {m.uid: m for m in messages}


def test_first_scan_indexes_every_message_with_its_details(engine):
    gmail = FakeGmail(
        [message(1, labels=["\\Inbox", "Family"], read=True), message(2, attachments=2, size=4000)]
    )
    Run(engine, gmail).scan()

    saved = index(engine)
    assert set(saved) == {1, 2}
    assert sorted(label.label for label in saved[1].labels) == ["Family", "\\Inbox"]
    assert saved[1].read and not saved[2].read
    assert [(a.name, a.size, a.encoding, a.kind) for a in saved[2].attachments] == [
        ("file0.jpg", 2000, "base64", "picture"),
        ("file1.jpg", 2000, "base64", "picture"),
    ]
    assert [(t.part, t.subtype, t.charset) for t in saved[1].text_parts] == [("1", "plain", "utf-8")]
    assert [(r.field, r.address) for r in saved[1].recipients] == [("to", "person@example.com")]
    result = totals(engine)
    assert (result.messages, result.attachment_bytes) == (2, 684 + 2 * 2736)  # as Gmail stores them
    assert result.last_checked is not None


@pytest.fixture
def batch_of_500(monkeypatch):
    monkeypatch.setattr(scan, "BATCH", 500)


def test_progress_counts_up_to_the_total_newest_first(engine, batch_of_500):
    gmail = FakeGmail([message(uid) for uid in range(1, 1201)])
    run = Run(engine, gmail)
    progress = []
    run.scanner.on_change = lambda: progress.append(run.scanner.progress)
    run.scan()
    checking = [(p.checked, p.total) for p in progress if p and p.phase == "checking"]
    assert checking == [(0, 1200), (200, 1200), (700, 1200), (1200, 1200)]
    assert gmail.fetched[:200] == list(range(1001, 1201))
    assert progress[-1] is None  # finished


def test_rescan_fetches_only_new_messages_and_asks_only_for_changed_labels(engine):
    gmail = FakeGmail([message(1), message(2), message(3)])
    run = Run(engine, gmail)
    run.scan()

    gmail.fetched.clear()
    gmail.messages[4] = message(4)
    del gmail.messages[2]
    gmail.relabel(3, ["Work"], read=True)
    run.scan()

    saved = index(engine)
    assert gmail.fetched == [4]
    assert gmail.label_requests == 0
    assert set(saved) == {1, 3, 4}
    assert [label.label for label in saved[3].labels] == ["Work"]
    assert saved[3].read


def test_without_modification_sequences_rescan_refreshes_every_known_message(engine):
    gmail = FakeGmail([message(1), message(2)])
    gmail.condstore = False
    run = Run(engine, gmail)
    run.scan()
    gmail.relabel(2, ["Work"], read=True)
    run.scan()

    assert gmail.label_requests == 1
    assert [label.label for label in index(engine)[2].labels] == ["Work"]


def test_interrupted_scan_carries_on_where_it_stopped(engine, batch_of_500):
    gmail = FakeGmail([message(uid) for uid in range(1, 1201)])
    first = Run(engine, gmail)
    gmail.on_fetch = first.scanner._cancel.set  # the app stops after the first batch arrives
    first.scan()
    assert len(index(engine)) == 200
    assert totals(engine).last_checked is None

    gmail.relabel(1100, ["Work"], read=True)  # changed after it was indexed
    gmail.on_fetch, fetched_before = (lambda: None), len(gmail.fetched)
    Run(engine, gmail).scan()
    assert len(gmail.fetched) - fetched_before == 1000
    assert len(index(engine)) == 1200
    assert [label.label for label in index(engine)[1100].labels] == ["Work"]
    assert totals(engine).last_checked is not None


@pytest.fixture
def short_pauses(monkeypatch):
    """Pauses of a fraction of a second instead of hours."""
    monkeypatch.setattr(reader, "PAUSE_HOURS", [0.3 / 3600] * 5)
    monkeypatch.setattr(scan, "CLOCK_CHECK", 0.01)


def test_throttling_stops_the_scan_at_once_and_pauses_before_trying_again(engine, short_pauses, batch_of_500):
    gmail = FakeGmail([message(uid) for uid in range(1, 1201)])
    run = Run(engine, gmail)
    pauses = []
    run.scanner.on_change = lambda: pauses.append(run.scanner.progress)

    def throttle_once():
        gmail.on_fetch = lambda: None
        gmail.failures.append(Throttled())  # the next request is marked [THROTTLED]

    gmail.on_fetch = throttle_once
    run.scanner.start()
    wait_for(lambda: run.scanner.progress and run.scanner.progress.phase == "paused")
    requests_when_paused = gmail.requests
    assert len(index(engine)) == 200  # the batch before the throttled reply is kept
    assert run.pause_file.load().count == 1
    assert gmail.requests == requests_when_paused  # nothing sent while paused

    run.scanner._thread.join(timeout=5)
    assert len(index(engine)) == 1200
    assert run.pause_file.load() is None  # cleared once a scan finishes
    paused = [p for p in pauses if p and p.phase == "paused"]
    assert paused and paused[0].retry_at is not None


def test_a_problem_tidying_after_a_scan_does_not_scan_again(engine):
    gmail = FakeGmail([message(1)])
    run = Run(engine, gmail)

    def tidy():
        raise FileNotFoundError("a file went away")

    run.scanner.on_finished = tidy
    run.scan()
    searches = gmail.requests
    time.sleep(0.1)
    assert gmail.requests == searches
    assert run.scanner.progress is None


def test_pauses_grow_to_every_12_hours():
    start, pause = datetime(2026, 1, 1, tzinfo=UTC), None
    hours = []
    for _ in range(7):
        pause = reader.next_pause(pause, start)
        hours.append((pause.until - start) / timedelta(hours=1))
    assert hours == [1, 2, 4, 8, 12, 12, 12]


def test_a_saved_pause_is_kept_after_restarting_and_try_now_does_not_cut_it_short(engine, tmp_path):
    pause_file = PauseFile(Path(engine.url.database).parent / "gmail-pause.json")
    pause_file.save(reader.Pause(1, datetime.now(UTC) + timedelta(hours=1)))
    gmail = FakeGmail([message(1)])
    run = Run(engine, gmail)
    run.scanner.start()  # as at app start
    wait_for(lambda: run.scanner.progress and run.scanner.progress.phase == "paused")
    run.scanner.start()  # "Check for new emails" or "Try now"
    time.sleep(0.1)
    assert run.scanner.progress.phase == "paused"
    assert gmail.requests == 0
    run.scanner.stop()
    assert not run.scanner.running


def test_renumbered_folder_starts_the_index_again(engine):
    gmail = FakeGmail([message(1), message(2)], uidvalidity=1)
    run = Run(engine, gmail)
    run.scan()

    gmail.uidvalidity = 2
    gmail.messages = {uid + 10: m for uid, m in ((uid, message(uid + 10)) for uid in (1, 2))}
    gmail.fetched.clear()
    run.scan()
    assert set(index(engine)) == {11, 12}
    assert sorted(gmail.fetched) == [11, 12]


def test_a_scan_never_touches_what_the_person_decided(engine):
    gmail = FakeGmail([message(1), message(2)], uidvalidity=1)
    run = Run(engine, gmail)
    run.scan()
    marks = Marks(engine)
    marks.mark(["10"], "keep")
    marks.mark(["20"], "remove")

    def decided():
        with Session(engine) as session:
            return dict(session.execute(select(Decision.message_id, Decision.status)).all())

    both = decided()
    assert both == {"10": "keep", "20": "remove"}
    gone = gmail.messages.pop(2)  # moved to Trash, for example, from which the person may take it back
    run.scan()
    assert (set(index(engine)), decided()) == ({1}, both)

    gmail.uidvalidity = 2  # Gmail renumbered the folder
    gmail.messages = {11: replace(gmail.messages[1], uid=11), 12: replace(gone, uid=12)}
    run.scan()
    assert (set(index(engine)), decided()) == ({11, 12}, both)


def test_message_without_attachment_parts_is_kept_but_not_counted(engine):
    gmail = FakeGmail([message(1), message(2, attachments=0)])
    run = Run(engine, gmail)
    run.scan()
    assert set(index(engine)) == {1, 2}
    assert totals(engine).messages == 1

    gmail.fetched.clear()
    run.scan()
    assert gmail.fetched == []


@pytest.mark.parametrize("error", [OSError("connection reset"), imaplib.IMAP4.abort("socket error")])
def test_brief_network_failure_is_retried_quietly(engine, error):
    gmail = FakeGmail([message(1)])
    gmail.failures = [error, error]
    run = Run(engine, gmail)
    run.scan()
    assert set(index(engine)) == {1}
    assert "offline" not in run.phases


@pytest.mark.parametrize(
    ("error", "phase"), [(OSError("no network"), "offline"), (Intercepted(), "intercepted")]
)
def test_long_network_failure_says_so_and_tries_again_on_request(engine, error, phase):
    gmail = FakeGmail([message(1)])
    gmail.failures = [error] * 4
    run = Run(engine, gmail)
    run.scanner.start()
    wait_for(lambda: run.scanner.progress and run.scanner.progress.phase == phase)
    assert run.scanner.progress.retry_at is not None

    run.scanner.start()  # "Try now"
    run.scanner._thread.join(timeout=5)
    assert set(index(engine)) == {1}


def test_hidden_all_mail_folder_waits_for_the_person_to_fix_it(engine):
    gmail = FakeGmail([message(1)])
    gmail.failures = [AllMailHidden()]
    run = Run(engine, gmail)
    run.scanner.start()
    wait_for(lambda: run.scanner.progress and run.scanner.progress.phase == "all_mail_hidden")

    run.scanner.start()  # "Try again"
    run.scanner._thread.join(timeout=5)
    assert set(index(engine)) == {1}


def test_unexpected_error_shows_failed_and_can_be_tried_again(engine):
    gmail = FakeGmail([message(1)])
    gmail.failures = [ValueError("could not parse")]
    run = Run(engine, gmail)
    run.scanner.start()
    wait_for(lambda: run.scanner.progress and run.scanner.progress.phase == "failed")

    run.scanner.start()
    run.scanner._thread.join(timeout=5)
    assert set(index(engine)) == {1}


def test_withdrawn_sign_in_ends_the_scan_and_reports_it(engine):
    gmail = FakeGmail([message(1)])
    gmail.failures = [SignInExpired()]
    run = Run(engine, gmail)
    run.scan()
    assert run.expired
    assert run.scanner.progress is None


def test_stopping_ends_a_scan_that_is_waiting(engine):
    gmail = FakeGmail([message(1)])
    gmail.failures = [AllMailHidden()]
    run = Run(engine, gmail)
    run.scanner.start()
    wait_for(lambda: run.scanner.progress and run.scanner.progress.phase == "all_mail_hidden")
    run.scanner.stop()
    assert not run.scanner.running
