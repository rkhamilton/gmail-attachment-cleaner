"""Runs that make videos smaller, which can take minutes for one email."""

import shutil
import subprocess
import sys
import threading
import time
from base64 import encodebytes
from email import message_from_bytes

import pytest

from gmail_attachment_cleaner import copies, ffmpeg
from gmail_attachment_cleaner.reader import ReaderClosed
from gmail_attachment_cleaner.saving import SPARE
from gmail_attachment_cleaner.shrink import LeftAlone

from .conftest import wait_for
from .fakes import message
from .pictures import jpeg
from .videos import dimensions, video

VIDEO = video("640x480")
PHOTO = jpeg(1200, 1000, quality=95, grainy=True)
A, B = "10", "20"
MAILBOX = [
    message(1, size=9_000_000, files=[("IMG_1.MOV", "video/quicktime", 6_000_000)], read=True),
    message(
        2,
        size=9_000_000,
        files=[("dog.jpg", "image/jpeg", 2_000_000), ("torn.mp4", "video/mp4", 4_000_000)],
        read=True,
    ),
]


def stored(data: bytes) -> bytes:
    return encodebytes(data).replace(b"\n", b"\r\n").strip()


CONTENTS = {1: {"2": stored(VIDEO)}, 2: {"2": stored(PHOTO), "3": stored(VIDEO[: len(VIDEO) // 2])}}


@pytest.fixture
def app(start_app):
    return start_app(MAILBOX, CONTENTS)


@pytest.fixture
def tries(monkeypatch) -> list[bytes]:
    """The videos that were tried, each time."""
    tried, real = [], copies.shrink_video

    def shrink_video(data, *rest):
        tried.append(data)
        return real(data, *rest)

    monkeypatch.setattr(copies, "shrink_video", shrink_video)
    return tried


@pytest.fixture
def endless(monkeypatch) -> threading.Event:
    """Making a video smaller goes on until it's stopped. Set once it has begun."""
    begun = threading.Event()

    def shrink_video(data, size, quality, folder, check):
        begun.set()
        end = time.monotonic() + 10
        while time.monotonic() < end:
            check()
            time.sleep(0.01)
        raise LeftAlone("slow")

    monkeypatch.setattr(copies, "shrink_video", shrink_video)
    return begun


def file_in(copy, name: str) -> bytes:
    parts = message_from_bytes(copy.raw).walk()
    return next(part.get_payload(decode=True) for part in parts if part.get_filename() == name)


def left_on_disk(app) -> list[str]:
    return [path.name for path in (app.folder / "cleaning").iterdir()]


def test_a_video_is_replaced_by_a_smaller_one(app):
    assert app.downsize(A).done == 1
    app.check_one_of_each()
    made = file_in(app.copies(A)[0], "IMG_1.MOV")
    assert len(made) < len(VIDEO) * 0.8
    assert dimensions(made) == (640, 480)
    assert left_on_disk(app) == []


def test_two_videos_of_the_same_name_each_keep_their_own_picture(start_app):
    two = [("IMG_1.MOV", "video/quicktime", 6_000_000)] * 2
    contents = {1: {"2": stored(VIDEO), "3": stored(video("480x640"))}}
    app = start_app([message(1, size=18_000_000, files=two, read=True)], contents)
    assert app.downsize(A).done == 1
    parts = message_from_bytes(app.copies(A)[0].raw).walk()
    made = [part.get_payload(decode=True) for part in parts if part.get_filename() == "IMG_1.MOV"]
    assert [dimensions(each) for each in made] == [(640, 480), (480, 640)]


@pytest.mark.parametrize("step", range(2, 5))  # adding the copy, reading it back, trashing the original
@pytest.mark.parametrize("email", [A, B], ids=["made", "left alone"])
def test_a_video_is_made_only_once_even_if_the_app_closes(app, tries, step, email):
    app.mail.lose_answers = True
    app.mail.api_failures = [None] * step + [ReaderClosed()]
    app.marks.mark([email], "downsize")
    app.runner.run()
    wait_for(lambda: not app.runner._thread.is_alive())
    app.restart()
    app.done()
    assert app.states() == {email: "cleaned"}
    app.check_one_of_each()
    assert len(tries) == 1
    assert left_on_disk(app) == []


def test_stop_ends_a_video_at_once_and_leaves_its_email_queued(app, endless):
    app.marks.mark([A], "downsize")
    app.runner.run()
    assert endless.wait(5)
    assert app.runner.progress.making_video
    app.runner.stop_run()
    ended = app.done()
    assert (ended.ended, ended.done, ended.failed, ended.left) == ("stopped", 0, 0, 1)
    assert app.queue() == [A]
    assert app.copies(A) == []


def test_closing_the_app_ends_a_video_at_once(app, endless):
    app.marks.mark([A], "downsize")
    app.runner.run()
    assert endless.wait(5)
    began = time.monotonic()
    app.runner.close()
    assert time.monotonic() - began < 2
    assert A in app.mail.outside_trash()
    assert app.queue() == [A]


def test_closing_the_app_ends_the_check_of_a_photo_at_once(app, monkeypatch):
    real, begun = subprocess.Popen, []

    def popen(command, **how):  # an ffmpeg that takes long
        begun.append(real([sys.executable, "-c", "import time; time.sleep(20)"], **how))
        return begun[-1]

    monkeypatch.setattr(ffmpeg.subprocess, "Popen", popen)
    app.marks.mark([B], "downsize")
    app.runner.run()
    wait_for(lambda: begun)
    began = time.monotonic()
    app.runner.close()
    assert time.monotonic() - began < 2
    assert [process.poll() is None for process in begun] == [False]
    assert app.queue() == [B]


def test_what_a_video_left_halfway_goes_with_the_next_email(app):
    # As when the computer loses power while ffmpeg works.
    halfway = app.folder / "cleaning" / "tmp123"
    halfway.mkdir(parents=True)
    (halfway / "smaller").write_bytes(b"half a video")
    app.downsize(B)
    assert left_on_disk(app) == []


def test_a_disk_too_full_for_a_video_ends_the_run_and_says_so(app, monkeypatch):
    room = type("Usage", (), {"free": SPARE + len(VIDEO)})
    monkeypatch.setattr(shutil, "disk_usage", lambda path: room)
    ended = app.downsize(A)
    assert (ended.ended, ended.failed, ended.left) == ("no_room", 0, 1)
