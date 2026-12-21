"""Scans of the real test account, compared with what the test mailbox tool added.

    uv run pytest -m live

Needs the app signed in to the test account, and `python -m tests.live.mailbox fill` run once.
The last test changes the test account (adds, deletes and relabels some of the tool's messages).
"""

import time

import pytest

from gmail_attachment_cleaner import scan
from gmail_attachment_cleaner.database import open_database
from gmail_attachment_cleaner.reader import GmailReader, PauseFile
from gmail_attachment_cleaner.scan import Scanner

from . import mailbox

pytestmark = [pytest.mark.live, pytest.mark.timeout(180)]

LONGEST = 60  # seconds for one scan of the small test mailbox


@pytest.fixture(scope="module")
def gmail():
    if not mailbox.load_manifest():
        pytest.skip("the test account has no test messages yet: run `python -m tests.live.mailbox fill`")
    return mailbox.Gmail()


def pause_file(gmail) -> PauseFile:
    """The app's own pause file, so throttling during a test pauses the app too, and the reverse."""
    return PauseFile(gmail.storage.account_dir(gmail.address) / "gmail-pause.json")


def run_scan(database, gmail, on_change=lambda scanner: None):
    reader = GmailReader(gmail.open_imap, pause_file(gmail))
    if until := reader.paused_until:
        pytest.fail(f"Gmail throttled the test account; the app is paused until {until}")
    engine = open_database(database)
    scanner = Scanner(engine, reader, lambda: on_change(scanner), lambda: pytest.fail("sign-in expired"))
    scanner.start()
    # After a problem the scan waits, for hours or for the person: stop at once instead and report it.
    problem, give_up = None, time.monotonic() + LONGEST
    while scanner.running and not problem:
        scanner._thread.join(timeout=0.2)
        if scanner.progress and scanner.progress.phase not in ("counting", "checking"):
            problem = scanner.progress.phase
        elif time.monotonic() > give_up:
            problem = f"still going after {LONGEST} s"
    scanner.stop()
    reader.close()
    engine.dispose()
    if reader.paused_until:
        pytest.fail("Gmail throttled the test account: stop, and raise it with the owner")
    if problem:
        pytest.fail(f"The scan stopped: {problem}. The log below says why.")
    return scanner


def assert_matches(database):
    problems = mailbox.differences(mailbox.read_index(database), mailbox.load_manifest())
    assert problems == []


def test_scan_finds_every_message_with_its_details(gmail, tmp_path):
    run_scan(tmp_path / "index.sqlite3", gmail)
    assert_matches(tmp_path / "index.sqlite3")


def test_interrupted_scan_carries_on_where_it_stopped(gmail, tmp_path, monkeypatch):
    monkeypatch.setattr(scan, "BATCH", 20)
    database = tmp_path / "index.sqlite3"

    def stop_after_two_batches(scanner):
        if scanner.progress and scanner.progress.checked >= 40:
            scanner._cancel.set()

    run_scan(database, gmail, stop_after_two_batches)
    assert 40 <= len(mailbox.read_index(database)) < len(mailbox.load_manifest())
    run_scan(database, gmail)
    assert_matches(database)


def test_rescan_picks_up_changes(gmail, tmp_path):
    database = tmp_path / "index.sqlite3"
    run_scan(database, gmail)
    mailbox.change()
    run_scan(database, gmail)
    assert_matches(database)
