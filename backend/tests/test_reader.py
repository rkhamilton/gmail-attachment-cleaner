import imaplib
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from gmail_attachment_cleaner.imap import Throttled
from gmail_attachment_cleaner.reader import (
    GmailReader,
    Pause,
    Paused,
    PauseFile,
    Priority,
    ReaderClosed,
)

from .conftest import wait_for
from .fakes import FakeGmail, message


@pytest.fixture
def gmail():
    return FakeGmail([message(1)])


@pytest.fixture
def pause_file(tmp_path):
    return PauseFile(tmp_path / "gmail-pause.json")


def test_one_connection_serves_every_request_until_it_is_idle(gmail, pause_file):
    reader = GmailReader(gmail.open, pause_file, idle_close=0.05)
    for _ in range(3):
        reader.call(Priority.SCAN, lambda m: m.search("has:attachment"))
    assert gmail.opened == 1
    wait_for(lambda: gmail.closed == 1)
    reader.call(Priority.WINDOW, lambda m: m.search("has:attachment"))
    assert gmail.opened == 2
    reader.close()


def test_waiting_requests_go_in_order_of_priority(gmail, pause_file):
    reader = GmailReader(gmail.open, pause_file)
    order, release = [], threading.Event()
    first = threading.Thread(target=reader.call, args=(Priority.SCAN, lambda m: release.wait(5)))
    first.start()
    wait_for(lambda: reader._busy)

    threads = [
        threading.Thread(target=reader.call, args=(priority, lambda m, p=priority: order.append(p)))
        for priority in (Priority.WARM_UP, Priority.SCAN, Priority.WINDOW, Priority.ASKED)
    ]
    for thread in threads:
        thread.start()
    wait_for(lambda: len(reader._waiting) == 4)
    release.set()
    for thread in [first, *threads]:
        thread.join(5)
    assert order == [Priority.ASKED, Priority.WINDOW, Priority.SCAN, Priority.WARM_UP]
    reader.close()


def test_throttled_reply_closes_the_connection_and_pauses_everything(gmail, pause_file):
    reader = GmailReader(gmail.open, pause_file)
    reader.call(Priority.SCAN, lambda m: m.search("has:attachment"))
    gmail.failures.append(Throttled())
    with pytest.raises(Throttled):
        reader.call(Priority.WINDOW, lambda m: m.search("has:attachment"))
    assert gmail.closed == 1
    assert pause_file.load().count == 1
    requests = gmail.requests
    with pytest.raises(Paused):
        reader.call(Priority.ASKED, lambda m: m.search("has:attachment"))
    assert gmail.requests == requests  # nothing sent while paused


def test_a_pause_saved_before_restarting_still_applies(gmail, pause_file):
    pause_file.save(Pause(2, datetime.now(UTC) + timedelta(hours=2)))
    reader = GmailReader(gmail.open, pause_file)
    assert reader.paused_until is not None
    with pytest.raises(Paused):
        reader.call(Priority.WINDOW, lambda m: m.search("has:attachment"))
    assert gmail.requests == 0


def test_finishing_a_scan_clears_the_run_of_pauses(gmail, pause_file):
    pause_file.save(Pause(3, datetime.now(UTC) - timedelta(minutes=1)))  # passed, but still counting
    reader = GmailReader(gmail.open, pause_file)
    gmail.failures.append(Throttled())
    with pytest.raises(Throttled):
        reader.call(Priority.SCAN, lambda m: m.search("has:attachment"))
    assert pause_file.load().count == 4
    reader.clear_pause()
    assert pause_file.load() is None and reader.paused_until is None


@pytest.mark.parametrize("error", [OSError("reset"), imaplib.IMAP4.abort("socket error")])
def test_a_stale_connection_is_replaced_once(gmail, pause_file, error):
    reader = GmailReader(gmail.open, pause_file)
    reader.call(Priority.SCAN, lambda m: m.search("has:attachment"))
    gmail.failures.append(error)
    assert reader.call(Priority.WINDOW, lambda m: m.search("has:attachment")) == [1]
    assert gmail.opened == 2
    reader.close()


def test_a_fresh_request_reopens_all_mail_on_a_connection_already_open(gmail, pause_file):
    reader = GmailReader(gmail.open, pause_file)
    assert reader.call(Priority.SCAN, lambda m: m.highest_modseq, fresh=True) == 100
    gmail.relabel(1, ["Work"], read=True)
    assert reader.call(Priority.SCAN, lambda m: m.highest_modseq) == 100
    assert reader.call(Priority.SCAN, lambda m: m.highest_modseq, fresh=True) == 101
    reader.close()


def test_closing_makes_waiting_requests_give_up(gmail, pause_file):
    reader = GmailReader(gmail.open, pause_file)
    release, outcome = threading.Event(), []
    busy = threading.Thread(target=reader.call, args=(Priority.SCAN, lambda m: release.wait(5)))
    busy.start()
    wait_for(lambda: reader._busy)

    def waiting():
        try:
            reader.call(Priority.WINDOW, lambda m: None)
        except ReaderClosed:
            outcome.append("gave up")

    waiter = threading.Thread(target=waiting)
    waiter.start()
    wait_for(lambda: reader._waiting)
    reader.close()
    waiter.join(5)
    release.set()
    busy.join(5)
    assert outcome == ["gave up"]
    time.sleep(0.01)
    assert gmail.closed == 1
