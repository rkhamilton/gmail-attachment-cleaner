"""Running the queue against a fake mailbox, and interrupting it at every step."""

import json
import re
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete as delete_rows
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from gmail_attachment_cleaner import cleaner, copies, history, runner
from gmail_attachment_cleaner.cleanings import IN_PROGRESS, Moved
from gmail_attachment_cleaner.copies import Copies
from gmail_attachment_cleaner.database import Cleaned, Decision, FileFacts, Message, Run
from gmail_attachment_cleaner.email_parts import MARKER
from gmail_attachment_cleaner.gmail import Response
from gmail_attachment_cleaner.google import NetworkError, SignInExpired
from gmail_attachment_cleaner.imap import Throttled
from gmail_attachment_cleaner.marks import review
from gmail_attachment_cleaner.reader import OpenFailed, ReaderClosed
from gmail_attachment_cleaner.runner import CantRun
from gmail_attachment_cleaner.scan import add_messages

from .conftest import wait_for
from .fakes import message
from .running import App

A, B, C, D = "10", "20", "30", "40"
MAILBOX = [
    message(1, size=4_000_000, files=[("a.jpg", "image/jpeg", 3_000_000)], labels=["\\Inbox", "Family"]),
    message(2, size=3_000_000, files=[("b.pdf", "application/pdf", 2_000_000)], read=True, thread=1),
    message(3, size=2_000_000, files=[("c.zip", "application/zip", 1_000_000)], labels=["\\Sent"]),
    message(4, size=1_000_000, files=[("d.jpg", "image/jpeg", 500_000)]),
]


@pytest.fixture
def app(start_app):
    return start_app(MAILBOX)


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
    assert asked == {"HEADER", "1", "1.MIME", "2.MIME"}
    assert app.mail.whole == []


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


@pytest.mark.parametrize("part", ["1", "1.MIME", "HEADER"])
def test_an_email_whose_text_was_cut_short_is_left_alone_until_all_of_it_arrives(app, part):
    app.mail.cut_short = {part}
    assert app.clean(A).failed == 1
    assert app.rows(A)[0].problem == "unreadable"
    assert "TRASH" not in app.mail.stored[A].labels and not app.copies(A)
    app.mail.cut_short = set()
    assert app.clean(A).done == 1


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


def set_when(app, column, row_id: int, when: datetime) -> None:
    with Session(app.engine) as session:
        session.execute(update(column.class_).where(column.class_.id == row_id).values({column: when}))
        session.commit()


def test_a_run_can_be_undone_until_the_day_before_its_first_original_goes(app):
    app.clean(A, B)
    first, second = datetime(2026, 12, 1, 9, tzinfo=UTC), datetime(2026, 12, 3, 9, tzinfo=UTC)
    set_when(app, Cleaned.cleaned_at, 1, first)
    set_when(app, Cleaned.cleaned_at, 2, second)
    [run] = history.runs(app.engine)
    assert run.undo_until == datetime(2026, 12, 30, 9, tzinfo=UTC)
    assert run.freed_by == datetime(2027, 1, 2, 9, tzinfo=UTC)
    one, two = history.emails(app.engine, 1, 0).emails
    assert (one.undo_until, two.undo_until) == (run.undo_until, datetime(2027, 1, 1, 9, tzinfo=UTC))
    app.runner.undo(cleaned_id=1)
    app.done()
    assert history.runs(app.engine)[0].undo_until == two.undo_until


def test_an_original_found_in_trash_already_counts_from_the_start_of_its_run(app):
    cut_off_as_the_original_goes(app)
    began = datetime.now(UTC) - timedelta(days=5)
    set_when(app, Run.started_at, 1, began)
    app.restart()
    app.done()
    assert app.runner.cleanings.row(1).cleaned_at == began


def test_cleaned_emails_count_as_reviewed(app):
    app.marks.mark([D], "keep")
    app.clean(A, B)
    found = review(app.engine)
    assert (found.reviewed, found.unreviewed) == (3, 1)


@pytest.mark.parametrize("where", ["TRASH", "SPAM"])
def test_an_email_deleted_in_gmail_meanwhile_just_leaves_the_queue(app, where):
    app.may_go = {A, B}
    app.mail.stored[A].labels = {where}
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
    assert not set(app.states().values()) & set(IN_PROGRESS)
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
    monkeypatch.setattr(cleaner, "LOOK_AGAIN", 60)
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
    assert (ended.done, ended.skipped) == (0, 1)
    assert "TRASH" not in app.mail.stored[A].labels
    app.check_one_of_each()


def test_the_original_is_kept_if_a_junk_filter_took_its_copy(app):
    app.mail.stored[A].labels -= {"UNREAD"}  # so that nothing about the copy has to change
    close_at(app, 3)
    [copy] = app.copies(A)
    copy.labels = {"SPAM"}
    app.restart()
    assert app.done().skipped == 1
    assert A in app.mail.outside_trash() and "TRASH" in copy.labels


def test_an_email_with_both_versions_in_trash_can_still_be_undone(app):
    """The app was cut off just as it moved the original there, and then the person deleted the copy."""
    app.may_go = {A}
    cut_off_as_the_original_goes(app)
    delete(app, app.copies(A)[0].id)
    app.restart()
    app.done()
    app.runner.undo(cleaned_id=1)
    assert app.done().done == 1
    assert app.mail.stored[A].labels == app.before[A][0]


def cut_off_as_the_original_goes(app):
    app.mail.lose_answers = True
    app.mail.api_failures = [None] * 4 + [ReaderClosed()]
    app.run(A)
    wait_for(lambda: not app.runner._thread.is_alive())
    assert "TRASH" in app.mail.stored[A].labels


@pytest.mark.parametrize("what", ["reject", "undo", "taken out"])
def test_an_original_deleted_just_before_its_copy_goes_is_not_lost(app, what):
    """The person deletes it after the app's last look, as while the app has to sign in again."""
    app.may_go = {A}
    if what == "reject":
        app.mail.alter_copy = cut_short
    else:
        app.clean(A)
        if what == "taken out":
            take_out_and_file(app)
    real, gone = app.mail._answer, []

    def answer(name, parts, params, request):
        if name == "messages.trash" and parts[1] != A and not gone:
            gone.append(True)
            real("messages.trash", ["messages", A], {}, request)
        return real(name, parts, params, request)

    app.mail._answer = answer
    if what == "reject":
        app.clean(A)
        assert gone and app.states() == {A: "cleaned"}
    app.runner.undo(cleaned_id=1)
    assert app.done().done == 1
    assert gone and app.states() == {A: "undone"}
    assert A in app.mail.outside_trash()


@pytest.mark.parametrize("copy_deleted", [False, True])
def test_undo_is_offered_if_gmail_will_not_say_where_the_original_is(app, copy_deleted):
    """The app moved it to Trash, but didn't hear that it had, and then Gmail refuses every request."""
    app.may_go = {A}
    cut_off_as_the_original_goes(app)
    app.mail.lose_answers = False
    if copy_deleted:
        delete(app, app.copies(A)[0].id)
    real, app.mail._answer = app.mail._answer, lambda *args: Response(403)
    app.restart()
    app.done()
    assert app.states() == {A: "cleaned"}
    app.mail._answer = real
    app.runner.undo(cleaned_id=1)
    assert app.done().done == 1
    assert A in app.mail.outside_trash()


def test_a_copy_that_gmail_will_not_trash_is_a_failure(app):
    app.mail.alter_copy = cut_short
    app.mail._answer = refusing(app, "messages.trash", "c4")
    assert app.clean(A).failed == 1
    assert app.states() == {A: "failed"} and A in app.mail.outside_trash()


@pytest.mark.parametrize("refused", [False, True])
def test_undo_is_offered_if_the_original_was_deleted_before_a_second_copy_was_added(app, refused):
    """The app trashed the first copy itself, because it was in the wrong conversation."""
    app.may_go = {A}
    misplace(app, 1)
    close_at(app, 7)
    assert app.states() == {A: "adding"} and app.copies(A) == []
    delete(app, A)
    real = app.mail._answer
    if refused:
        app.mail._answer = lambda *args: Response(403)
    app.restart()
    app.done()
    app.mail._answer = real
    app.runner.undo(cleaned_id=1)
    assert app.done().done == 1
    assert A in app.mail.outside_trash()


def test_a_copy_is_kept_if_the_person_marked_the_original_as_spam(app):
    close_at(app, 3)
    app.mail.stored[A].labels = {"SPAM"}
    app.mail.set_aside["in:snoozed"] = {app.mail.stored[A].thread_id}  # so the copy would go
    app.restart()
    app.done()
    assert len(app.copies(A)) == 1 and app.states() == {A: "cleaned"}


def test_an_undo_leaves_the_copy_if_the_person_marked_the_original_as_spam(app):
    app.clean(A)
    app.mail.stored[A].labels = {"SPAM"}
    app.runner.undo(cleaned_id=1)
    assert app.done().failed == 1
    app.runner._look_in_trash()
    assert len(app.copies(A)) == 1 and app.states() == {A: "cleaned"}
    assert app.mail.stored[A].labels == {"SPAM"}


@pytest.mark.parametrize("copy_deleted", [False, True])
def test_an_original_that_the_app_trashed_from_spam_can_be_undone(app, copy_deleted):
    """Gmail takes it out of Spam as it moves it to Trash, so the person has nothing to do first."""
    app.may_go = {A}
    close_at(app, 3)
    original, [copy] = app.mail.stored[A], app.copies(A)
    original.labels = {"SPAM"}
    app.restart()
    app.done()
    assert app.states() == {A: "cleaned"} and original.labels == {"TRASH"}
    if copy_deleted:
        delete(app, copy.id)
    app.runner.undo(cleaned_id=1)
    assert app.done().done == 1
    assert original.labels == set() and app.states() == {A: "undone"}
    assert A in app.mail.outside_trash() and "TRASH" in copy.labels


@pytest.mark.parametrize("which", [A, B], ids=["the original", "another email"])
@pytest.mark.parametrize("deleted", [False, True])
def test_an_email_that_is_not_the_copy_is_never_taken_for_it(app, which, deleted):
    """Gmail answers with the ID of an email that was there already, instead of adding the copy."""
    app.may_go = {A} if deleted else set()
    real = app.mail._answer

    def answer(name, parts, params, request):
        if name == "messages.insert":
            return Response(200, json.dumps({"id": which}).encode())
        response = real(name, parts, params, request)
        if deleted and name == "messages.get" and params.get("format") == "raw":
            app.mail.stored[A].labels = {"TRASH"}  # by the person, as the app checks its copy
        return response

    app.mail._answer = answer
    app.clean(A)
    if deleted:
        assert app.states() == {A: "cleaned"}
        app.runner.undo(cleaned_id=1)
        assert app.done().done == 1
    else:
        assert app.rows(A)[0].problem == "check"
    assert {A, B} <= set(app.mail.outside_trash())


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


def test_an_email_half_cleaned_when_the_app_opens_cannot_be_marked(app):
    close_at(app, 1)
    app.mail.api_failures = [Response(429)]
    app.restart()
    wait_for(lambda: app.runner.progress and app.runner.progress.phase == "paused")
    refused = app.marks.mark([A], "keep")
    assert (refused.marked, refused.running, app.marks.review().queue.remove) == (0, 1, 0)
    app.runner.close()
    (app.folder / "gmail-api-pause.json").unlink()  # the pause passes
    app.restart()
    app.done()
    assert app.states() == {A: "cleaned"} and not app.marks.running


@pytest.mark.parametrize("step", [1, 2, 3], ids=["adding", "added", "checked"])
def test_an_update_to_the_app_while_an_email_is_half_cleaned_leaves_one_version(app, monkeypatch, step):
    close_at(app, step)
    real = copies.without_attachments

    def updated(email, mark):
        """What the new version makes of the same email."""
        built = real(email, mark)
        return replace(built, raw=built.raw.replace(b"--B\r\n", b"--B\r\nX-New: 1\r\n", 1))

    monkeypatch.setattr(copies, "without_attachments", updated)
    monkeypatch.setattr(copies, "lost", lambda email, built: None)
    app.restart()
    app.done()
    app.check_one_of_each()
    assert app.states() == {A: "failed" if step == 2 else "cleaned"}


@pytest.mark.parametrize("found", [False, True], ids=["copy lost", "copy found"])
def test_another_email_with_the_same_message_id_is_left_alone(app, found):
    for i in (A, B):  # which Gmail's search then finds too
        app.mail.stored[i].raw = app.mail._raw(i).replace(b"<20@example.com>", b"<10@example.com>")
    app.mail.lose_answers = found
    app.mail.api_failures = [None, NetworkError()]
    before = replace(app.mail.stored[B])
    assert app.clean(A).done == 1
    assert app.mail.stored[B] == before
    assert "TRASH" in app.mail.stored[A].labels
    assert [m.id for m in app.copies(A) if MARKER.encode() in m.raw] == ["c4"]


def test_labels_changed_while_the_app_was_closed_are_kept(app):
    close_at(app, 3)
    app.mail.stored[A].labels = {"Label_Family", "Label_New"}  # archived, read and filed
    app.restart()
    app.done()
    assert app.copies(A)[0].labels == {"Label_Family", "Label_New"}
    assert "TRASH" in app.mail.stored[A].labels


def test_a_step_does_nothing_if_the_email_has_moved_on(app):
    app.clean(A)
    row = app.runner.cleanings.row(1)
    row.state = "added"  # what an older copy of the app might still believe
    with pytest.raises(Moved):
        app.runner.cleanings.advance(row, "rejected")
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
    real, failed = app.runner.cleanings.advance, []

    def broken_once(row, state, **changes):
        if state == "added" and not failed:
            failed.append(True)
            raise RuntimeError("the disk is full")
        real(row, state, **changes)

    monkeypatch.setattr(app.runner.cleanings, "advance", broken_once)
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


@pytest.mark.parametrize("what", ["messages.trash", "messages.untrash", "messages.untrash, silently"])
def test_an_undo_that_is_refused_leaves_one_version(app, what):
    app.clean(A)
    [copy] = app.copies(A)
    real = app.mail._answer
    refused, _, silently = what.partition(", ")

    def answer(name, parts, params, request):
        if name == refused and parts[1] == (copy.id if refused == "messages.trash" else A):
            # Or Gmail says that it did it, but it didn't:
            return real("messages.get", parts, params, request) if silently else Response(400)
        return real(name, parts, params, request)

    app.mail._answer = answer
    app.runner.undo(run_id=1)
    assert app.done().failed == 1
    app.check_one_of_each()
    assert app.states() == {A: "cleaned"}


@pytest.mark.parametrize("refused", ["messages.modify", "messages.trash"])
def test_a_refused_undo_keeps_the_original_if_the_copy_was_deleted_meanwhile(app, refused):
    app.clean(A)
    [copy] = app.copies(A)
    copy.labels = {"Label_Family"}  # filed since, so the original needs its labels changed
    real = app.mail._answer

    def answer(name, parts, params, request):
        if name == refused and "TRASH" not in copy.labels:
            copy.labels = copy.labels | {"TRASH"}  # by the person, just before
            return Response(400)
        return real(name, parts, params, request)

    app.mail._answer = answer
    app.runner.undo(run_id=1)
    app.done()
    assert "TRASH" not in app.mail.stored[A].labels
    assert app.states() == {A: "cleaned" if refused == "messages.modify" else "undone"}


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


def other_divider(copy):
    copy.raw = copy.raw.replace(b'boundary="B"', b'boundary="Q"', 1)


def other_encoding(copy):
    copy.raw = b"Content-Transfer-Encoding: base64\r\n" + copy.raw


def no_mime_version(copy):
    copy.raw = copy.raw.replace(b"MIME-Version: 1.0\r\n", b"", 1)


def other_line_endings(copy):
    copy.raw = copy.raw.replace(b"\r\n", b"\n")


def other_line_endings_after_the_header(copy):
    header, empty, body = copy.raw.partition(b"\r\n\r\n")
    copy.raw = header + empty + body.replace(b"\r\n", b"\n")


def no_last_line_ending(copy):
    assert copy.raw.endswith(b"\r\n")
    copy.raw = copy.raw.removesuffix(b"\r\n")


@pytest.mark.parametrize(
    "alter",
    [
        *(wrong_label, read_state, other_conversation, other_date, cut_short, other_header),
        *(other_divider, other_encoding, no_mime_version, other_line_endings),
        *(other_line_endings_after_the_header, no_last_line_ending),
    ],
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


def test_the_header_that_gmail_adds_is_no_difference_even_with_other_line_endings(app, monkeypatch):
    """Gmail stores the rest exactly as it was added. Found with the test account."""
    real = app.runner.copies.build

    def build(*args):
        built = real(*args)
        return replace(built, raw=built.raw.replace(b"\r\n", b"\n"))

    monkeypatch.setattr(app.runner.copies, "build", build)

    def received(copy):
        copy.raw = b"Received: from 1\r\n\tby gmailapi.google.com\r\n" + copy.raw

    app.mail.alter_copy = received
    assert app.clean(A).done == 1


def test_another_letter_that_is_not_encoded_is_a_difference(app):
    """Python's email library makes all of them look the same."""
    header = app.mail.headers(app.mail.messages[1])["HEADER"]
    header = header.replace(b"Subject: Message 1", b"Subject: M\xfcller")
    app.mail.contents[1] = {"HEADER": header}

    def other_letter(copy):
        assert b"M\xfcller" in copy.raw
        copy.raw = copy.raw.replace(b"M\xfcller", b"M\xe9ller")

    app.mail.alter_copy = other_letter
    assert app.clean(A).failed == 1
    assert app.rows(A)[0].problem == "check"
    app.mail.alter_copy = lambda copy: None
    assert app.clean(A).done == 1


@pytest.mark.parametrize(
    ("change", "asked_again"),
    [
        (lambda answer: b"", True),
        (lambda answer: b"{}", True),
        *(
            (lambda answer, key=key: json.dumps({k: v for k, v in answer.items() if k != key}).encode(), True)
            for key in ("raw", "internalDate", "threadId")
        ),
        (lambda answer: json.dumps(answer | {"raw": ""}).encode(), False),
        (lambda answer: json.dumps(answer | {"labelIds": []}).encode(), False),
    ],
    ids=["no body", "empty", "no raw", "no date", "no conversation", "blank", "no labels"],
)
def test_an_incomplete_answer_to_the_check_never_passes_for_a_match(app, change, asked_again):
    real, spoiled = app.mail._answer, []

    def answer(name, parts, params, request):
        response = real(name, parts, params, request)
        if name == "messages.get" and params.get("format") == "raw" and not spoiled:
            spoiled.append(True)
            assert A in app.mail.outside_trash()
            return Response(200, change(json.loads(response.body)))
        return response

    app.mail._answer = answer
    ended = app.clean(A)
    assert (ended.done, ended.failed) == ((1, 0) if asked_again else (0, 1))
    app.check_one_of_each()


def misplace(app, times: int) -> None:
    """Gmail puts the next copies in other conversations, as it once did on the test account."""
    left = [other_conversation] * times
    app.mail.alter_copy = lambda copy: left.pop()(copy) if left else None


def test_a_copy_in_the_wrong_conversation_is_added_once_more(app):
    misplace(app, 1)
    ended = app.clean(A)
    assert (ended.done, ended.failed) == (1, 0)
    app.check_one_of_each()
    assert app.gmail.usage.total == 130 + 2 * 5 + 25 + 60 + 4 * 20  # another copy, and the first one to Trash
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


def test_an_email_without_a_date_header_is_a_failure(app):
    header = app.mail.headers(app.mail.messages[1])["HEADER"]
    app.mail.contents[1] = {"HEADER": re.sub(rb"Date: .*\r\n", b"", header)}
    app.clean(A)
    assert app.rows(A)[0].problem == "date"
    assert app.copies(A) == [] and A in app.mail.outside_trash()


@pytest.mark.parametrize(
    ("header", "same"),
    [
        ("Sat, 14 Jul 2012 09:29:58 -0700", True),
        (None, False),
        ("", False),
        ("Sa, 14 Juli 2012 09:29:58 -0700", False),
        ("14/07/2012", False),
        ("Sat, 14 Jul 2012 09:29:58 +9999", False),
        ("Sat, 14 Jul 0000 09:29:58 -0700", False),
        ("Sat, 14 Jul 99999 09:29:58 -0700", False),
    ],
)
def test_a_date_that_cannot_be_read_is_not_the_same(header, same):
    assert copies.same_date(header, datetime(2012, 7, 14, 16, 29, 58, tzinfo=UTC)) == same


@pytest.mark.parametrize(("more", "done"), [(104, 4), (105, 1)])
def test_emails_with_more_in_them_than_gmail_describes_are_left_alone(app, more, done):
    with Session(app.engine) as session:  # these emails add up to 4 bytes too many, and 100 are allowed
        larger = update(Message).where(Message.id.in_([A, B, C])).values(size=Message.size + more)
        session.execute(larger)
        session.commit()
    ended = app.clean(A, B, C, D)
    assert (ended.ended, ended.done, ended.skipped) == ("finished", done, 4 - done)
    if ended.skipped:
        assert [row.problem for row in app.rows(A, B, C)] == ["damaged"] * 3
    app.check_one_of_each()


def test_an_email_unlike_the_index_is_a_failure(app):
    other = app.mail.messages[2].attachments
    app.mail.messages[1] = replace(app.mail.messages[1], attachments=other)
    app.clean(A)
    assert app.rows(A)[0].problem == "changed"
    assert names(app) == ["GET /messages/10"]


def test_another_email_with_the_same_files_is_not_taken_for_the_one_in_the_index(app):
    """As after Gmail has numbered the folder again."""
    app.mail.messages[1] = replace(app.mail.messages[1], id="999", subject="Another")
    app.clean(A)
    assert app.rows(A)[0].problem == "changed"
    assert names(app) == ["GET /messages/10"]


def test_emails_that_leave_the_list_during_a_run_keep_their_marks(app):
    """As when a scan has to start the list again, and is cut off."""
    check, done = app.mail.on_request, []

    def lose_the_list(name, request):
        check(name, request)
        if name == "messages.trash":
            with Session(app.engine) as session:
                session.execute(delete_rows(Message))
                session.commit()

    app.mail.on_request = lose_the_list
    app.runner.on_change = lambda: app.runner.progress and done.append(app.runner.progress.done)
    ended = app.clean(A, B, C)
    assert (ended.ended, ended.done, ended.failed, max(done)) == ("finished", 1, 0, 1)
    with Session(app.engine) as session:
        assert set(session.scalars(select(Decision.message_id))) == {B, C}


@pytest.mark.parametrize("search", ["in:snoozed", "is:muted"])
def test_a_snoozed_or_muted_email_is_left_alone(app, search):
    app.mail.set_aside[search] = {app.mail.stored[A].thread_id}
    ended = app.clean(A, C)
    assert (ended.done, ended.failed, ended.skipped) == (1, 0, 1)
    [row] = app.rows(A)
    assert (row.status, row.problem) == ("skipped", "snoozed")
    assert app.copies(A) == [] and A in app.mail.outside_trash()

    app.mail.set_aside[search] = set()  # unsnoozed, and queued again at once
    assert app.clean(A).done == 1


def test_an_email_snoozed_while_the_app_was_closed_keeps_its_original(app):
    close_at(app, 3)
    app.mail.set_aside["in:snoozed"] = {app.mail.stored[A].thread_id}
    app.restart()
    assert app.done().skipped == 1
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
    monkeypatch.setattr(cleaner, "SET_ASIDE_FOR", 0)
    monkeypatch.setattr("gmail_attachment_cleaner.reader.PAUSE_HOURS", [0])
    app.mail.set_aside_failures = [None] * search + [failure]
    app.run(A)
    wait_for(lambda: not app.runner._thread.is_alive() or app.runner.ended)
    if isinstance(failure, ReaderClosed):
        app.restart()
        app.idle()
    app.check_one_of_each()
    assert not set(app.states().values()) & set(IN_PROGRESS)


@pytest.mark.parametrize("moment", ["in:snoozed", "messages.modify"])
@pytest.mark.parametrize("where", ["TRASH", "SPAM", None], ids=["in Trash", "in Spam", "for good"])
def test_a_copy_deleted_at_the_last_moment_keeps_the_original(app, monkeypatch, moment, where):
    monkeypatch.setattr(cleaner, "SET_ASIDE_FOR", 0)
    if moment == "in:snoozed":
        app.mail.stored[A].labels -= {"UNREAD"}  # so that nothing about the copy has to change
        monkeypatch.setattr(cleaner, "LATELY", 0)
    check = app.mail.on_request

    def person(name, request):
        if moment in (name, dict(request.params).get("q")):
            for copy in app.copies(A):
                if where:
                    copy.labels = {where}
                else:
                    del app.mail.stored[copy.id]
        check(name, request)

    app.mail.on_request = person
    assert app.clean(A).skipped == 1
    assert A in app.mail.outside_trash()


@pytest.mark.parametrize(
    ("what", "units"),  # which run out just before a version goes to Trash
    [("clean", 125), ("reject", 165), ("undo", 142), ("undo refused", 142), ("undo, taken out", 84)],
)
def test_the_last_steps_never_wait_for_the_limit(app, monkeypatch, what, units):
    """Otherwise the person could delete one version between the app's last look at it and the other going."""
    now, waited = [time.time()], []
    monkeypatch.setattr(app.gmail, "clock", lambda: now[0])
    monkeypatch.setattr(runner.time, "time", lambda: now[0])  # so that what it saw before a wait is too old

    def sleep(seconds):
        waited.append(len(app.mail.sent))
        now[0] += seconds

    monkeypatch.setattr(app.gmail, "sleep", sleep)
    if what == "reject":
        app.mail.alter_copy = cut_short
    if what.startswith("undo"):
        app.clean(A, B)
        if what == "undo, taken out":
            take_out_and_file(app, A)
            take_out_and_file(app, B)
        now[0] += 100
        app.gmail.usage.record(25, 0, 0, now[0])  # for the email before
        app.mail.sent.clear()
    if what == "undo refused":
        [copy] = app.copies(A)
        app.mail._answer = refusing(app, "messages.trash", copy.id)
    monkeypatch.setattr("gmail_attachment_cleaner.gmail.UNITS_PER_MINUTE", units)
    if what.startswith("undo"):
        app.runner.undo(run_id=1)
        app.done()
    else:
        app.clean(A, B)
    sent = names(app)
    changes = {n for n, name in enumerate(sent) if name.endswith(("/modify", "/trash"))}
    assert len([name for name in sent if name.endswith("/trash")]) == (3 if what == "undo refused" else 2)
    assert waited and not set(waited) & changes


def test_a_copy_deleted_during_a_short_wait_keeps_the_original(app, monkeypatch):
    """The app has just looked at the copy, but that was before it waited."""
    app.mail.stored[A].labels -= {"UNREAD"}  # so that nothing about the copy has to change
    wait_for_room = app.gmail.wait_for_room

    def waited(units):
        copies_there = app.copies(A)
        if units != cleaner.TRASH_ORIGINAL or not copies_there:
            return wait_for_room(units)
        delete(app, copies_there[0].id)
        return True

    monkeypatch.setattr(app.gmail, "wait_for_room", waited)
    assert app.clean(A).skipped == 1
    assert A in app.mail.outside_trash()


def refusing(app, name, message_id):
    """Gmail's answers, but refusing this request about this email."""
    real = app.mail._answer

    def answer(asked, parts, params, request):
        if asked == name and parts[1] == message_id:
            return Response(400)
        return real(asked, parts, params, request)

    return answer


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
    monkeypatch.setattr(cleaner, "SET_ASIDE_FOR", 0)
    app.mail.set_aside_failures = [Response(400)]
    app.runner.undo(run_id=1)
    ended = app.done()
    assert (ended.ended, ended.done, ended.failed) == ("finished", 1, 1)


def test_an_email_that_became_a_draft_is_skipped(app):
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
    assert (ended.ended, ended.done, ended.failed, ended.skipped) == ("finished", 1, 0, 3)


def test_history_tells_what_was_skipped_from_what_failed(app):
    app.mail.stored[A].labels.add("DRAFT")
    app.clean(A, B)
    app.mail.alter_copy = cut_short
    app.clean(C)
    second, first = history.runs(app.engine)
    assert (first.cleaned, first.failed, first.skipped) == (1, 0, 1)
    assert (second.cleaned, second.failed, second.skipped) == (0, 1, 0)
    [skipped, _] = history.emails(app.engine, first.id, 0).emails  # listed first
    assert (skipped.state, skipped.reason, skipped.size) == ("skipped", "draft", 0)


# Carrying on with a run that closing the app cut short


def cut_short_by_closing(app, *ids: str) -> None:
    """The app closes once the first email is cleaned, and opens again."""
    app.mail.api_failures = [None] * 4 + [ReaderClosed()]
    app.run(*ids)
    wait_for(lambda: not app.runner._thread.is_alive())
    app.restart()
    app.done()


def test_the_person_is_asked_to_carry_on_with_a_run_that_closing_the_app_cut_short(app):
    cut_short_by_closing(app, A, B, C)
    left = app.queue()
    assert left and app.runner.carry_on.ask
    assert app.runner.carry_on.emails == len(left)
    app.marks.mark([D], "remove")  # since, so it wasn't confirmed
    time.sleep(0.1)
    assert app.runner.progress is None  # nothing starts by itself

    app.restart()  # still asked after another restart
    app.idle()
    assert app.runner.carry_on.ask and app.runner.progress is None
    app.runner.carry_on_now()
    assert app.done().done == len(left)
    assert app.runner.carry_on is None
    assert app.queue() == [D]
    app.restart()
    app.idle()
    assert app.runner.carry_on is None


def test_the_person_is_not_asked_again_once_they_said_no(app):
    cut_short_by_closing(app, A, B, C)
    left = app.queue()
    app.runner.dont_carry_on()
    app.restart()
    app.idle()
    assert app.runner.carry_on is None
    assert app.queue() == left


def test_nothing_is_asked_if_the_app_closed_during_the_last_email(app):
    close_at(app, 2)
    app.restart()
    assert app.done().ended == "interrupted"
    assert app.runner.carry_on is None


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
    monkeypatch.setattr(runner, "BACKOFF", (1,))
    monkeypatch.setattr("gmail_attachment_cleaner.plan.SECONDS_EACH", 0.1)
    app.mail.api_failures = [NetworkError()]
    app.clean(A, B, C, D)
    assert app.runner._waited >= 1
    assert max(times) <= 1  # the first email took over a second, and three were left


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


@pytest.mark.parametrize("where", ["TRASH", "SPAM", None], ids=["in Trash", "in Spam", "for good"])
def test_undo_uses_the_recorded_labels_if_the_copy_is_gone(app, where):
    app.may_go = {A}
    app.clean(A)
    [copy] = app.copies(A)
    if where:
        copy.labels = {where}
    else:
        del app.mail.stored[copy.id]
    app.runner.undo(cleaned_id=1)
    assert app.done().done == 1
    assert app.mail.stored[A].labels == app.before[A][0]
    assert app.copies(A) == []


FILED = {"INBOX", "STARRED", "Label_Taxes"}


def take_out_and_file(app, original=A):
    """What the person does in Gmail with the original of a cleaned email."""
    app.mail.send(app.gmail_request("POST", f"/messages/{original}/untrash"))
    app.mail.stored[original].labels = set(FILED)


@pytest.mark.parametrize("step", [None, 0, 1, 2])
@pytest.mark.parametrize("deleted", [False, True], ids=["copy there", "copy deleted"])
def test_undo_leaves_an_original_as_it_is_if_the_person_took_it_out_of_trash(app, step, deleted):
    app.clean(A)
    take_out_and_file(app)
    if deleted:
        delete(app, app.copies(A)[0].id)
    app.mail.api_failures = [] if step is None else [None] * step + [ReaderClosed()]
    app.runner.undo(cleaned_id=1)
    wait_for(lambda: not app.runner._thread.is_alive() or app.runner.ended)
    if not app.runner._thread.is_alive():
        app.restart()
        app.idle()
        if app.states() == {A: "cleaned"}:  # it was cut off before it began
            app.runner.undo(cleaned_id=1)
            app.done()
    assert app.mail.stored[A].labels == FILED
    assert app.copies(A) == [] and app.states() == {A: "undone"}


def test_undo_restores_an_original_that_went_back_to_trash_while_the_app_was_closed(app):
    app.clean(A)
    take_out_and_file(app)
    app.mail.api_failures = [None, ReaderClosed()]
    app.runner.undo(cleaned_id=1)
    wait_for(lambda: not app.runner._thread.is_alive())
    delete(app, A)
    app.restart()
    app.idle()
    assert app.states() == {A: "undone"}
    app.check_one_of_each()


def test_an_undo_ends_even_if_something_keeps_moving_the_original_to_trash(app):
    """Another program does it each time, some moments after the app has restored the original."""
    app.may_go = {A}
    app.clean(A)
    app.mail.sent.clear()
    names = []

    def on_request(name, request):
        if len(names) == 50:
            raise ReaderClosed()  # so that an undo without an end can't hold up the tests
        looks = name == "messages.get" and request.url.endswith(f"/{A}")
        if looks and names and names[-1] not in ("messages.untrash", "messages.modify"):
            app.mail.stored[A].labels |= {"TRASH"}
        names.append(name)

    app.mail.on_request = on_request
    app.runner.undo(cleaned_id=1)
    wait_for(lambda: not app.runner._thread.is_alive() or app.runner.ended)
    assert app.states() == {A: "undone"} and len(names) < 20
    assert names.count("messages.trash") == 1
    assert A in app.mail.outside_trash()


def test_an_undo_of_an_original_taken_out_of_trash_that_is_refused_leaves_both(app):
    app.clean(A)
    take_out_and_file(app)
    app.mail._answer = refusing(app, "messages.trash", app.copies(A)[0].id)
    app.runner.undo(cleaned_id=1)
    assert app.done().failed == 1
    assert app.mail.stored[A].labels == FILED and len(app.copies(A)) == 1
    assert app.states() == {A: "cleaned"}
    app.runner._look_in_trash()
    assert app.states() == {A: "restored"}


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


def test_emptying_trash_straight_after_cleaning_counts_as_freed(app, monkeypatch):
    monkeypatch.setattr(cleaner, "NOT_YET", timedelta(hours=1))
    app.clean(A)
    app.mail.empty_trash()
    app.runner._look_in_trash()
    assert app.states() == {A: "freed"}


def test_an_original_missing_from_the_list_of_trash_can_still_be_put_back(app, monkeypatch):
    app.clean(A, B)
    monkeypatch.setattr(app.gmail, "trashed", set)  # as if Gmail listed only part of Trash
    app.runner._look_in_trash()
    assert app.states() == {A: "cleaned", B: "cleaned"}


def test_an_email_can_be_put_back_after_a_scan_found_nothing(app):
    app.clean(A)
    there, app.mail.messages = app.mail.messages, {}
    app.scanner.start()
    wait_for(lambda: not app.scanner.running)
    assert app.rows(B) == []
    app.mail.messages = there
    app.runner.undo(cleaned_id=1)
    assert app.done().done == 1
    app.check_one_of_each()


def test_an_original_only_just_trashed_is_not_taken_for_restored(app, monkeypatch):
    monkeypatch.setattr(cleaner, "NOT_YET", timedelta(hours=1))
    app.clean(A)
    app.mail.stored[A].labels.remove("TRASH")  # as if Gmail doesn't show it there yet
    app.runner._look_in_trash()
    assert app.states() == {A: "cleaned"}
    with Session(app.engine) as session:
        session.execute(update(Cleaned).values(cleaned_at=datetime.now(UTC) - timedelta(hours=2)))
        session.commit()
    app.runner._look_in_trash()
    assert app.states() == {A: "restored"}
