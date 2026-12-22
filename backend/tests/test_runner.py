"""Running the queue against a fake mailbox, and interrupting it at every step."""

import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from gmail_attachment_cleaner import copies, history, runner
from gmail_attachment_cleaner.browse import Index, ListRequest
from gmail_attachment_cleaner.copies import Copies
from gmail_attachment_cleaner.database import Cleaned, FileFacts, Run
from gmail_attachment_cleaner.gmail import API, Gmail, Request, Response
from gmail_attachment_cleaner.google import NetworkError, SignInExpired
from gmail_attachment_cleaner.imap import Throttled
from gmail_attachment_cleaner.marks import Marks, review
from gmail_attachment_cleaner.reader import GmailReader, OpenFailed, PauseFile, ReaderClosed
from gmail_attachment_cleaner.rebuild import MARKER
from gmail_attachment_cleaner.runner import CantRun, Runner
from gmail_attachment_cleaner.scan import Scanner, Turns, add_messages

from .conftest import wait_for
from .fakes import ADDRESS, FakeGmail, Stored, message

A, B, C, D = "10", "20", "30", "40"
MAILBOX = [
    message(1, size=4_000_000, files=[("a.jpg", "image/jpeg", 3_000_000)], labels=["\\Inbox", "Family"]),
    message(2, size=3_000_000, files=[("b.pdf", "application/pdf", 2_000_000)], read=True, thread=1),
    message(3, size=2_000_000, files=[("c.zip", "application/zip", 1_000_000)], labels=["\\Sent"]),
    message(4, size=1_000_000, files=[("d.jpg", "image/jpeg", 500_000)]),
]


@pytest.fixture(autouse=True)
def quickly(monkeypatch):
    monkeypatch.setattr(runner, "LOOK_AGAIN", 0)
    monkeypatch.setattr(runner, "BACKOFF", (0, 0, 0))
    monkeypatch.setattr(runner, "OFFLINE_WAIT", 0.01)
    monkeypatch.setattr(runner, "NOT_YET", timedelta(0))
    monkeypatch.setattr("gmail_attachment_cleaner.gmail.UNITS_PER_MINUTE", 10**9)


class App:
    """The parts of the app a run uses, sharing one mailbox and database across restarts."""

    def __init__(self, engine, folder, messages=MAILBOX):
        self.engine = engine
        self.folder = folder
        self.mail = FakeGmail(messages)
        self.before = {i: (set(m.labels), m.thread_id, m.date) for i, m in self.mail.stored.items()}
        self.mail.on_request = lambda name, request: self.check_nothing_is_lost()
        self.signed_out = 0
        self.lost: list[str] = []  # emails that at some moment had no good version outside Trash
        self.runner: Runner | None = None
        self.may_go: set[str] = set()  # those the test itself deletes for good
        add_messages(engine, list(messages))
        self.start()

    def start(self) -> None:
        self.gmail = Gmail(self.mail.send, lambda: "token", self.folder)
        self.reader = GmailReader(self.mail.open, PauseFile(self.folder / "pause.json"))
        self.marks = Marks(self.engine)
        self.turns = Turns()
        self.scanner = Scanner(self.engine, self.reader, lambda: None, lambda: None, turns=self.turns)
        self.runner = Runner(
            self.engine, self.reader, self.gmail, self.marks, self.turns, on_sign_in_expired=self._expired
        )

    def _expired(self) -> None:
        self.signed_out += 1

    def gmail_request(self, method: str, path: str) -> Request:
        """A request from outside the app, as when the person uses Gmail."""
        return Request(method, API + path, "token", [], None, None)

    def restart(self) -> None:
        self.runner.close()
        self.reader.close()
        self.start()
        self.runner.open()

    def run(self, *ids: str) -> None:
        self.marks.mark(list(ids), "remove")
        self.runner.run()

    def done(self) -> runner.RunEnded:
        wait_for(lambda: self.runner.progress is None and self.runner.ended)
        return self.runner.ended

    def clean(self, *ids: str) -> runner.RunEnded:
        self.run(*ids)
        return self.done()

    def idle(self) -> None:
        """Wait until the background thread has nothing left to do, or has ended."""
        finished = []
        self.runner._add_job(lambda: finished.append(True))
        wait_for(lambda: finished or not self.runner._thread.is_alive())

    # What must always hold

    def copies(self, original: str) -> list[Stored]:
        """The good copies of an email outside Trash."""
        name = f"<{original}@example.com>".encode()
        return [m for m in self.mail.outside_trash().values() if m.raw and name in m.raw]

    def check_nothing_is_lost(self) -> None:
        for original in self.before:
            if original not in self.mail.outside_trash() and not self.copies(original):
                self.lost.append(original)  # the runner would catch an exception, so the fixture checks this

    def check_one_of_each(self) -> None:
        for original, (labels, thread, date) in self.before.items():
            kept = [m for m in self.mail.outside_trash().values() if m.id == original]
            kept += self.copies(original)
            assert len(kept) == 1, f"{original}: {len(kept)}"
            assert (kept[0].labels, kept[0].thread_id, kept[0].date) == (labels, thread, date)

    def states(self) -> dict[str, str]:
        with Session(self.engine) as session:
            return dict(session.execute(select(Cleaned.message_id, Cleaned.state).order_by(Cleaned.id)).all())

    def queue(self) -> list[str]:
        return Index(self.engine, ADDRESS).list(ListRequest(view="queue")).ids

    def rows(self, *ids: str):
        return Index(self.engine, ADDRESS, self.marks).rows(ids)


@pytest.fixture
def app(engine, tmp_path):
    app = App(engine, tmp_path)
    yield app
    app.check_nothing_is_lost()
    lost = [i for i in app.lost if i not in app.may_go]
    assert not lost, f"lost: {lost}"
    app.runner.close()
    app.reader.close()


def test_the_files_of_a_cleaned_email_are_kept_on_record_through_an_undo_and_another_clean(app):
    app.clean(A)

    def recorded():
        with Session(app.engine) as session:
            return [(f.message_id, f.name, f.size) for f in session.scalars(select(FileFacts))]

    assert recorded() == [(A, "a.jpg", 3_000_000)]
    with Session(app.engine) as session:
        row_id = session.scalar(select(Cleaned.id))
    app.runner.undo(cleaned_id=row_id)
    app.done()
    app.idle()
    assert app.states() == {A: "undone"}
    add_messages(app.engine, [MAILBOX[0]])
    app.clean(A)
    assert recorded() == [(A, "a.jpg", 3_000_000)]


def names(app: App) -> list[str]:
    return [f"{r.method} {r.url.partition('/users/me')[2]}" for r in app.mail.sent]


# A run


def test_a_run_replaces_each_email_with_a_copy_and_trashes_the_original(app):
    ended = app.clean(A, B, C)
    assert (ended.ended, ended.done, ended.failed, ended.left) == ("finished", 3, 0, 0)
    app.check_one_of_each()
    for original in (A, B, C):
        assert "TRASH" in app.mail.stored[original].labels
        [copy] = app.copies(original)
        assert b"Attachments removed" not in copy.raw  # it's encoded
        assert MARKER.encode() in copy.raw
    assert app.queue() == []
    assert app.rows(A, B, C, D)[0].id == D  # the cleaned ones are no longer in the list


def test_cleaning_costs_125_units_and_never_downloads_an_attachment(app):
    app.clean(B)
    assert names(app) == [
        "GET /messages/20",
        "POST /messages",
        "GET /messages/c4",
        "POST /messages/20/trash",
    ]
    assert app.gmail.usage.total == 125 + 2 * 5  # and two searches a minute for all of them
    asked = {section.part for _, sections in app.mail.part_requests for section in sections}
    assert asked == {"HEADER", "1", "1.MIME"}


def test_an_unread_copy_is_added_as_read_so_phones_show_no_notification(app):
    added = []
    app.mail.alter_copy = lambda copy: added.append(set(copy.labels))
    app.clean(A)
    assert "UNREAD" not in added[0]
    assert names(app)[-2:] == ["POST /messages/c4/modify", "POST /messages/10/trash"]
    app.check_one_of_each()  # and it ends up unread, like the original
    assert app.gmail.usage.total == 130 + 2 * 5


def test_emails_are_read_from_gmail_together(app):
    app.clean(A, B, C, D)
    assert len(app.mail.part_requests) == 1


def test_a_run_and_an_undo_say_how_long_they_took(app):
    assert app.clean(A).seconds >= 1
    assert history.runs(app.engine)[0].seconds >= 1
    app.runner.undo(run_id=1)
    assert app.done().seconds >= 1


def test_a_run_says_how_much_waits_in_trash_and_until_when(app):
    in_a_month = datetime.now(UTC) + timedelta(days=30)
    ended = app.clean(A, B)
    run = history.runs(app.engine)[0]
    assert abs(ended.freed_by - in_a_month) < timedelta(minutes=1)
    assert run.freed_by == ended.freed_by
    assert run.waiting == run.size == ended.size
    app.runner.undo(run_id=1)
    app.done()
    run = history.runs(app.engine)[0]
    assert (run.waiting, run.freed_by) == (0, None)


def test_cleaned_emails_count_as_reviewed(app):
    app.marks.mark([D], "keep")
    app.clean(A, B)
    found = review(app.engine)
    assert (found.reviewed, found.unreviewed) == (3, 1)


def test_an_email_deleted_in_gmail_meanwhile_just_leaves_the_queue(app):
    app.may_go = {A, B}
    app.mail.stored[A].labels = {"TRASH"}
    del app.mail.stored[B]
    app.mail.on_request = lambda name, request: None
    ended = app.clean(A, B, C)
    assert (ended.done, ended.failed) == (1, 0)
    assert app.queue() == []
    assert app.states() == {C: "cleaned"}


def test_nothing_queued_or_already_running_is_refused(app):
    with pytest.raises(CantRun):
        app.runner.run()
    app.mail.on_request = lambda name, request: time.sleep(0.05)
    app.run(A)
    with pytest.raises(CantRun):
        app.runner.run()
    app.done()


def test_see_result_shows_the_text_and_changes_nothing(app):
    text = app.runner.result(A)
    assert text == "Hello from Message 1\n\n[Attachments removed:\na.jpg (3.0 MB)]"
    assert app.mail.sent == []


# Interruptions at every step


STEPS = range(9)  # two emails, four requests each, and one more to mark the first as unread
UNDO_STEPS = range(12)  # two emails, at most six requests each


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("done", [False, True], ids=["before", "after"])
def test_losing_the_connection_at_any_step(app, step, done):
    app.mail.lose_answers = done
    app.mail.api_failures = [None] * step + [NetworkError()]
    ended = app.clean(A, B)
    assert (ended.ended, ended.done, ended.failed) == ("finished", 2, 0)
    app.check_one_of_each()
    assert app.states() == {A: "cleaned", B: "cleaned"}


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("done", [False, True], ids=["before", "after"])
def test_the_app_closing_at_any_step(app, step, done):
    app.mail.lose_answers = done
    app.mail.api_failures = [None] * step + [ReaderClosed()]  # as when the app closes
    app.run(A, B)
    wait_for(lambda: not app.runner._thread.is_alive())
    app.restart()
    ended = app.done()
    assert ended.ended == "interrupted"
    app.check_one_of_each()
    assert not set(app.states().values()) & set(runner.IN_PROGRESS)
    # It finished only what was in progress. The rest are still queued, and another run does them.
    assert ended.done + len(app.queue()) == 2
    assert ended.left == len(app.queue())
    if app.queue():
        app.runner.run()
        app.done()
    app.check_one_of_each()
    assert set(app.states().values()) == {"cleaned"}


@pytest.mark.parametrize("step", UNDO_STEPS)
@pytest.mark.parametrize("done", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("closing", [False, True], ids=["connection", "app"])
def test_interrupting_an_undo_at_any_step(app, step, done, closing):
    app.clean(A, B)
    # Archived since: the change is kept, wherever the undo is interrupted.
    app.copies(A)[0].labels = {"Label_Family"}
    app.before[A] = ({"Label_Family"}, *app.before[A][1:])
    app.mail.lose_answers = done
    app.mail.api_failures = [None] * step + [ReaderClosed() if closing else NetworkError()]
    app.runner.undo(run_id=1)
    if closing:
        wait_for(lambda: not app.runner._thread.is_alive() or app.runner.ended)
        app.restart()
        app.idle()
        if "cleaned" in app.states().values():
            app.runner.undo(run_id=1)
            app.done()
    else:
        ended = app.done()
        assert (ended.kind, ended.done, ended.failed) == ("undo", 2, 0)
    app.check_one_of_each()
    assert app.states() == {A: "undone", B: "undone"}
    assert {A, B} <= set(app.mail.outside_trash())


def test_a_copy_that_turns_up_late_is_not_kept_twice(app, monkeypatch):
    """The copy was added, but Gmail didn't show it until after the app had added another."""
    app.mail.lose_answers = True
    app.mail.api_failures = [None, NetworkError()]
    real, looks = app.gmail.copies, []

    def slow_to_show(*args):
        looks.append(args)
        return [] if len(looks) <= 2 else real(*args)

    monkeypatch.setattr(app.gmail, "copies", slow_to_show)
    app.clean(A)
    app.check_one_of_each()
    assert len([m for m in app.mail.stored.values() if m.raw]) == 2


def test_a_lost_copy_is_given_a_whole_minute_to_turn_up(app, monkeypatch):
    waits = []
    monkeypatch.setattr(runner, "LOOK_AGAIN", 60)
    monkeypatch.setattr(
        app.runner,
        "_wait_until",
        lambda when, phase: waits.append((when - datetime.now(UTC)).total_seconds()),
    )
    app.mail.api_failures = [None, NetworkError()]
    app.clean(A)
    assert max(waits) == pytest.approx(60, abs=1)
    app.check_one_of_each()


def test_a_second_copy_is_removed_even_if_that_is_interrupted(app, monkeypatch):
    app.mail.lose_answers = True
    app.mail.api_failures = [None, NetworkError()]
    real, looks = app.gmail.copies, []

    def slow_to_show(*args):
        looks.append(args)
        found = [] if len(looks) <= 2 else real(*args)
        if len(looks) == 3:  # the next request, moving the second copy to Trash, never arrives
            app.mail.lose_answers = False
            app.mail.api_failures = [NetworkError()]
        return found

    monkeypatch.setattr(app.gmail, "copies", slow_to_show)
    app.clean(A)
    app.check_one_of_each()


# The person changing things in Gmail while an email is half done


def close_at(app, step):
    """Close the app when it's about to make this request, leaving the email half done."""
    app.mail.api_failures = [None] * step + [ReaderClosed()]
    app.run(A)
    wait_for(lambda: not app.runner._thread.is_alive())


def delete(app, message_id):
    app.mail.send(app.gmail_request("POST", f"/messages/{message_id}/trash"))


@pytest.mark.parametrize("step", [2, 3], ids=["added", "checked"])
@pytest.mark.parametrize("scanned", [False, True])
def test_the_original_is_kept_if_its_copy_was_deleted(app, step, scanned):
    close_at(app, step)
    delete(app, app.copies(A)[0].id)
    app.restart()
    if scanned:
        app.scanner.start()
    ended = app.done()
    assert (ended.done, ended.failed) == (0, 1)
    assert "TRASH" not in app.mail.stored[A].labels
    app.check_one_of_each()


@pytest.mark.parametrize("step", [2, 3], ids=["added", "checked"])
@pytest.mark.parametrize("scanned", [False, True])
def test_the_copy_is_kept_if_the_original_was_deleted(app, step, scanned):
    close_at(app, step)
    delete(app, A)
    if scanned:
        app.start()
        app.scanner.start()
        wait_for(lambda: not app.scanner.running)
    app.restart()
    assert app.done().done == 1
    labels, *rest = app.before[A]
    app.before[A] = (labels - {"UNREAD"}, *rest)  # they had seen it: they deleted it
    app.check_one_of_each()
    assert app.states() == {A: "cleaned"}  # so it can still be undone


def test_an_email_deleted_before_its_copy_was_added_is_not_brought_back(app):
    app.may_go = {A}
    close_at(app, 1)
    app.mail.on_request = lambda name, request: None
    delete(app, A)
    app.restart()
    app.done()
    assert app.copies(A) == []


def test_labels_changed_while_the_app_was_closed_are_kept(app):
    close_at(app, 3)
    app.mail.stored[A].labels = {"Label_Family", "Label_New"}  # archived, read and filed
    app.restart()
    app.done()
    assert app.copies(A)[0].labels == {"Label_Family", "Label_New"}
    assert "TRASH" in app.mail.stored[A].labels


def test_a_step_does_nothing_if_the_email_has_moved_on(app):
    app.clean(A)
    row = app.runner._row(1)
    row.state = "added"  # what an older copy of the app might still believe
    with pytest.raises(runner._Moved):
        app.runner._advance(row, "rejected")
    assert app.states() == {A: "cleaned"}


# Gmail refusing one email must never hold up the others


REFUSABLE = ["messages.get", "reading the copy", "messages.insert", "messages.trash", "threads.get"]


@pytest.mark.parametrize("refused", REFUSABLE)
def test_a_refusal_fails_one_email_and_the_rest_go_on(app, refused):
    real = app.mail._answer

    def answer(name, parts, params, request):
        about_a = A in parts or b'"t1"' in (request.body or b"") or parts[-1] == app.before[A][1]
        copy = app.mail.stored.get(parts[1]) if len(parts) > 1 else None
        about_a = about_a or bool(copy and copy.raw and b"<10@example.com>" in copy.raw)
        reading = name == "messages.get" and params.get("format") == "raw"
        if refused == "reading the copy" and reading and copy and about_a:
            return Response(400)
        if refused == name == "messages.trash" and copy and copy.raw:
            return real(name, parts, params, request)  # only the original is refused
        if name == refused and (about_a or name == "messages.insert" and b"<10@" in request.body):
            return Response(400)
        return real(name, parts, params, request)

    app.mail._answer = answer
    if refused == "threads.get":
        app.mail.api_failures = [None, NetworkError()]  # so that it has to look for its copy
    ended = app.clean(A, C, D)
    assert (ended.ended, ended.done, ended.failed) == ("finished", 2, 1)
    assert app.rows(A)[0].problem == "refused"
    app.check_one_of_each()


def test_a_copy_added_just_before_an_error_is_not_left_behind(app, monkeypatch):
    real, failed = app.runner._advance, []

    def broken_once(row, state, **changes):
        if state == "added" and not failed:
            failed.append(True)
            raise RuntimeError("the disk is full")
        real(row, state, **changes)

    monkeypatch.setattr(app.runner, "_advance", broken_once)
    ended = app.clean(A)
    assert (ended.done, ended.failed) == (0, 1)
    app.check_one_of_each()
    assert "TRASH" not in app.mail.stored[A].labels


def test_undoing_leaves_a_copy_already_in_trash_alone(app):
    app.clean(A)
    [copy] = app.copies(A)
    app.mail.on_request = lambda name, request: None
    delete(app, copy.id)
    real = app.mail._answer

    def answer(name, parts, params, request):
        if name == "messages.trash" and parts[1] == copy.id:
            return Response(400)
        return real(name, parts, params, request)

    app.mail._answer = answer
    app.runner.undo(run_id=1)
    assert app.done().done == 1
    assert "TRASH" not in app.mail.stored[A].labels


def test_history_says_if_the_copy_kept_was_never_found_to_match(app):
    app.mail.alter_copy = cut_short
    close_at(app, 2)
    delete(app, A)
    app.restart()
    app.done()
    [email] = history.emails(app.engine, 1, 0).emails
    assert (email.state, email.reason) == ("cleaned", "check")
    assert email.undo_until


def test_a_run_interrupted_for_good_is_still_closed_when_the_app_opens(app, monkeypatch):
    close_at(app, 3)
    app.runner.close()
    app.start()
    monkeypatch.setattr(app.runner, "_settled", lambda start: 1 / 0)
    app.runner.open()
    app.done()
    with Session(app.engine) as session:
        assert session.scalar(select(Run.ended)) == "interrupted"


def test_an_undo_that_is_refused_leaves_one_version(app):
    app.clean(A)
    [copy] = app.copies(A)
    real = app.mail._answer

    def answer(name, parts, params, request):
        if name == "messages.trash" and parts[1] == copy.id:
            return Response(400)
        return real(name, parts, params, request)

    app.mail._answer = answer
    app.runner.undo(run_id=1)
    assert app.done().failed == 1
    app.check_one_of_each()
    assert app.states() == {A: "cleaned"}


def test_an_unreadable_message_id_does_not_stop_the_run(app):
    app.may_go = {A}  # the check looks for its copy by Message-ID
    header = (
        "From: x@y.z\r\nSubject: s\r\nDate: Tue, 01 Jan 2019 00:00:00 +0000\r\nMessage-ID: <\xe9@b>\r\n"
        'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="B"\r\n\r\n'
    ).encode("latin-1")
    app.mail.contents[1] = {"HEADER": header}
    app.mail.on_request = lambda name, request: None  # its copy can't be recognised by Message-ID
    app.mail.stored[A].date = datetime(2019, 1, 1, tzinfo=UTC)
    ended = app.clean(A, B)
    assert (ended.done, ended.failed) == (2, 0)


# When a copy isn't right


def wrong_label(copy):
    copy.labels = copy.labels | {"SPAM"}


def read_state(copy):
    copy.labels = copy.labels ^ {"UNREAD"}


def other_conversation(copy):
    copy.thread_id = "elsewhere"


def other_date(copy):
    copy.date += timedelta(hours=2)


def cut_short(copy):
    copy.raw = copy.raw[:-20]


def other_header(copy):
    copy.raw = copy.raw.replace(b"Subject: Message", b"Subject: Massage")


@pytest.mark.parametrize(
    "alter", [wrong_label, read_state, other_conversation, other_date, cut_short, other_header]
)
def test_the_original_is_left_alone_if_its_copy_does_not_match(app, alter):
    app.mail.alter_copy = alter
    ended = app.clean(A)
    assert (ended.done, ended.failed) == (0, 1)
    assert app.mail.stored[A].labels == app.before[A][0]
    assert [m.labels for m in app.mail.stored.values() if m.raw] != []
    assert app.copies(A) == []  # its copy went to Trash
    [row] = app.rows(A)
    assert (row.status, row.problem) == ("failed", "check")
    assert app.queue() == []


def misplace(app, times: int) -> None:
    """Gmail puts the next copies in other conversations, as it once did on the test account."""
    left = [other_conversation] * times
    app.mail.alter_copy = lambda copy: left.pop()(copy) if left else None


def test_a_copy_in_the_wrong_conversation_is_added_once_more(app):
    misplace(app, 1)
    ended = app.clean(A)
    assert (ended.done, ended.failed) == (1, 0)
    app.check_one_of_each()
    assert app.gmail.usage.total == 130 + 2 * 5 + 25 + 60 + 3 * 20  # another copy, and the first one to Trash
    with Session(app.engine) as session:
        assert session.scalar(select(Cleaned.reason)) is None


def test_a_second_copy_in_the_wrong_conversation_is_a_failure(app):
    misplace(app, 5)
    ended = app.clean(A)
    assert (ended.done, ended.failed) == (0, 1)
    app.check_one_of_each()
    assert A in app.mail.outside_trash()
    assert len([m for m in app.mail.stored.values() if m.raw]) == 2  # it didn't go on trying


@pytest.mark.parametrize("step", range(10))
@pytest.mark.parametrize("done", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("closing", [False, True], ids=["connection", "app"])
def test_interrupting_the_second_try_at_any_step(app, step, done, closing):
    misplace(app, 1)
    app.mail.lose_answers = done
    app.mail.api_failures = [None] * step + [ReaderClosed() if closing else NetworkError()]
    app.run(A)
    if closing:
        wait_for(lambda: not app.runner._thread.is_alive() or app.runner.ended)
        app.restart()
        app.idle()
        if app.queue():
            app.runner.run()
            app.done()
    else:
        assert app.done().done == 1
    app.check_one_of_each()
    assert set(app.states().values()) == {"cleaned"}
    assert len([m for m in app.mail.outside_trash().values() if m.raw]) == 1


def test_a_failed_email_can_be_queued_again(app):
    app.mail.alter_copy = cut_short
    app.clean(A)
    app.mail.alter_copy = lambda copy: None
    assert app.clean(A).done == 1
    app.check_one_of_each()


def test_gmail_refusing_the_copy_is_a_failure(app):
    app.mail.api_failures = [None, Response(400)]
    app.clean(A)
    assert app.rows(A)[0].problem == "refused"
    app.check_one_of_each()


def test_a_date_header_far_from_gmails_date_is_a_failure(app):
    app.mail.stored[A].date += timedelta(hours=5)
    app.clean(A)
    assert app.rows(A)[0].problem == "date"
    assert names(app) == ["GET /messages/10"]


def test_an_email_unlike_the_index_is_a_failure(app):
    other = app.mail.messages[2].attachments
    app.mail.messages[1] = replace(app.mail.messages[1], attachments=other)
    app.clean(A)
    assert app.rows(A)[0].problem == "changed"
    assert names(app) == ["GET /messages/10"]


@pytest.mark.parametrize("search", ["in:snoozed", "is:muted"])
def test_a_snoozed_or_muted_email_is_left_alone(app, search):
    app.mail.set_aside[search] = {app.mail.stored[A].thread_id}
    ended = app.clean(A, C)
    assert (ended.done, ended.failed) == (1, 1)
    assert app.rows(A)[0].problem == "snoozed"
    assert app.copies(A) == [] and A in app.mail.outside_trash()

    app.mail.set_aside[search] = set()  # unsnoozed, and queued again at once
    assert app.clean(A).done == 1


def test_an_email_snoozed_while_the_app_was_closed_keeps_its_original(app):
    close_at(app, 3)
    app.mail.set_aside["in:snoozed"] = {app.mail.stored[A].thread_id}
    app.restart()
    assert app.done().failed == 1
    assert app.copies(A) == [] and A in app.mail.outside_trash()


def test_undo_leaves_a_snoozed_copy_alone(app):
    app.clean(A)
    app.mail.set_aside["in:snoozed"] = {app.mail.stored[A].thread_id}
    app.runner.undo(run_id=1)
    assert app.done().failed == 1
    assert app.states() == {A: "cleaned"}
    assert len(app.copies(A)) == 1


def test_nothing_is_cleaned_until_the_app_knows_what_is_snoozed(app):
    app.mail.set_aside_failures = [NetworkError(), Response(400)]
    ended = app.clean(A)
    assert (ended.done, ended.failed) == (0, 1)
    assert app.rows(A)[0].problem == "refused"
    assert app.copies(A) == [] and A in app.mail.outside_trash()


@pytest.mark.parametrize("failure", [NetworkError(), ReaderClosed(), Response(400), Response(429)])
@pytest.mark.parametrize("search", range(4))  # two before the copy is added, two before the original goes
def test_a_failed_search_for_snoozed_emails_never_loses_one(app, monkeypatch, search, failure):
    monkeypatch.setattr(runner, "SET_ASIDE_FOR", 0)
    monkeypatch.setattr("gmail_attachment_cleaner.reader.PAUSE_HOURS", [0])
    app.mail.set_aside_failures = [None] * search + [failure]
    app.run(A)
    wait_for(lambda: not app.runner._thread.is_alive() or app.runner.ended)
    if isinstance(failure, ReaderClosed):
        app.restart()
        app.idle()
    app.check_one_of_each()
    assert not set(app.states().values()) & set(runner.IN_PROGRESS)


@pytest.mark.parametrize("moment", ["in:snoozed", "messages.modify"])
@pytest.mark.parametrize("gone", [False, True], ids=["in Trash", "for good"])
def test_a_copy_deleted_at_the_last_moment_keeps_the_original(app, monkeypatch, moment, gone):
    monkeypatch.setattr(runner, "SET_ASIDE_FOR", 0)
    check = app.mail.on_request

    def person(name, request):
        if moment in (name, dict(request.params).get("q")):
            for copy in app.copies(A):
                if gone:
                    del app.mail.stored[copy.id]
                else:
                    copy.labels = {"TRASH"}
        check(name, request)

    app.mail.on_request = person
    assert app.clean(A).failed == 1
    assert A in app.mail.outside_trash()


def test_the_last_steps_never_wait_for_the_limit(app, monkeypatch):
    """Otherwise the person could delete the copy between the app's last look and the original going."""
    monkeypatch.setattr("gmail_attachment_cleaner.gmail.UNITS_PER_MINUTE", 125)  # runs out before the trash
    now, waited = [time.time()], []
    monkeypatch.setattr(app.gmail, "clock", lambda: now[0])
    monkeypatch.setattr(runner.time, "time", lambda: now[0])  # so that what it saw before a wait is too old

    def sleep(seconds):
        waited.append(len(app.mail.sent))
        now[0] += seconds

    monkeypatch.setattr(app.gmail, "sleep", sleep)
    app.clean(A, B)
    sent = names(app)
    changes = {n for n, name in enumerate(sent) if name.endswith(("/modify", "/trash"))}
    assert len(changes) == 3 and waited
    assert not set(waited) & changes


@pytest.mark.parametrize("header", [True, False], ids=["Message-ID", "none"])
def test_a_lost_copy_in_another_conversation_is_found(app, monkeypatch, header):
    real = app.runner.copies.build

    def build(*args, **kwargs):
        built = real(*args, **kwargs)
        return built if header else replace(built, raw=built.raw.replace(b"Message-ID:", b"X-Old-ID:"))

    monkeypatch.setattr(app.runner.copies, "build", build)
    misplace(app, 1)
    app.mail.lose_answers = True
    app.mail.api_failures = [None, NetworkError()]
    assert app.clean(A).done == 1
    app.check_one_of_each()


def test_a_second_try_that_cannot_be_built_is_a_failure(app, monkeypatch):
    misplace(app, 1)
    close_at(app, 5)  # its misplaced copy is about to go to Trash
    monkeypatch.setattr(Copies, "_read", lambda *args: {})
    app.restart()
    assert app.done().failed == 1
    assert app.states() == {A: "failed"}
    app.check_one_of_each()


@pytest.mark.parametrize("step", range(4))
def test_a_copy_snoozed_while_an_undo_was_interrupted_is_never_lost(app, step):
    app.clean(A)
    app.mail.api_failures = [None] * step + [ReaderClosed()]
    app.runner.undo(run_id=1)
    wait_for(lambda: not app.runner._thread.is_alive())
    copy = app.copies(A)[0]
    copy.labels = copy.labels - {"INBOX"}  # as Gmail does to a snoozed email
    app.mail.set_aside["in:snoozed"] = {copy.thread_id}
    app.restart()
    app.idle()
    if app.states() == {A: "cleaned"}:
        assert app.copies(A) == [copy]  # still snoozed
    else:
        assert app.states() == {A: "undone"} and app.copies(A) == []
        assert "INBOX" in app.mail.stored[A].labels


def test_a_refused_search_fails_one_undo_and_the_rest_go_on(app, monkeypatch):
    app.clean(A, B)
    monkeypatch.setattr(runner, "SET_ASIDE_FOR", 0)
    app.mail.set_aside_failures = [Response(400)]
    app.runner.undo(run_id=1)
    ended = app.done()
    assert (ended.ended, ended.done, ended.failed) == ("finished", 1, 1)


def test_an_email_that_became_a_draft_is_a_failure(app):
    app.mail.stored[A].labels.add("DRAFT")
    app.clean(A)
    assert app.rows(A)[0].problem == "draft"


def test_three_suspicious_failures_in_a_row_stop_the_run(app):
    app.mail.alter_copy = cut_short
    ended = app.clean(A, B, C, D)
    assert (ended.ended, ended.failed, ended.left) == ("problem", 3, 1)
    assert app.queue() == [D]


def test_emails_that_simply_cannot_be_cleaned_do_not_stop_the_run(app):
    for i in (A, B, C):
        app.mail.stored[i].date += timedelta(hours=5)
    ended = app.clean(A, B, C, D)
    assert (ended.ended, ended.done, ended.failed) == ("finished", 1, 3)


def test_a_bug_in_the_app_leaves_the_original_alone(app, monkeypatch):
    monkeypatch.setattr(copies, "without_attachments", lambda *args: 1 / 0)
    app.clean(A)
    assert app.rows(A)[0].problem == "unexpected"
    app.check_one_of_each()


# Stopping and waiting


def test_stop_finishes_the_email_in_progress_and_leaves_the_rest_queued(app):
    def stop(name, request):
        if name == "messages.insert":
            app.runner.stop_run()

    app.mail.on_request = stop
    ended = app.clean(A, B, C)
    assert (ended.ended, ended.done, ended.left) == ("stopped", 1, 2)
    assert app.queue() == [B, C]
    app.check_one_of_each()
    app.mail.on_request = lambda name, request: None
    app.runner.run()
    assert app.done().done == 2


@pytest.mark.parametrize("step", range(4))
def test_nothing_is_sent_while_google_limits_the_app(app, step):
    app.mail.api_failures = [None] * step + [Response(429)]
    app.run(A, B)
    wait_for(lambda: app.runner.progress.phase == "paused")
    assert app.runner.progress.retry_at > datetime.now(UTC) + timedelta(minutes=59)
    sent = len(app.mail.sent)
    app.runner.stop_run()
    time.sleep(0.05)
    assert len(app.mail.sent) == sent
    if step == 0:  # nothing is half done, so it stops at once
        assert app.done().ended == "stopped"
        assert app.queue() == [A, B]
    else:  # it says it's stopping, and waits to finish the one email
        assert app.runner.progress.stopping
    app.check_nothing_is_lost()


def test_a_run_waits_out_a_throttled_connection(app):
    app.mail.failures = [Throttled()]
    app.run(A)
    wait_for(lambda: app.runner.progress.phase == "paused")
    app.reader._pause = None  # the pause passes
    app.runner.stop_run()
    assert app.done().ended == "stopped"
    assert app.queue() == [A]


def test_signing_in_is_not_tried_again_and_again(app, monkeypatch):
    waits = []

    def wait(when, phase):
        waits.append(round((when - datetime.now(UTC)).total_seconds()))
        if len(waits) == 6:
            raise ReaderClosed()

    monkeypatch.setattr(app.runner, "_wait_until", wait)
    monkeypatch.setattr(app.reader, "call", lambda *args: (_ for _ in ()).throw(OpenFailed("IMAP is off")))
    app.run(A)
    wait_for(lambda: not app.runner._thread.is_alive())
    assert waits == [60, 300, 900, 3600, 3600, 3600]


def test_finishing_an_old_email_shows_that_it_is_waiting(app):
    close_at(app, 3)
    app.mail.api_failures = [Response(429)]
    app.restart()
    wait_for(lambda: app.runner.progress and app.runner.progress.phase == "paused")
    with pytest.raises(CantRun):
        app.runner.run()


def test_stop_as_a_run_ends_does_not_bring_it_back(app, monkeypatch):
    """Stop reads the progress just before the run ends, and writes it back just after."""
    real, stopping = runner.replace, []

    def slow(progress, **changes):
        if "stopping" in changes:
            stopping.append(True)
            time.sleep(0.2)
        return real(progress, **changes)

    monkeypatch.setattr(runner, "replace", slow)
    finish = app.runner._finish

    def stop_then_finish(ended):
        threading.Thread(target=app.runner.stop_run).start()
        wait_for(lambda: stopping)
        finish(ended)

    monkeypatch.setattr(app.runner, "_finish", stop_then_finish)
    app.clean(A)
    time.sleep(0.3)
    assert app.runner.progress is None


def test_waiting_is_left_out_of_the_time_left(app, monkeypatch):
    times = []
    app.runner.on_change = lambda: app.runner.progress and times.append(app.runner.progress.seconds_left)
    monkeypatch.setattr(runner, "BACKOFF", (0.3,))
    monkeypatch.setattr(runner, "QUICKEST", 0)
    app.mail.api_failures = [NetworkError()]
    app.clean(A, *(B, C, D))
    waited = app.runner._waited
    assert waited >= 0.3
    assert max(times) == 0  # rounded: each email takes a few milliseconds


def test_an_expired_sign_in_ends_the_run_and_the_next_one_finishes_the_email(app):
    app.mail.api_failures = [None, None, SignInExpired()]
    app.run(A, B)
    wait_for(lambda: app.signed_out)
    app.restart()
    ended = app.done()
    assert (ended.ended, ended.done, ended.left) == ("interrupted", 1, 1)
    app.check_one_of_each()


def test_a_scan_waits_for_the_email_in_progress_then_goes_first(app):
    order = []
    app.mail.on_request = lambda name, request: (order.append(name), time.sleep(0.02))
    app.run(A, B, C)
    wait_for(lambda: order)
    app.scanner.start()
    app.done()
    wait_for(lambda: not app.scanner.running)
    assert app.scanner.progress is None
    app.check_one_of_each()
    assert [r.id for r in app.rows(A, B, C, D)] == [D]


# Undo


def test_undo_puts_back_the_original_with_the_copys_labels(app):
    app.clean(A)
    [copy] = app.copies(A)
    copy.labels = {"Label_Trip"}  # the person archived it, read it and filed it elsewhere
    app.runner.undo(cleaned_id=1)
    assert app.done().done == 1
    assert app.mail.stored[A].labels == {"Label_Trip"}
    assert "TRASH" in app.mail.stored[copy.id].labels
    assert app.states() == {A: "undone"}


def test_undo_uses_the_recorded_labels_if_the_copy_is_gone(app):
    app.clean(A)
    del app.mail.stored[app.copies(A)[0].id]
    app.mail.on_request = lambda name, request: None
    app.runner.undo(cleaned_id=1)
    app.done()
    assert app.mail.stored[A].labels == app.before[A][0]


def test_an_original_gone_from_trash_cannot_be_put_back(app):
    app.clean(A)
    app.mail.empty_trash()
    app.runner.undo(cleaned_id=1)
    assert app.done().failed == 1
    assert app.states() == {A: "freed"}
    assert len(app.copies(A)) == 1


def test_an_email_put_back_can_be_reviewed_again(app):
    app.clean(A)
    app.runner.undo(run_id=1)
    app.done()
    app.scanner.start()
    wait_for(lambda: not app.scanner.running)
    [row] = app.rows(A)
    assert row.status == "unreviewed"
    assert review(app.engine).reviewed == 0


# History


def test_history_follows_what_happens_to_the_originals(app):
    app.clean(A, B, C)
    app.mail.alter_copy = cut_short
    app.clean(D)
    saved = history.savings(app.engine)
    assert (saved.freed, saved.emails, saved.runs) == (0, 3, 2)
    assert 8_990_000 < saved.in_trash < 9_000_000

    app.runner.undo(cleaned_id=3)
    app.done()
    del app.mail.stored[A]  # Gmail deleted it after 30 days
    app.mail.stored[B].labels.remove("TRASH")  # the person took it out of Trash
    app.runner._look_in_trash()
    assert app.states() == {A: "freed", B: "restored", C: "undone", D: "failed"}
    saved = history.savings(app.engine)
    assert (saved.in_trash, saved.emails) == (0, 1)
    assert 3_990_000 < saved.freed < 4_000_000

    second, first = history.runs(app.engine)
    assert (second.cleaned, second.failed) == (0, 1)
    assert (first.cleaned, first.in_trash, first.undone, first.size) == (3, 0, 2, saved.freed)
    listed = history.emails(app.engine, 1, 0)
    assert [e.state for e in listed.emails] == ["freed", "restored", "undone"]
    assert [e.files[0].name for e in listed.emails] == ["a.jpg", "b.pdf", "c.zip"]


def test_looking_in_trash_costs_nothing_when_nothing_waits_there(app):
    app.runner.look_in_trash()
    assert app.runner._thread is None


def test_an_original_only_just_trashed_is_not_taken_for_gone(app, monkeypatch):
    monkeypatch.setattr(runner, "NOT_YET", timedelta(hours=1))
    app.clean(A)
    app.mail.empty_trash()
    app.runner._look_in_trash()
    assert app.states() == {A: "cleaned"}
    with Session(app.engine) as session:
        session.execute(update(Cleaned).values(cleaned_at=datetime.now(UTC) - timedelta(hours=2)))
        session.commit()
    app.runner._look_in_trash()
    assert app.states() == {A: "freed"}
