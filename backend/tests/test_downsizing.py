"""Runs that download emails whole: making pictures smaller, and saving files first."""

import errno
import hashlib
import io
import json
from base64 import encodebytes
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email import message_from_bytes
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from gmail_attachment_cleaner import copies, history, runner, saving
from gmail_attachment_cleaner.cleanings import IN_PROGRESS
from gmail_attachment_cleaner.copies import Failure
from gmail_attachment_cleaner.database import Cleaned, FileFacts, Run
from gmail_attachment_cleaner.gmail import LimitReached
from gmail_attachment_cleaner.google import NetworkError
from gmail_attachment_cleaner.options import DownsizeSettings, Options, Transfers
from gmail_attachment_cleaner.reader import ReaderClosed
from gmail_attachment_cleaner.rebuild import without_attachments
from gmail_attachment_cleaner.runner import CantRun
from gmail_attachment_cleaner.saving import DiskProblem
from gmail_attachment_cleaner.scan import add_messages

from .conftest import limit_a_day, wait_for
from .fakes import message
from .pictures import jpeg

PHOTO = jpeg(1200, 1000, quality=95, grainy=True)  # 1.1 MB, and about 470 KB at 1 megapixel
SMALL = jpeg(1000, 1000, quality=60, grainy=True)
PDF = b"%PDF-1.4 a contract"
SIZE = 3_000_000
ONE_MEGAPIXEL = DownsizeSettings(megapixels=1)
A, B, C, D = "10", "20", "30", "40"
MAILBOX = [
    message(
        1, size=SIZE, files=[("dog.jpg", "image/jpeg", 2_000_000), ("a.pdf", "application/pdf", 500_000)]
    ),
    message(2, size=SIZE, files=[("cat.jpg", "image/jpeg", 1_900_000)], read=True, thread=1),
    message(3, size=SIZE, files=[("tidy.jpg", "image/jpeg", 1_800_000)]),
    message(4, size=SIZE, files=[("torn.jpg", "image/jpeg", 1_700_000)]),
]


def stored(data: bytes) -> bytes:
    return encodebytes(data).replace(b"\n", b"\r\n").strip()


CONTENTS = {
    1: {"2": stored(PHOTO), "3": stored(PDF)},
    2: {"2": stored(PHOTO)},
    3: {"2": stored(SMALL)},
    4: {"2": stored(PHOTO[:5000])},
}


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "Saved"
    folder.mkdir()
    return folder


@pytest.fixture
def app(start_app):
    app = start_app(MAILBOX, CONTENTS)
    app.marks.last_downsize.set(ONE_MEGAPIXEL)
    return app


@pytest.fixture
def saving_app(app, folder):
    app.marks.options.set(Options(save=True, folder=str(folder)))
    return app


def files_in(copy) -> dict[str, bytes]:
    return {
        part.get_filename(): part.get_payload(decode=True)
        for part in message_from_bytes(copy.raw).walk()
        if part.get_filename()
    }


def pixels(data: bytes) -> int:
    width, height = Image.open(io.BytesIO(data)).size
    return width * height


def saved_files(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


# Downsizing


def test_a_photo_is_replaced_by_a_smaller_one_and_the_other_files_stay(app):
    ended = app.downsize(A)
    assert (ended.ended, ended.done) == ("finished", 1)
    app.check_one_of_each()
    assert "TRASH" in app.mail.stored[A].labels
    files = files_in(app.copies(A)[0])
    assert list(files) == ["dog.jpg", "a.pdf"]
    assert pixels(files["dog.jpg"]) == pytest.approx(1_000_000, rel=0.01)
    assert files["a.pdf"] == PDF


def test_each_email_is_downsized_with_its_own_settings(app):
    app.marks.mark([A], "downsize", ONE_MEGAPIXEL)
    app.marks.mark([B], "downsize", DownsizeSettings(megapixels=2, quality=50))
    app.runner.run()
    assert app.done().done == 2
    assert pixels(files_in(app.copies(A)[0])["dog.jpg"]) == pytest.approx(1_000_000, rel=0.01)
    assert pixels(files_in(app.copies(B)[0])["cat.jpg"]) == 1200 * 1000  # it has fewer than 2 megapixels


def test_an_interrupted_email_is_finished_with_its_own_settings(app):
    """The copy that was added is checked against one built again, which must come out the same."""
    app.mail.lose_answers = True
    app.mail.api_failures = [None, None, ReaderClosed()]  # just after Gmail took the copy
    app.marks.mark([A], "downsize", ONE_MEGAPIXEL)
    app.runner.run()
    wait_for(lambda: not app.runner._thread.is_alive())
    app.marks.last_downsize.set(DownsizeSettings(megapixels=4, quality=90))
    app.restart()
    app.done()
    assert app.states() == {A: "cleaned"}
    app.check_one_of_each()


def test_a_smaller_copy_that_a_scan_finds_was_reviewed_already(app):
    app.downsize(A)
    copy = app.copies(A)[0].id
    add_messages(app.engine, [found_by_a_scan(app, copy)])
    assert app.rows(copy)[0].status == "keep"


def found_by_a_scan(app, copy: str):
    """The copy of the first email, as Gmail then shows it over IMAP."""
    about = message(99, size=1_500_000, files=[("dog.jpg", "image/jpeg", 600_000)], thread=1)
    about.id = copy
    app.mail.messages[99] = about
    app.mail.contents[99] = {
        "HEADER": MAILBOX_HEADER,
        "2": stored(PHOTO),
    }
    return about


MAILBOX_HEADER = (
    b"From: Pat <pat@example.com>\r\nSubject: Message 1\r\nDate: Thu, 02 Jan 2020 00:00:00 +0000\r\n"
    b"Message-ID: <10@example.com>\r\nMIME-Version: 1.0\r\n"
    b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n'
)


def test_emails_with_nothing_to_make_smaller_are_kept_and_say_why(app):
    ended = app.downsize(A, C, D)
    assert (ended.done, ended.failed, ended.small, ended.unshrinkable) == (1, 0, 1, 1)
    assert {C, D} <= set(app.mail.outside_trash())
    assert app.copies(C) == app.copies(D) == []
    assert {row.id: row.status for row in app.rows(C, D)} == {C: "keep", D: "keep"}
    past = history.emails(app.engine, 1, 0).emails
    assert {(e.subject, e.reason) for e in past if e.state == "kept"} == {
        ("Message 3", "small"),
        ("Message 4", "unshrinkable"),
    }
    [run] = history.runs(app.engine)
    assert (run.cleaned, run.kept, run.size) == (1, 2, ended.size)


def test_what_downsizing_did_is_kept_on_record(app):
    app.downsize(A, D)
    with Session(app.engine) as session:
        facts = {f.name: f for f in session.scalars(select(FileFacts))}
    copy = files_in(app.copies(A)[0])["dog.jpg"]
    assert (facts["dog.jpg"].new_size, facts["dog.jpg"].megapixels) == (len(copy), 1)
    assert (facts["torn.jpg"].new_size, facts["torn.jpg"].why) == (None, "damaged")
    [email] = [e for e in history.emails(app.engine, 1, 0).emails if e.state == "cleaned"]
    assert [(f.name, f.new_size) for f in email.files] == [("dog.jpg", len(copy))]


# Interruptions. The first email takes six requests and the second five: looking at it, downloading it,
# adding the copy, reading that back, marking it unread if the original is, and trashing the original.

STEPS = range(11)
DONE = pytest.mark.parametrize("done", [False, True], ids=["before", "after"])


def check_everything_saved(app, folder):
    """Every file taken out of an email is on the disk when its original goes to Trash."""
    lost = app.mail.on_request

    def look(name, request):
        lost(name, request)
        if name == "messages.trash" and f"/{A}/" in request.url:
            assert set(saved_files(folder).values()) == {PHOTO, PDF}

    app.mail.on_request = look


@pytest.mark.parametrize("step", STEPS)
@DONE
@pytest.mark.parametrize("action", ["downsize", "remove"])
def test_losing_the_connection_at_any_step(saving_app, folder, step, done, action):
    app = saving_app
    check_everything_saved(app, folder) if action == "remove" else None
    app.mail.lose_answers = done
    app.mail.api_failures = [None] * step + [NetworkError()]
    app.marks.mark([A, B], action)
    app.runner.run()
    ended = app.done()
    assert (ended.ended, ended.done, ended.failed) == ("finished", 2, 0)
    app.check_one_of_each()


@pytest.mark.parametrize("step", STEPS)
@DONE
@pytest.mark.parametrize("action", ["downsize", "remove"])
def test_the_app_closing_at_any_step(saving_app, folder, step, done, action):
    app = saving_app
    check_everything_saved(app, folder) if action == "remove" else None
    app.mail.lose_answers = done
    app.mail.api_failures = [None] * step + [ReaderClosed()]
    app.marks.mark([A, B], action)
    app.runner.run()
    wait_for(lambda: not app.runner._thread.is_alive())
    app.restart()
    assert app.done().ended == "interrupted"
    app.check_one_of_each()
    if app.queue():
        app.runner.run()
        app.done()
    app.check_one_of_each()
    assert set(app.states().values()) == {"cleaned"}


@pytest.mark.parametrize("step", range(2, 6))
def test_an_interruption_never_downloads_an_email_twice(app, step):
    app.mail.api_failures = [None] * step + [ReaderClosed()]
    app.marks.mark([A], "downsize")
    app.runner.run()
    wait_for(lambda: not app.runner._thread.is_alive())
    app.restart()
    app.done()
    if app.queue():
        app.runner.run()
        app.done()
    assert app.mail.whole == [A]
    assert list((app.folder / "cleaning").iterdir()) == []  # and nothing is left behind


# Runs that take more than a day


@pytest.fixture
def one_a_day(app, monkeypatch):
    """Room for one email a day."""
    limit_a_day(monkeypatch, downloads=6_500_000)
    ended = app.downsize(A, B)
    assert (ended.ended, ended.done, ended.left) == ("daily_limit", 1, 1)
    return app


def a_day_later(app, monkeypatch):
    limit_a_day(monkeypatch, downloads=80_000_000)


def pass_the_time(app):
    """As if the time to carry on came while the app was closed."""
    with Session(app.engine) as session:
        carry_on_at = datetime.now(UTC) - timedelta(minutes=1)
        session.execute(update(Run).where(Run.carry_on_at.is_not(None)).values(carry_on_at=carry_on_at))
        session.commit()


def test_a_run_says_when_the_rest_can_carry_on(one_a_day):
    carry_on = one_a_day.runner.carry_on
    assert (carry_on.emails, carry_on.ask) == (1, False)
    assert carry_on.at - datetime.now(UTC) == pytest.approx(timedelta(days=1), abs=timedelta(minutes=3))
    one_a_day.restart()
    assert one_a_day.runner.carry_on == carry_on
    one_a_day.check_one_of_each()


def refuse_once(app, monkeypatch, check: int, until: timedelta):
    """The day's allowance is used at this check of it, counted from 0, and there is room again later."""
    real, checks = app.gmail.check_allowance, []

    def refuse(download, upload):
        checks.append(upload)
        if len(checks) == check + 1:
            raise LimitReached(datetime.now(UTC) + until, "day")
        real(download, upload)

    monkeypatch.setattr(app.gmail, "check_allowance", refuse)


def test_a_copy_larger_than_expected_waits_until_it_fits(app, monkeypatch):
    refuse_once(app, monkeypatch, 1, timedelta(hours=2))  # its real size, though the expected one fits
    app.downsize(A)
    left = app.runner.carry_on.at - datetime.now(UTC)
    assert left == pytest.approx(timedelta(hours=2), abs=timedelta(minutes=1))


def test_runs_never_start_each_other_over_and_over(app, monkeypatch):
    refuse_once(app, monkeypatch, 1, timedelta(0))
    app.downsize(A)
    assert app.runner.carry_on.at - datetime.now(UTC) > timedelta(minutes=14)


def test_the_rest_carry_on_by_themselves(app, monkeypatch):
    monkeypatch.setattr(runner, "BETWEEN_RUNS", timedelta(0))
    refuse_once(app, monkeypatch, 2, timedelta(seconds=0.1))  # the first email is checked twice
    app.marks.mark([A, B], "downsize")
    app.runner.run()
    wait_for(lambda: set(app.states()) == {A, B} and app.runner.progress is None)
    assert [run.ended for run in history.runs(app.engine)] == ["finished", "daily_limit"]
    assert app.runner.carry_on is None
    app.check_one_of_each()


def test_choosing_other_limits_moves_the_time_to_carry_on(one_a_day):
    app = one_a_day
    planned = app.runner.carry_on.at
    app.marks.transfers.set(Transfers(percent=100))
    app.runner.limits_changed()
    sooner = app.runner.carry_on
    # There is room now, but runs still never follow each other at once.
    assert sooner.at - datetime.now(UTC) == pytest.approx(timedelta(minutes=15), abs=timedelta(minutes=1))
    app.restart()
    assert app.runner.carry_on == sooner and app.gmail.limits().percent == 100
    app.marks.transfers.set(Transfers())
    app.runner.limits_changed()
    assert app.runner.carry_on.at == pytest.approx(planned, abs=timedelta(minutes=1))


def test_choosing_other_limits_never_answers_whether_to_carry_on(one_a_day):
    pass_the_time(one_a_day)
    one_a_day.restart()
    asked = one_a_day.runner.carry_on
    one_a_day.marks.transfers.set(Transfers(percent=100))
    one_a_day.runner.limits_changed()
    assert asked.ask and one_a_day.runner.carry_on == asked


def test_a_run_shows_the_days_left_only_while_the_rest_do_not_fit_in_today(app, monkeypatch):
    limit_a_day(monkeypatch, downloads=13_000_000)  # room for two of these
    shown = []
    app.runner.on_change = lambda: (p := app.runner.progress) and shown.append((p.done, p.days_left))
    app.downsize(A, B)
    assert {days for _, days in shown} == {None}
    shown.clear()
    app.downsize(C, D)
    assert (0, 2) in shown  # today's room is used up, though these two would fit in a day of their own


def test_the_time_left_includes_waiting_for_each_hours_downloads(app, monkeypatch):
    monkeypatch.setattr("gmail_attachment_cleaner.plan.DOWNLOADS_PER_HOUR", 5_000_000)
    shown = []
    app.runner.on_change = lambda: (p := app.runner.progress) and shown.append(p.seconds_left)
    app.downsize(A, B)
    assert shown[0] > 1800  # almost 10 MB, at 5 an hour. The work itself takes seconds


def test_only_what_was_confirmed_carries_on(one_a_day, monkeypatch):
    app = one_a_day
    app.marks.mark([C], "remove")
    a_day_later(app, monkeypatch)
    app.runner.carry_on_now()
    assert app.done().done == 1
    assert app.queue() == [C]


def test_an_email_given_other_settings_since_waits_for_the_person_to_confirm_them(one_a_day):
    [left] = one_a_day.queue()
    one_a_day.marks.mark([left], "downsize", DownsizeSettings(megapixels=4))
    assert one_a_day.runner.carry_on is None
    assert one_a_day.queue() == [left]


def test_the_person_is_asked_if_the_time_passed_while_the_app_was_closed(one_a_day, monkeypatch):
    app = one_a_day
    a_day_later(app, monkeypatch)
    pass_the_time(app)
    sent = len(app.mail.sent)
    app.restart()
    app.idle()
    assert app.runner.carry_on.ask
    assert len(app.mail.sent) == sent
    app.runner.carry_on_now()
    assert app.done().done == 1
    assert app.runner.carry_on is None


def test_emails_not_carried_on_stay_in_the_queue(one_a_day):
    app = one_a_day
    left = app.queue()
    app.runner.dont_carry_on()
    app.restart()
    assert app.runner.carry_on is None
    assert app.queue() == left and len(left) == 1


def test_nothing_carries_on_once_the_queue_is_emptied(one_a_day):
    one_a_day.marks.mark(one_a_day.queue(), "keep")
    assert one_a_day.runner.carry_on is None


# Undoing an email that was cleaned twice


def test_the_latest_change_is_undone_first(app):
    app.downsize(A, B)
    copy = app.copies(A)[0].id
    add_messages(app.engine, [found_by_a_scan(app, copy)])
    app.clean(copy)
    second, first = history.runs(app.engine)
    assert (first.in_trash, first.can_undo, second.can_undo) == (2, 1, 1)
    app.runner.undo(run_id=1)
    ended = app.done()
    assert (ended.done, ended.failed, ended.skipped) == (1, 0, 1)
    with pytest.raises(CantRun):
        app.runner.undo(run_id=1)
    app.runner.undo(run_id=2)
    app.done()
    app.runner.undo(run_id=1)
    app.done()
    assert {A, B} <= set(app.mail.outside_trash())
    app.check_one_of_each()


# Saving files


def test_removed_files_are_saved(saving_app, folder):
    ended = saving_app.clean(A)
    assert (ended.ended, ended.done) == ("finished", 1)
    day = MAILBOX[0].date.astimezone().strftime("%Y-%m-%d")
    assert saved_files(folder) == {f"Pat/{day} dog.jpg": PHOTO, f"Pat/{day} a.pdf": PDF}
    assert history.emails(saving_app.engine, 1, 0).emails[0].saved


def test_a_forwarded_email_is_saved_whole_with_the_files_inside_it(start_app, folder):
    inner = b'Subject: Inner\r\nContent-Type: multipart/mixed; boundary="C"\r\n\r\n--C\r\n\r\nHi\r\n--C\r\n'
    inner += b"Content-Type: application/pdf\r\n\r\n" + PDF + b"\r\n--C--"
    email = message(1, size=0, files=[("", "message/rfc822", len(inner))])  # no larger than its parts
    email.attachments[0] = replace(email.attachments[0], encoding="7bit")
    app = start_app([email], {1: {"2": inner}})
    app.marks.options.set(Options(save=True, folder=str(folder)))
    assert app.clean(A).done == 1
    [(name, data)] = saved_files(folder).items()
    assert (Path(name).suffix, data) == (".eml", inner)


def test_the_rest_are_saved_too_when_they_carry_on_the_next_day(saving_app, folder, monkeypatch):
    app = saving_app
    limit_a_day(monkeypatch, downloads=6_500_000)
    app.clean(A, B)
    [left] = app.queue()
    app.restart()
    app.marks.options.set(Options())  # changed since, but not for the emails already confirmed
    a_day_later(app, monkeypatch)
    app.runner.carry_on_now()
    assert app.done().done == 1
    assert app.states() == {A: "cleaned", B: "cleaned"}
    kept = {A: "dog.jpg", B: "cat.jpg"}[left]
    # The two photos are the same, from the same person, so one file stands for both.
    assert PHOTO in saved_files(folder).values(), kept
    with Session(app.engine) as session:
        saved = session.scalars(select(Cleaned.saved)).all()
    assert all(Path(path).read_bytes() for each in saved for _, path, *_ in json.loads(each))


def test_a_file_encoded_in_several_pieces_is_saved_whole(start_app, folder):
    first, second = b"%PDF-1.4 a", b" contract."
    pieces = stored(first) + b"\r\n" + stored(second)
    assert pieces.count(b"==") == 2  # Python itself decodes this wrongly without an error
    app = start_app(MAILBOX, CONTENTS | {1: {"2": stored(PHOTO), "3": pieces}})
    app.marks.options.set(Options(save=True, folder=str(folder)))
    assert app.clean(A).done == 1
    assert sorted(saved_files(folder).values()) == sorted([PHOTO, first + second])


@pytest.mark.parametrize(
    ("encoding", "contents", "reason"),
    [
        ("base64", b"See attached:\r\n\r\n" + stored(PDF), "damaged"),
        ("base64", stored(PDF) + b"\r\n____\r\nTo leave the list, write to Pat", "damaged"),
        ("x-uuencode", b"begin 644 a.pdf\r\n#0V%T\r\n`\r\nend", "damaged"),
        ("quoted-printable", b"%PDF-1.4=\ra contract\r\nof sale", "damaged"),
        ("base64", b"", "unreadable"),
    ],
)
def test_a_file_that_may_not_be_read_right_is_neither_saved_nor_removed(
    start_app, folder, encoding, contents, reason
):
    email = message(1, size=SIZE, files=[("a.pdf", "application/pdf", 500_000)])
    email.attachments[0] = replace(email.attachments[0], encoding=encoding)
    app = start_app([email], {1: {"2": contents}})
    app.marks.options.set(Options(save=True, folder=str(folder)))
    assert app.clean(A).done == 0
    [row] = app.rows(A)
    assert row.problem == reason
    assert "TRASH" not in app.mail.stored[A].labels and not app.copies(A)
    assert saved_files(folder) == {}


def test_a_photo_with_other_text_inside_it_is_not_downsized(start_app):
    lines = stored(PHOTO).split(b"\r\n")
    damaged = b"\r\n".join([*lines[:500], b"junk", *lines[500:]])
    files = [("dog.jpg", "image/jpeg", 2_000_000), ("cat.jpg", "image/jpeg", 2_000_000)]
    app = start_app([message(1, size=4_000_000, files=files)], {1: {"2": damaged, "3": stored(PHOTO)}})
    app.marks.last_downsize.set(ONE_MEGAPIXEL)
    assert app.downsize(A).done == 1
    [copy] = app.copies(A)
    assert damaged in copy.raw
    assert pixels(files_in(copy)["cat.jpg"]) == pytest.approx(1_000_000, rel=0.01)


def test_an_email_that_was_cut_short_is_left_alone_until_all_of_it_arrives(app):
    app.mail.cut_short = {"whole"}
    assert app.downsize(A).failed == 1
    assert app.rows(A)[0].problem == "unreadable"
    assert "TRASH" not in app.mail.stored[A].labels and not app.copies(A)
    app.mail.cut_short = set()
    assert app.downsize(A).done == 1


def test_an_incomplete_download_kept_on_the_disk_is_replaced(app):
    kept = app.gmail.folder / "cleaning" / f"{A}.eml"
    kept.parent.mkdir(parents=True)
    kept.write_bytes(app.mail._raw(A)[:-4])
    assert app.downsize(A).done == 1
    assert app.mail.whole == [A]


def test_nothing_changes_in_gmail_if_the_copy_would_lose_something(app, monkeypatch):
    def forgetful(email, mark):
        built = without_attachments(email, mark)
        return replace(built, raw=built.raw.replace(b"Subject:", b"X-Subject:"))

    monkeypatch.setattr(copies, "without_attachments", forgetful)
    assert app.clean(A).failed == 1
    [row] = app.rows(A)
    assert row.problem == "check"
    assert "TRASH" not in app.mail.stored[A].labels and not app.copies(A)


def test_only_the_photos_that_change_are_saved_when_downsizing(saving_app, folder):
    saving_app.downsize(A)
    assert list(saved_files(folder).values()) == [PHOTO]


def before_the_original_goes(app, action):
    """Do something after the copy was checked, and just before the original goes to Trash."""
    lost, done = app.mail.on_request, []

    def look(name, request):
        lost(name, request)
        # Reading the copy back is the last request that comes before the look at the saved files.
        reading_back = name == "messages.get" and "/c" in request.url and ("format", "raw") in request.params
        if reading_back and not done:
            done.append(True)
            action()

    app.mail.on_request = look


@pytest.mark.parametrize("harm", [Path.unlink, lambda pdf: pdf.write_bytes(bytes(len(PDF)))])
def test_a_saved_file_lost_or_damaged_before_the_original_goes_is_saved_again(saving_app, folder, harm):
    before_the_original_goes(saving_app, lambda: harm(next(folder.rglob("*.pdf"))))
    assert saving_app.clean(A).done == 1
    assert {PHOTO, PDF} <= set(saved_files(folder).values())


def test_an_email_whose_files_an_older_version_saved_is_finished(saving_app, folder):
    app = saving_app
    app.mail.api_failures = [None] * 4 + [ReaderClosed()]  # its copy was checked
    app.run(A)
    wait_for(lambda: not app.runner._thread.is_alive())
    with Session(app.engine) as session:
        row = session.get(Cleaned, 1)
        assert row.state == "checked"
        row.saved = json.dumps([[part, path, size] for part, path, size, _ in json.loads(row.saved)])
        session.commit()
    app.restart()
    assert app.done().done == 1
    assert len(saved_files(folder)) == 2


def test_an_email_whose_files_cannot_be_saved_again_never_holds_up_the_others(
    saving_app, folder, monkeypatch
):
    app = saving_app
    real = app.runner.copies.originals

    def lost():
        next(folder.rglob("*.pdf")).unlink()

        def unreadable(job):
            raise Failure("unreadable")

        monkeypatch.setattr(app.runner.copies, "originals", unreadable)

    before_the_original_goes(app, lost)
    ended = app.clean(A)
    assert (ended.done, ended.failed) == (0, 1)
    assert A in app.mail.outside_trash()
    monkeypatch.setattr(app.runner.copies, "originals", real)
    assert app.clean(B).done == 1
    app.check_one_of_each()


def test_no_space_for_a_download_ends_the_run_and_says_so(app, monkeypatch):
    def full(path, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(copies, "write_private", full)
    ended = app.downsize(A)
    assert (ended.ended, ended.failed, ended.left) == ("no_room", 0, 1)


def test_a_run_remembers_where_its_files_were_saved(saving_app, folder):
    saving_app.clean(A)
    saving_app.marks.options.set(Options())
    saving_app.clean(B)
    assert [run.saved_in for run in history.runs(saving_app.engine)] == [None, str(folder)]


def test_the_original_stays_if_the_folder_goes_away(saving_app, folder):
    before_the_original_goes(saving_app, lambda: folder.rename(folder.with_name("Elsewhere")))
    ended = saving_app.clean(A, B)
    assert (ended.ended, ended.done, ended.failed, ended.left) == ("folder_gone", 0, 0, 2)
    assert {A, B} <= set(saving_app.mail.outside_trash())
    assert sorted(saving_app.queue()) == [A, B]
    saving_app.check_one_of_each()
    assert not folder.exists()  # it may be on a drive that isn't connected


def test_a_path_too_long_for_the_disk_leaves_the_email_as_it_was(saving_app, monkeypatch):
    def too_long(folder, name):
        raise FileNotFoundError(errno.ENOENT, "No such file or directory")  # what Windows says

    monkeypatch.setattr(saving, "_claim", too_long)
    assert saving_app.clean(A).ended == "folder_gone"
    assert A in saving_app.mail.outside_trash() and saving_app.copies(A) == []
    assert saving_app.queue() == [A]


def test_a_full_disk_ends_the_run_with_the_rest_queued(saving_app, monkeypatch):
    real, files = saving.save, []

    def full(*args):
        files.append(args)
        if len(files) > 2:
            raise DiskProblem("disk_full")
        return real(*args)

    monkeypatch.setattr(saving, "save", full)
    saving_app.clean(A, B)
    ended = saving_app.runner.ended
    assert (ended.ended, ended.failed) == ("disk_full", 0)
    assert ended.done + ended.left == 2 and ended.left == len(saving_app.queue()) >= 1
    saving_app.check_one_of_each()


def test_a_run_without_room_for_its_files_never_starts(saving_app, monkeypatch):
    usage = type("Usage", (), {"free": saving.SPARE + SIZE - 1})
    monkeypatch.setattr(saving.shutil, "disk_usage", lambda path: usage)
    saving_app.marks.mark([A], "remove")
    with pytest.raises(DiskProblem) as problem:
        saving_app.runner.run()
    assert problem.value.why == "disk_full"
    assert saving_app.runner.progress is None
    assert saving_app.marks.mark([A], "keep").marked == 1  # it isn't taken for running


def test_a_record_of_a_saved_file_says_where_it_is(saving_app, folder):
    saving_app.clean(B)
    row = saving_app.runner.cleanings.row(1)
    [[part, path, size, sha256]] = json.loads(row.saved)
    assert (part, Path(path).read_bytes(), size) == ("2", PHOTO, len(PHOTO))
    assert sha256 == hashlib.sha256(PHOTO).hexdigest()
    assert row.state not in IN_PROGRESS
