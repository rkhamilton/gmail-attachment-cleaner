import base64
import imaplib
import io
import os
import subprocess
import sys
import time
from dataclasses import replace

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from gmail_attachment_cleaner import files as files_module
from gmail_attachment_cleaner.content import Uncertain
from gmail_attachment_cleaner.database import Attachment, Message
from gmail_attachment_cleaner.files import Files, NotFound, clear_opened_files
from gmail_attachment_cleaner.reader import GmailReader, PauseFile
from gmail_attachment_cleaner.scan import add_messages

from .fakes import FakeGmail, message
from .pictures import photo

PDF = b"%PDF-1.4 a document"


def png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 30), "blue").save(out, "PNG")
    return out.getvalue()


def heic() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 30), "green").save(out, "HEIF")
    return out.getvalue()


class Setup:
    def __init__(self, engine, tmp_path):
        pictures = {"2": photo(800, 600, preview=False), "3": PDF, "4": heic()}
        details = message(
            1,
            files=[
                ("photo.jpg", "image/jpeg", len(pictures["2"])),
                ("report.pdf", "application/pdf", len(PDF)),
                ("IMG_1.HEIC", "image/heic", len(pictures["4"])),
            ],
        )
        add_messages(engine, [details])
        self.gmail = FakeGmail([details])
        self.gmail.contents = {
            1: {"1": b"Dear Pat,\r\n\r\nThe report.", **{p: base64.b64encode(d) for p, d in pictures.items()}}
        }
        self.opened = []
        self.previews = []
        self.files = Files(
            engine,
            GmailReader(self.gmail.open, PauseFile(tmp_path / "gmail-pause.json")),
            tmp_path / "account",
            on_preview=self.previews.extend,
            opener=self.opened.append,
            temporary=tmp_path / "temporary",
        )
        self.engine = engine
        with Session(engine) as session:
            self.ids = {a.name: a.id for a in session.scalars(select(Attachment))}


@pytest.fixture
def setup(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(files_module, "IN_USE", 0)  # tidying may touch files the test just made
    return Setup(engine, tmp_path)


def test_tidying_leaves_files_in_use(setup, monkeypatch):
    monkeypatch.setattr(files_module, "IN_USE", 600)
    path = setup.files.attachment(setup.ids["report.pdf"]).path
    (setup.files.folder / "10-3.0123abcd.part").write_bytes(b"half a download")
    with Session(setup.engine) as session:
        session.delete(session.get(Message, "10"))
        session.commit()
    setup.files.tidy()
    assert path.exists() and (setup.files.folder / "10-3.0123abcd.part").exists()


def test_a_file_asked_for_twice_at_once_is_downloaded_once(setup):
    import threading

    started = threading.Barrier(2)
    downloads = []

    def ask():
        started.wait(5)
        downloads.append(setup.files.attachment(setup.ids["report.pdf"]).path.read_bytes())

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert downloads == [PDF, PDF]
    assert len(setup.gmail.part_requests) == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="the mark macOS checks")
def test_a_file_opened_in_the_computer_s_app_is_marked_as_downloaded(setup):
    setup.files.open_in_app(setup.ids["report.pdf"])
    [opened] = setup.opened
    mark = subprocess.run(
        ["xattr", "-p", "com.apple.quarantine", str(opened)], capture_output=True, text=True
    )
    assert mark.stdout.startswith("0081;")


@pytest.mark.parametrize(
    ("name", "safe"),
    [
        ("CON.pdf", "_CON.pdf"),
        ("a/../b:c.txt", "b_c.txt"),
        ("", "file"),
        ("x" * 200 + ".jpg", "x" * 96 + ".jpg"),
    ],
)
def test_names_are_safe_on_every_system(name, safe):
    assert files_module.safe_name(name) == safe


def test_a_file_is_downloaded_once_and_kept(setup):
    download = setup.files.attachment(setup.ids["report.pdf"])
    assert download.path.read_bytes() == PDF
    assert (download.media_type, download.name) == ("application/pdf", "report.pdf")
    setup.files.attachment(setup.ids["report.pdf"])
    assert len(setup.gmail.part_requests) == 1


@pytest.mark.parametrize("stored", [b"", base64.b64encode(PDF) + b"\r\nSent from a mailing list"])
def test_a_file_that_may_not_be_read_right_is_not_kept(setup, stored):
    whole = setup.gmail.contents[1]["3"]
    setup.gmail.contents[1]["3"] = stored
    with pytest.raises(Uncertain):
        setup.files.original(setup.ids["report.pdf"])
    setup.gmail.contents[1]["3"] = whole
    assert setup.files.original(setup.ids["report.pdf"]).path.read_bytes() == PDF


def test_a_file_that_was_cut_short_is_not_kept(setup):
    setup.gmail.contents[1]["3"] = base64.b64encode(PDF + b"..")  # no padding, so what is left looks valid
    setup.gmail.cut_short = {"3"}
    with pytest.raises(Uncertain):
        setup.files.original(setup.ids["report.pdf"])
    setup.gmail.cut_short = set()
    assert setup.files.original(setup.ids["report.pdf"]).path.read_bytes() == PDF + b".."


def test_a_file_is_never_taken_from_another_email_that_has_its_number_now(setup):
    setup.gmail.messages[1] = replace(setup.gmail.messages[1], id="ff0")  # Gmail renumbered All Mail
    with pytest.raises(NotFound):
        setup.files.original(setup.ids["report.pdf"])
    assert not setup.files.folder.exists()  # nothing was kept


def test_a_file_kept_by_an_earlier_version_is_downloaded_again(setup):
    old = setup.files.folder / "10-3"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"decoded wrongly")
    assert setup.files.original(setup.ids["report.pdf"]).path.read_bytes() == PDF
    setup.files.tidy()
    assert not old.exists()
    assert (setup.files.folder / "10-3.checked").exists()


def test_a_picture_loaded_for_its_thumbnail_is_not_downloaded_again_to_open_it(setup):
    picture = setup.ids["photo.jpg"]
    setup.files.load_thumbnail(picture)
    assert setup.previews[-1].thumbnails[picture] == "ready"
    assert setup.files.thumbnail(picture).exists()
    setup.files.attachment(picture)
    assert len(setup.gmail.part_requests) == 1


def test_a_picture_that_cant_be_read_is_not_tried_again_by_itself(setup):
    setup.gmail.contents[1]["2"] = base64.b64encode(b"not a picture")
    setup.files.load_thumbnail(setup.ids["photo.jpg"])
    assert setup.previews[-1].thumbnails[setup.ids["photo.jpg"]] == "none"


def test_a_picture_whose_download_breaks_off_can_be_tried_again(setup, monkeypatch):
    def breaks_off(*_):
        raise imaplib.IMAP4.abort("connection lost")

    monkeypatch.setattr(setup.files.reader, "call", breaks_off)
    with pytest.raises(imaplib.IMAP4.abort):
        setup.files.load_thumbnail(setup.ids["photo.jpg"])
    assert setup.previews == []  # its state is as it was


def test_opening_a_picture_whole_makes_its_thumbnail(setup):
    setup.files.attachment(setup.ids["photo.jpg"])
    with Session(setup.engine) as session:
        assert session.get(Attachment, setup.ids["photo.jpg"]).thumbnail == "ready"
    assert setup.files.thumbnail(setup.ids["photo.jpg"]).exists()
    assert setup.previews and setup.previews[0].thumbnails[setup.ids["photo.jpg"]] == "ready"


def test_heic_is_shown_as_jpeg(setup):
    download = setup.files.attachment(setup.ids["IMG_1.HEIC"])
    assert (download.media_type, download.name) == ("image/jpeg", "IMG_1.jpg")
    assert Image.open(download.path).format == "JPEG"


def test_opening_in_the_computer_s_app_uses_a_copy_in_the_temporary_folder(setup, tmp_path):
    setup.files.open_in_app(setup.ids["report.pdf"])
    [opened] = setup.opened
    assert opened.parent.parent == tmp_path / "temporary"
    assert (opened.name, opened.read_bytes()) == ("report.pdf", PDF)


def test_opening_a_file_never_replaces_one_opened_before(setup):
    # It may be open with changes, or come from another account, where attachments have the same numbers.
    setup.files.open_in_app(setup.ids["report.pdf"])
    setup.opened[0].write_bytes(b"changed")
    setup.files.open_in_app(setup.ids["report.pdf"])
    assert setup.opened[0].read_bytes() == b"changed"
    assert setup.opened[1].read_bytes() == PDF


def test_opened_files_are_deleted_after_a_week_unless_the_person_changed_them(setup, tmp_path, monkeypatch):
    now, day = time.time(), 24 * 3600
    # Changed a day after opening, and only seconds after.
    for days_ago, changed_after in ((9, None), (9, day), (9, 5), (2, None)):
        when = now - days_ago * day
        monkeypatch.setattr(files_module.time, "time", lambda when=when: when)
        setup.files.open_in_app(setup.ids["report.pdf"])
        if changed_after:
            os.utime(setup.opened[-1], (when + changed_after,) * 2)
    monkeypatch.setattr(files_module.time, "time", lambda: now)
    clear_opened_files(tmp_path / "temporary")
    assert [file.exists() for file in setup.opened] == [False, True, True, True]


def test_whole_message_text_is_fetched_once(setup):
    assert setup.files.message_text("10") == "Dear Pat,\n\nThe report."
    setup.files.message_text("10")
    assert len(setup.gmail.part_requests) == 1


def test_the_text_is_never_taken_from_another_email_that_has_its_number_now(setup):
    setup.gmail.messages[1] = replace(setup.gmail.messages[1], id="ff0")  # Gmail renumbered All Mail
    with pytest.raises(NotFound):
        setup.files.message_text("10")
    assert not setup.files.folder.exists()  # nothing was kept


def test_missing_attachment_is_not_found(setup):
    with pytest.raises(NotFound):
        setup.files.attachment(9999)


def test_tidying_removes_files_of_emails_no_longer_in_the_index(setup):
    setup.files.attachment(setup.ids["report.pdf"])
    setup.files.attachment(setup.ids["photo.jpg"])
    thumbnail = setup.files.thumbnail(setup.ids["photo.jpg"])
    with Session(setup.engine) as session:
        session.delete(session.get(Message, "10"))
        session.commit()
    setup.files.tidy()
    assert not thumbnail.exists()
    assert list(setup.files.folder.iterdir()) == []


def test_tidying_keeps_the_caches_under_their_limits_least_recently_used_first(setup, monkeypatch):
    setup.files.attachment(setup.ids["photo.jpg"])
    old = setup.files.attachment(setup.ids["report.pdf"]).path
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    photo_file = setup.files.folder / "10-2.checked"
    monkeypatch.setattr(files_module, "FILES_LIMIT", photo_file.stat().st_size)
    setup.files.tidy()
    assert not old.exists() and photo_file.exists()


def test_files_unopened_for_a_week_are_removed(setup):
    path = setup.files.attachment(setup.ids["report.pdf"]).path
    week_ago = time.time() - 8 * 24 * 3600
    os.utime(path, (week_ago, week_ago))
    setup.files.tidy()
    assert not path.exists()


def test_a_thumbnail_removed_for_space_is_fetched_again_later(setup, monkeypatch):
    setup.files.attachment(setup.ids["photo.jpg"])
    monkeypatch.setattr(files_module, "THUMBNAILS_LIMIT", 0)
    setup.files.tidy()
    with Session(setup.engine) as session:
        assert session.get(Attachment, setup.ids["photo.jpg"]).thumbnail is None
