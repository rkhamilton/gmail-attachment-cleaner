"""What is kept to improve the app from, and the report made from it."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from gmail_attachment_cleaner.database import (
    Attachment,
    Cleaned,
    FileFacts,
    Message,
    PushBack,
    Run,
    Transfer,
)
from gmail_attachment_cleaner.gmail import Gmail, LimitReached, Response
from gmail_attachment_cleaner.google import NetworkError
from gmail_attachment_cleaner.imap import Section, Throttled
from gmail_attachment_cleaner.options import DownsizeSettings
from gmail_attachment_cleaner.reader import GmailReader, PauseFile, Priority
from gmail_attachment_cleaner.records import Records, note_downsized, note_files, note_picture
from gmail_attachment_cleaner.report import report
from gmail_attachment_cleaner.scan import add_messages

from .fakes import FakeGmail, message
from .pictures import photo
from .videos import video


def rows(engine, table):
    with Session(engine) as session:
        return list(session.scalars(select(table)))


def attachment(session: Session, message_id: str, part: str = "2") -> Attachment:
    return session.scalar(
        select(Attachment).where(Attachment.message_id == message_id, Attachment.part == part)
    )


# Google's limits


def test_transfers_add_up_by_way_and_purpose(engine):
    records = Records(engine)
    records.transferred("imap", "list", 100)
    records.transferred("imap", "list", 50)
    records.transferred("api", "cleaning", 7, 30)
    found = {(t.way, t.purpose): (t.received, t.sent) for t in rows(engine, Transfer)}
    # Two rows if ten minutes ended meanwhile, so compare the totals.
    assert found.keys() == {("imap", "list"), ("api", "cleaning")}
    assert sum(t.received for t in rows(engine, Transfer)) == 157
    assert sum(t.sent for t in rows(engine, Transfer)) == 30


def test_a_count_that_cant_be_saved_is_saved_with_the_next(engine, monkeypatch):
    records = Records(engine)
    save = records._save

    def locked(session):
        raise OperationalError("", {}, Exception("database is locked"))

    monkeypatch.setattr(records, "_save", locked)
    records.transferred("imap", "list", 100)
    monkeypatch.setattr(records, "_save", save)
    records.transferred("imap", "list", 50)
    assert sum(t.received for t in rows(engine, Transfer)) == 150


def test_the_reader_says_what_each_download_was_for(engine, tmp_path):
    gmail = FakeGmail([message(1)])
    gmail.contents = {1: {"1": b"x" * 500}}
    reader = GmailReader(gmail.open, PauseFile(tmp_path / "pause.json"), records=Records(engine))
    for priority in (Priority.WINDOW, Priority.WARM_UP, Priority.ASKED, Priority.RUN):
        reader.call(priority, lambda m: m.parts([1], [Section("1")]))
    reader.close()
    found = {}
    for t in rows(engine, Transfer):
        found[t.purpose] = found.get(t.purpose, 0) + t.received
    assert found == {"list": 1000, "previews": 500, "cleaning": 500}


def test_a_throttled_reply_is_kept_with_what_was_used_before_it(engine, tmp_path):
    gmail = FakeGmail([message(1)])
    gmail.contents = {1: {"1": b"x" * 500}}
    reader = GmailReader(gmail.open, PauseFile(tmp_path / "pause.json"), records=Records(engine))
    reader.call(Priority.WINDOW, lambda m: m.parts([1], [Section("1")]))

    def cut_short(mailbox):
        mailbox.received += 70
        raise Throttled("[THROTTLED] slow down")

    with pytest.raises(Throttled):
        reader.call(Priority.WINDOW, cut_short)
    reader.close()
    [pushed] = rows(engine, PushBack)
    assert (pushed.way, pushed.answer) == ("imap", "[THROTTLED] slow down")
    assert pushed.until > pushed.at
    assert json.loads(pushed.used) == {"hour": {"imap": [570, 0]}, "day": {"imap": [570, 0]}}


def test_the_api_is_counted_even_when_no_answer_comes(engine, tmp_path):
    answers = [Response(200, b'{"id": "a"}'), NetworkError(), Response(429, b"{}")]

    def send(request):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    gmail = Gmail(send, lambda: "token", tmp_path, sleep=lambda s: None, records=Records(engine))
    gmail.insert(b"x" * 400, [], "t")
    sent = sum(t.sent for t in rows(engine, Transfer))
    assert sent > 400
    with pytest.raises(NetworkError):
        gmail.insert(b"x" * 400, [], "t")
    assert sum(t.sent for t in rows(engine, Transfer)) == pytest.approx(2 * sent, abs=10)
    with pytest.raises(LimitReached):
        gmail.trash("a")
    [pushed] = rows(engine, PushBack)
    assert (pushed.way, pushed.units) == ("api", 70)
    assert pushed.answer.startswith("429")
    assert json.loads(pushed.used)["hour"]["api"][0] == len(b'{"id": "a"}') + 2


# Files


def test_a_picture_read_whole_replaces_what_its_start_said_but_not_the_reverse(engine):
    add_messages(engine, [message(1)])
    start = photo(800, 600)[:2000]
    whole = photo(800, 600) + b"MotionPhoto_Data"
    with Session(engine) as session:
        for data, is_whole in ((start, False), (whole, True), (start, False)):
            note_picture(session, attachment(session, "10"), data, is_whole)
        session.commit()
    [facts] = rows(engine, FileFacts)
    assert (facts.format, facts.width, facts.height) == ("JPEG", 800, 600)
    assert json.loads(facts.holds) == ["exif", "video"]


def test_what_is_known_of_a_picture_outlives_its_email(engine):
    add_messages(engine, [message(1, attachments=2)])
    with Session(engine) as session:
        note_picture(session, attachment(session, "10"), photo(800, 600), whole=True)
        note_files(session, "10")
        session.execute(delete(Message))
        session.commit()
    first, second = rows(engine, FileFacts)
    assert (first.format, second.format) == ("JPEG", None)
    assert (second.name, second.content_type, second.size) == ("file1.jpg", "image/jpeg", 500)


# The report

SECRET = ["Zebra", "zebra@secret.example", "Divorce", "tattoo", "x-secret"]


@pytest.fixture
def used(engine):
    """Three emails in one conversation: the first cleaned, the second repeating its file."""
    files = [("tattoo.jpg", "image/jpeg", 5_700_000)]
    other = [("tattoo.png", "application/octet-stream", 570_000), ("a", "x-secret/thing", 57)]
    details = [
        message(n, files=f, thread=1, subject="Divorce", sender=("Zebra", "zebra@secret.example"))
        for n, f in ((1, files), (2, files), (3, files + other))
    ]
    add_messages(engine, details)
    now = datetime.now(UTC)
    with Session(engine) as session:
        note_picture(session, attachment(session, "20"), photo(4032, 3024), whole=True)
        note_files(session, "10")
        run = Run(started_at=now - timedelta(minutes=3), finished_at=now, ended="finished", total=1)
        session.add(run)
        session.flush()
        email = session.get(Message, "10")
        session.add(
            Cleaned(
                run_id=run.id, state="cleaned", mark="m", message_id="10", thread_id=email.thread_id,
                labels="[]", date=email.date, sender_name=email.sender_name,
                sender_address=email.sender_address, subject=email.subject, size=1, copy_size=0, files="[]",
            )
        )  # fmt: skip
        session.execute(delete(Message).where(Message.id == "10"))
        session.commit()
    records = Records(engine)
    records.transferred("imap", "list", 3_000_000)
    records.pushed_back("imap", "[THROTTLED] zebra@secret.example", now + timedelta(hours=1))
    return engine


def section(text: str, title: str) -> list[list[str]]:
    lines = text[text.index(title) :].split("\n\n")[0].splitlines()[2:]
    return [[cell.strip() for cell in line.split("  ") if cell.strip()] for line in lines]


def test_the_report_answers_what_it_is_for(used):
    with Session(used) as session:
        text = report(session)
    assert section(text, "In the mailbox") == [
        ["picture, image/jpeg", "2", "15.6 MB"],
        ["picture, image/png", "1", "0.8 MB"],
        ["other, other", "1", "0.0 MB"],
    ]
    assert section(text, "Cleaned") == [["picture, image/jpeg", "1", "7.8 MB"]]
    assert section(text, "Pictures read: what they really are") == [["JPEG RGB, up to 16 MP", "1", "7.8 MB"]]
    # The cleaned email's file still counts as the first.
    assert section(text, "Repeats")[:2] == [
        ["the same conversation", "all", "2", "15.6 MB", "64.5%"],
        ["the same conversation", "in emails with nothing else", "1", "7.8 MB", "32.3%"],
    ]
    assert section(text, "Downloaded and uploaded")[0][1:] == ["imap", "list", "3.0 MB", "0.0 MB"]
    assert "3.0 MB down" in section(text, "Times Google")[0][-1]
    assert section(text, "Runs")[0][1:] == ["1", "1 cleaned", "3.0 min", "finished"]


def test_the_report_compares_smaller_pictures_with_what_was_expected(used):
    with Session(used) as session:
        for message_id, new_size, why, took in (("20", 400_000, None, 0.5), ("30", None, "damaged", 0.1)):
            settings = DownsizeSettings()
            note_downsized(session, message_id, "2", photo(800, 600), settings, new_size, why, took)
        text = report(session)
    # 2 MP at 80% is expected to be 310 KB. The picture left alone counts in the time only.
    assert section(text, "Pictures made smaller") == [
        ["2 MP, 80%", "1 of 2", "5.7 MB", "0.4 MB", "0.3 MB", "0.30 s"]
    ]
    assert section(text, "Pictures left alone") == [["damaged", "JPEG", "1"]]


def test_the_report_compares_smaller_videos_with_what_was_expected(engine):
    add_messages(engine, [message(1, files=[("a.mov", "video/quicktime", 5_000_000)])])
    with Session(engine) as session:
        note_downsized(session, "10", "2", video("640x360"), DownsizeSettings(), 1_000_000, None, 4)
        text = report(session)
    # At 1080p and Balanced it is expected to halve.
    assert section(text, "Videos made smaller") == [
        ["1080p, balanced, from avc1 360", "1 of 1", "5.0 MB", "1.0 MB", "2.5 MB", "4.00 s"]
    ]
    assert "none" in text[text.index("Pictures read") :].splitlines()[1]


def test_the_report_holds_nothing_personal(used):
    with Session(used) as session:
        text = report(session)
    assert not [word for word in SECRET if word.lower() in text.lower()]


def test_an_empty_account_has_a_report(engine):
    with Session(engine) as session:
        assert "none" in report(session)
