"""Saving emails' files to a folder on the computer."""

import errno
import os
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from gmail_attachment_cleaner import saving
from gmail_attachment_cleaner.options import Options
from gmail_attachment_cleaner.saving import DiskProblem, check_room, save

if sys.platform == "darwin":
    import fcntl

NOON = datetime(2019, 3, 14, 12, tzinfo=UTC)
on_a_mac = pytest.mark.skipif(sys.platform != "darwin", reason="only a Mac's drives must be told this")


@pytest.fixture
def options(tmp_path):
    return Options(save=True, folder=str(tmp_path))


def put(options, name="dog.jpg", data=b"dog", sender="Mom", sent=False) -> str:
    return str(save(options, sender, sent, NOON, name, data).relative_to(options.save_folder()))


def test_a_file_goes_in_its_senders_folder_with_the_date_first(options):
    assert put(options) == str(Path("Mom", "2019-03-14 dog.jpg"))
    saved = options.save_folder() / "Mom" / "2019-03-14 dog.jpg"
    assert saved.read_bytes() == b"dog"
    assert saved.stat().st_mtime == NOON.timestamp()


def test_files_the_person_sent_go_together(options):
    assert put(options, sender="Me Myself", sent=True) == str(Path("Sent by me", "2019-03-14 dog.jpg"))


@pytest.mark.parametrize(
    ("sender", "folder"),
    [("../../etc", ".._.._etc"), ("A/C Repairs", "A_C Repairs"), ("", "Unknown sender"), ("CON", "_CON")],
)
def test_no_sender_can_choose_another_folder(options, sender, folder):
    path = Path(put(options, sender=sender))
    assert len(path.parts) == 2
    assert path.parts[0].strip("._") == folder.strip("._")


def test_another_file_of_the_same_name_is_numbered_and_never_replaced(options):
    names = [put(options, data=data) for data in (b"one", b"two", b"three")]
    assert [Path(name).name for name in names] == [
        "2019-03-14 dog.jpg",
        "2019-03-14 dog (2).jpg",
        "2019-03-14 dog (3).jpg",
    ]
    assert (options.save_folder() / names[0]).read_bytes() == b"one"


def test_names_that_a_disk_may_take_for_the_same_never_replace_each_other(options):
    # Capitals, and an accent stored with its letter or apart from it.
    names = ["Résumé.pdf", "résumé.pdf", "Re\u0301sume\u0301.pdf"]
    saved = [put(options, name=name, data=name.encode()) for name in names]
    for path, name in zip(saved, names, strict=True):
        assert (options.save_folder() / path).read_bytes() == name.encode()
    assert len(list((options.save_folder() / "Mom").iterdir())) == 3


def test_the_same_file_is_saved_once_for_a_sender(options):
    assert put(options) == put(options, name="dog again.jpg")
    assert put(options, sender="Dad") != put(options)


def test_a_folder_that_went_away_is_not_made_again(tmp_path):
    gone = Options(folder=str(tmp_path / "Drive"))
    for attempt in (lambda: put(gone), lambda: check_room(gone, 1)):
        with pytest.raises(DiskProblem) as problem:
            attempt()
        assert problem.value.why == "folder_gone"
    assert not (tmp_path / "Drive").exists()


def test_a_disk_that_fills_up_leaves_nothing_behind(options, monkeypatch):
    def full(descriptor):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(saving, "_flush", full)
    with pytest.raises(DiskProblem) as problem:
        put(options)
    assert problem.value.why == "disk_full"
    assert [p for p in options.save_folder().rglob("*") if p.is_file()] == []


@pytest.mark.skipif(sys.platform == "win32", reason="Windows can't be told to keep a folder's names")
@pytest.mark.parametrize(("error", "saved"), [(errno.EINVAL, True), (errno.EIO, False)])
def test_a_file_whose_name_the_drive_failed_to_keep_is_not_taken_for_saved(
    options, monkeypatch, error, saved
):
    real = saving._flush

    def flush(descriptor):
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError(error, os.strerror(error))
        real(descriptor)

    monkeypatch.setattr(saving, "_flush", flush)
    for _ in range(2):  # nor is it at the next try, by its contents
        if saved:
            put(options)
        else:
            with pytest.raises(DiskProblem):
                put(options)


def full_flush_that(monkeypatch, action):
    """Do `action` when the drive is told to keep what it was given."""
    real = fcntl.fcntl

    def call(descriptor, command, *args):
        if command == fcntl.F_FULLFSYNC:
            action()
        return real(descriptor, command, *args)

    monkeypatch.setattr(fcntl, "fcntl", call)


@on_a_mac
def test_a_saved_file_is_on_the_drive_itself_before_it_gets_its_name(options, monkeypatch):
    there = []
    full_flush_that(monkeypatch, lambda: there.append([p.suffix for p in options.save_folder().rglob("*.*")]))
    put(options)
    assert there[0] == [".part"]


@on_a_mac
@pytest.mark.parametrize(("error", "saved"), [(errno.ENOTSUP, True), (errno.EIO, False)])
def test_only_a_drive_that_cant_be_told_so_gets_the_usual_flush(options, monkeypatch, error, saved):
    def fail():
        raise OSError(error, os.strerror(error))

    full_flush_that(monkeypatch, fail)
    real, usual = os.fsync, []
    monkeypatch.setattr(os, "fsync", lambda descriptor: usual.append(descriptor) or real(descriptor))
    if saved:
        assert Path(put(options)).name == "2019-03-14 dog.jpg"
    else:
        with pytest.raises(DiskProblem):
            put(options)
    assert bool(usual) == saved


def test_a_file_that_reads_back_differently_is_not_taken_for_saved(options, monkeypatch):
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda path: real(path)[:-1])
    with pytest.raises(DiskProblem):
        put(options)


def test_room_is_looked_for_where_the_folder_will_be(tmp_path, monkeypatch):
    asked = []
    usage = type("Usage", (), {"free": saving.SPARE + 10})
    monkeypatch.setattr(saving.shutil, "disk_usage", lambda path: asked.append(path) or usage)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    check_room(Options(), 10)  # the usual folder isn't there until it's needed
    assert asked == [tmp_path]
    with pytest.raises(DiskProblem):
        check_room(Options(), 11)
