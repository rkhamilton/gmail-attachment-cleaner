"""Running the queue against a fake mailbox, and interrupting it at every step."""

import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from gmail_attachment_cleaner import history, runner
from gmail_attachment_cleaner.browse import Index, ListRequest
from gmail_attachment_cleaner.database import Cleaned
from gmail_attachment_cleaner.gmail import Gmail, Response
from gmail_attachment_cleaner.google import NetworkError, SignInExpired
from gmail_attachment_cleaner.imap import Throttled
from gmail_attachment_cleaner.marks import Marks, review
from gmail_attachment_cleaner.reader import GmailReader, PauseFile, ReaderClosed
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
        self.runner: Runner | None = None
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
            assert original in self.mail.outside_trash() or self.copies(original), f"{original} is lost"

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
    app.runner.close()
    app.reader.close()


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
    app.clean(A)
    assert names(app) == [
        "GET /messages/10",
        "POST /messages",
        "GET /messages/c4",
        "POST /messages/10/trash",
    ]
    assert app.gmail.usage.total == 125
    asked = {section.part for _, sections in app.mail.part_requests for section in sections}
    assert asked == {"HEADER", "1", "1.MIME"}


def test_emails_are_read_from_gmail_together(app):
    app.clean(A, B, C, D)
    assert len(app.mail.part_requests) == 1


def test_cleaned_emails_count_as_reviewed(app):
    app.marks.mark([D], "keep")
    app.clean(A, B)
    found = review(app.engine)
    assert (found.reviewed, found.unreviewed) == (3, 1)


def test_an_email_deleted_in_gmail_meanwhile_just_leaves_the_queue(app):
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


STEPS = range(8)  # two emails, four requests each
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


# When a copy isn't right


def wrong_label(copy):
    copy.labels = copy.labels | {"SPAM"}


def read_state(copy):
    copy.labels = copy.labels - {"UNREAD"}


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
    monkeypatch.setattr(runner, "without_attachments", lambda *args: 1 / 0)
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
