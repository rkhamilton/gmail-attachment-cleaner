import contextlib
import imaplib
import socket
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from gmail_attachment_cleaner.imap import ImapMailbox, Section, Throttled, _Imap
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


class Server:
    """A small IMAP server on this computer. `answer` can take the place of the answer to one command."""

    def __init__(self, monkeypatch, command: str, answer: str):
        self.at, self.answer = command, answer
        self.commands: list[str] = []
        self.connections = 0
        self.socket = socket.create_server(("127.0.0.1", 0))
        address = self.socket.getsockname()
        monkeypatch.setattr(_Imap, "_create_socket", lambda _, timeout: socket.create_connection(address, 5))
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        with contextlib.suppress(OSError):
            while True:
                client, _ = self.socket.accept()
                self.connections += 1
                with client, client.makefile("rwb", buffering=0) as lines:
                    self._serve(lines)

    def _serve(self, lines):
        def say(name, tag, *answer):
            text = [self.answer.format(tag=tag)] if name == self.at else answer
            lines.write("".join(f"{line}\r\n" for line in text).encode())
            return not text[0].startswith("* BYE")

        open_ = say("greeting", "*", "* OK [CAPABILITY IMAP4rev1 AUTH=XOAUTH2] ready")
        while open_ and (line := lines.readline().decode().strip()):
            tag, name, *_ = line.split(" ")
            self.commands.append(name)
            untagged = {
                "CAPABILITY": ["* CAPABILITY IMAP4rev1 AUTH=XOAUTH2"],
                "LIST": ['* LIST (\\All) "/" "All"'],
                "EXAMINE": ["* OK [UIDVALIDITY 1] ."],
                "UID": ["* SEARCH 1"],
            }.get(name, [])
            if name == "AUTHENTICATE":
                lines.write(b"+ \r\n")
                lines.readline()
            open_ = say(name, tag, *untagged, f"{tag} OK done")


@pytest.mark.parametrize("words", ["[THROTTLED]", "[OVERQUOTA] Account", "it exceeded Bandwidth Limits"])
@pytest.mark.parametrize(
    ("command", "form"),
    [
        ("greeting", "* BYE {}"),
        ("AUTHENTICATE", "{{tag}} NO {}"),
        ("AUTHENTICATE", "* BYE {}"),
        ("ENABLE", "{{tag}} NO {}"),
        ("ENABLE", "* BYE {}"),
        ("LIST", "{{tag}} NO {}"),
        ("UID", "{{tag}} NO {}"),
        ("UID", "* BYE {}"),
        ("UID", "* OK {}"),
    ],
)
def test_the_app_goes_quiet_however_gmail_says_the_account_is_over_its_limit(
    pause_file, monkeypatch, command, form, words
):
    """Through Python's real library, which hides some of these."""
    server = Server(monkeypatch, command, form.format(words))
    reader = GmailReader(lambda: ImapMailbox("a@b.c", "token"), pause_file)
    with pytest.raises(Throttled):
        reader.call(Priority.RUN, lambda m: m.search("has:attachment"))
    assert pause_file.load().count == 1
    with pytest.raises(Paused):
        reader.call(Priority.ASKED, lambda m: m.search("has:attachment"))
    assert server.connections == 1
    assert server.commands[-1:] == ([] if command == "greeting" else [command])  # it doesn't even sign out
    server.socket.close()


def test_the_app_goes_quiet_if_gmail_says_so_as_it_signs_out(pause_file, monkeypatch):
    server = Server(monkeypatch, "LOGOUT", "* BYE [OVERQUOTA] Account")
    reader = GmailReader(lambda: ImapMailbox("a@b.c", "token"), pause_file, idle_close=0.05)
    reader.call(Priority.RUN, lambda m: m.search("has:attachment"))
    wait_for(lambda: reader.paused_until)
    with pytest.raises(Paused):
        reader.call(Priority.ASKED, lambda m: m.search("has:attachment"))
    assert pause_file.load().count == 1 and server.connections == 1
    server.socket.close()


def test_those_words_in_an_email_start_no_pause(pause_file, monkeypatch):
    text = "[THROTTLED]\r\n* BYE [OVERQUOTA]\r\n* OK bandwidth limits"
    answer = f"* 1 FETCH (UID 1 BODY[1] {{{{{len(text)}}}}}\r\n{text})\r\n{{tag}} OK done"
    server = Server(monkeypatch, "UID", answer)
    reader = GmailReader(lambda: ImapMailbox("a@b.c", "token"), pause_file)
    found = reader.call(Priority.RUN, lambda m: m.parts([1], [Section("1")]))
    assert found == {1: {Section("1"): text.encode()}} and reader.paused_until is None
    reader.close()
    server.socket.close()


def test_an_ordinary_refusal_starts_no_pause(pause_file, monkeypatch):
    server = Server(monkeypatch, "UID", "{tag} NO [UNAVAILABLE] Try later")
    reader = GmailReader(lambda: ImapMailbox("a@b.c", "token"), pause_file)
    with pytest.raises(imaplib.IMAP4.error):
        reader.call(Priority.RUN, lambda m: m.search("has:attachment"))
    assert reader.paused_until is None
    reader.close()
    server.socket.close()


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
