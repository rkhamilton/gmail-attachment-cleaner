import base64
import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session, selectinload

from gmail_attachment_cleaner import previews as previews_module
from gmail_attachment_cleaner.browse import Index
from gmail_attachment_cleaner.database import Message
from gmail_attachment_cleaner.reader import GmailReader, Pause, PauseFile, Priority
from gmail_attachment_cleaner.scan import add_messages

from .conftest import wait_for
from .fakes import ADDRESS, FakeGmail, message
from .pictures import jpeg, photo

MB = 1_000_000


def stored(data: bytes) -> bytes:
    """An attachment as Gmail stores it: base64 in lines of 76 characters."""
    encoded = base64.b64encode(data)
    return b"\r\n".join(encoded[i : i + 76] for i in range(0, len(encoded), 76))


class Setup:
    def __init__(self, engine, tmp_path, messages, contents=None):
        add_messages(engine, messages)
        self.gmail = FakeGmail(messages)
        self.gmail.contents = contents or {m.uid: {"1": f"Hello from {m.uid}".encode()} for m in messages}
        self.engine = engine
        self.reader = GmailReader(self.gmail.open, PauseFile(tmp_path / "gmail-pause.json"))
        self.published = []
        self.previews = previews_module.Previews(
            engine, Index(engine, ADDRESS), self.reader, tmp_path / "thumbnails", self.published.extend
        )

    def message(self, uid) -> Message:
        with Session(self.engine) as session:
            return session.get(Message, f"{uid:x}0", options=[selectinload(Message.attachments)])

    def requested(self) -> list[list[int]]:
        return [uids for uids, _ in self.gmail.part_requests]

    def run_window(self, **window):
        """Fetch for a window until it is filled in, without warming up."""
        self.previews.show(previews_module.Window(**window))
        while (work := self.previews._next()) and work[0] == Priority.WINDOW:
            self.previews._fetch(*work)


def text_only(uid, **kwargs):
    """A message whose only attachment needs no thumbnail, so only its text is fetched."""
    return message(uid, files=[("a.pdf", "application/pdf", 10)], **kwargs)


@pytest.fixture
def thirty(engine, tmp_path):
    # Biggest first puts uid 30 first, so rows 0..29 are uids 30 down to 1.
    return Setup(engine, tmp_path, [text_only(uid, size=uid * 1000) for uid in range(1, 31)])


def uids_of_rows(first, last):
    return [30 - row for row in range(first, last + 1)]


def test_rows_on_screen_come_first_then_two_screens_ahead_then_one_behind(thirty):
    order = thirty.previews._window_order(previews_module.Window(first=10, last=14, direction="down"))
    expected = uids_of_rows(10, 14) + uids_of_rows(15, 24) + uids_of_rows(5, 9)[::-1]
    assert order == [f"{uid:x}0" for uid in expected]


def test_scrolling_up_fetches_ahead_above(thirty):
    order = thirty.previews._window_order(previews_module.Window(first=10, last=14, direction="up"))
    expected = uids_of_rows(10, 14) + uids_of_rows(0, 9)[::-1] + uids_of_rows(15, 19)
    assert order == [f"{uid:x}0" for uid in expected]


def test_start_of_the_text_is_fetched_for_the_window_in_small_batches(thirty, monkeypatch):
    monkeypatch.setattr(previews_module, "BATCH", 5)
    thirty.run_window(first=0, last=4)
    assert thirty.requested()[0] == sorted(uids_of_rows(0, 4))
    assert thirty.message(30).text_start == "Hello from 30"
    assert len(thirty.requested()) == 3  # the screen, then two screens ahead
    assert {p.id for p in thirty.published} >= {f"{uid:x}0" for uid in uids_of_rows(0, 14)}


def test_rows_the_window_has_left_are_not_fetched(thirty, monkeypatch):
    monkeypatch.setattr(previews_module, "BATCH", 5)
    thirty.previews.show(previews_module.Window(first=0, last=4))
    thirty.previews.show(previews_module.Window(first=25, last=29))  # scrolled to the end before any fetch
    priority, needs = thirty.previews._next()
    assert {need.uid for need in needs} == set(uids_of_rows(25, 29))


def test_nothing_is_fetched_twice(thirty):
    thirty.run_window(first=0, last=4)
    count = len(thirty.gmail.part_requests)
    thirty.run_window(first=0, last=4)
    assert len(thirty.gmail.part_requests) == count


def test_when_the_person_stops_scrolling_the_next_rows_are_filled_in_a_batch_at_a_time(thirty, monkeypatch):
    monkeypatch.setattr(previews_module, "BATCH", 5)
    monkeypatch.setattr(previews_module, "WARM_UP_ROWS", 10)
    thirty.run_window(first=0, last=4)  # fills rows 0 to 14
    monkeypatch.setattr(previews_module, "WARM_UP_AFTER", 0)  # the person stopped scrolling
    priority, needs = thirty.previews._next()
    assert priority == Priority.WARM_UP
    assert [need.uid for need in needs] == uids_of_rows(15, 19)
    thirty.previews._fetch(priority, needs)
    priority, needs = thirty.previews._next()
    assert [need.uid for need in needs] == uids_of_rows(20, 24)
    thirty.previews._fetch(priority, needs)
    assert thirty.previews._next() is None  # stops WARM_UP_ROWS past the window


def test_rows_on_screen_come_at_once_and_rows_ahead_with_a_short_gap(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(previews_module, "BATCH", 5)
    monkeypatch.setattr(previews_module, "WINDOW_GAP", 0.3)
    monkeypatch.setattr(previews_module, "WARM_UP_AFTER", 60)
    setup = Setup(engine, tmp_path, [text_only(uid, size=uid * 1000) for uid in range(1, 31)])
    setup.previews.start()
    setup.previews.show(previews_module.Window(first=0, last=4))  # 5 on screen, 10 ahead
    time.sleep(0.15)
    assert len(setup.gmail.part_requests) == 1  # the screen, at once
    wait_for(lambda: len(setup.gmail.part_requests) == 3)  # then two batches ahead, 0.3 s apart
    setup.reader.close()
    setup.previews.stop()


def test_warming_up_at_the_top_of_the_list_stops_there(thirty, monkeypatch):
    # Back at the top after scrolling up: nothing lies further up, and nothing must be fetched in bulk.
    monkeypatch.setattr(previews_module, "BATCH", 5)
    thirty.run_window(first=0, last=4, direction="up")
    monkeypatch.setattr(previews_module, "WARM_UP_AFTER", 0)
    assert thirty.previews._next() is None


def test_warm_up_never_asks_for_more_than_a_batch(thirty, monkeypatch):
    monkeypatch.setattr(previews_module, "BATCH", 5)
    monkeypatch.setattr(previews_module, "WARM_UP_AFTER", 0)
    thirty.previews.show(previews_module.Window(first=0, last=0))
    thirty.previews._fetch(*thirty.previews._next())  # the window itself
    while (work := thirty.previews._next()) is not None:
        assert len(work[1]) <= 5
        thirty.previews._fetch(*work)


def test_when_gmail_refuses_to_sign_in_previews_wait_longer_each_time(engine, tmp_path, monkeypatch):
    import imaplib

    monkeypatch.setattr(previews_module, "RETRY_AFTER", 0.05)
    setup = Setup(engine, tmp_path, [text_only(uid) for uid in range(1, 40)])
    setup.gmail.failures = [imaplib.IMAP4.error("AUTHENTICATE failed")] * 100
    setup.previews.start()
    setup.previews.show(previews_module.Window(first=0, last=9))
    time.sleep(0.5)
    setup.previews.stop()
    # 0.05 s, then 0.1, 0.2, 0.4: four tries in half a second, not one per batch.
    assert setup.gmail.requests <= 5


def test_a_withdrawn_sign_in_while_fetching_previews_is_reported(engine, tmp_path):
    from gmail_attachment_cleaner.google import SignInExpired

    setup = Setup(engine, tmp_path, [text_only(1)])
    expired = []
    setup.previews.on_sign_in_expired = lambda: expired.append(True)
    setup.gmail.failures = [SignInExpired()]
    setup.previews.start()
    setup.previews.show(previews_module.Window(first=0, last=0))
    wait_for(lambda: expired)
    setup.previews.stop()


def test_warm_up_waits_until_scrolling_stops(thirty, monkeypatch):
    monkeypatch.setattr(previews_module, "WARM_UP_AFTER", 60)
    thirty.run_window(first=0, last=4)
    assert thirty.previews._next() is None


def test_while_paused_nothing_is_fetched(engine, tmp_path):
    PauseFile(tmp_path / "gmail-pause.json").save(Pause(1, datetime.now(UTC) + timedelta(hours=1)))
    setup = Setup(engine, tmp_path, [text_only(1)])
    setup.previews.start()
    setup.previews.show(previews_module.Window(first=0, last=0))
    wait_for(lambda: setup.previews._thread.is_alive())
    setup.previews.stop()
    assert setup.gmail.requests == 0
    assert setup.message(1).text_start is None


def test_the_background_thread_fills_in_the_window(engine, tmp_path):
    setup = Setup(engine, tmp_path, [text_only(uid) for uid in range(1, 4)])
    setup.previews.start()
    setup.previews.show(previews_module.Window(first=0, last=2))
    wait_for(lambda: setup.message(1).text_start is not None)
    setup.reader.close()
    setup.previews.stop()


def picture_message(uid, data, name="IMG.jpg", content_type="image/jpeg"):
    return message(uid, files=[(name, content_type, len(data))])


def test_thumbnail_comes_from_the_preview_in_the_start_of_a_photo(engine, tmp_path):
    picture = photo()
    setup = Setup(engine, tmp_path, [picture_message(1, picture)], {1: {"1": b"Hi", "2": stored(picture)}})
    setup.run_window(first=0, last=0)
    [attachment] = setup.message(1).attachments
    assert attachment.thumbnail == "ready"
    assert (tmp_path / "thumbnails" / "10-2.jpg").exists()
    [(_, sections)] = setup.gmail.part_requests
    assert {s.part: s.length for s in sections}["2"] < 100_000  # only the start was downloaded


def test_photo_without_a_preview_under_1_mb_is_fetched_whole(engine, tmp_path):
    picture = photo(600, 400, preview=False, grainy=True)
    assert 64 * 1024 < len(picture) < MB
    setup = Setup(engine, tmp_path, [picture_message(1, picture)], {1: {"1": b"Hi", "2": stored(picture)}})
    setup.run_window(first=0, last=0)
    assert setup.message(1).attachments[0].thumbnail == "ready"
    assert [s.length for _, sections in setup.gmail.part_requests for s in sections if s.part == "2"] == [
        pytest.approx(87_000, rel=0.1),
        None,
    ]


def test_big_photo_without_a_preview_keeps_its_tile(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(previews_module.content, "WHOLE_PICTURE", 100_000)
    picture = photo(600, 400, preview=False, grainy=True)
    setup = Setup(engine, tmp_path, [picture_message(1, picture)], {1: {"1": b"Hi", "2": stored(picture)}})
    setup.run_window(first=0, last=0)
    assert setup.message(1).attachments[0].thumbnail == "none"
    assert len(setup.gmail.part_requests) == 1


def test_big_picture_of_another_kind_is_not_downloaded(engine, tmp_path):
    big = message(1, files=[("scan.png", "image/png", 5 * MB)])
    setup = Setup(engine, tmp_path, [big], {1: {"1": b"Hi"}})
    setup.run_window(first=0, last=0)
    assert setup.message(1).attachments[0].thumbnail == "none"
    assert all("2" not in {s.part for s in sections} for _, sections in setup.gmail.part_requests)


def test_small_png_gets_a_thumbnail_from_the_whole_file(engine, tmp_path):
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (50, 50), "red").save(out, "PNG")
    png = out.getvalue()
    setup = Setup(
        engine,
        tmp_path,
        [picture_message(1, png, "a.png", "image/png")],
        {1: {"1": b"Hi", "2": stored(png)}},
    )
    setup.run_window(first=0, last=0)
    assert setup.message(1).attachments[0].thumbnail == "ready"


def test_messages_needing_the_same_parts_share_one_request(engine, tmp_path):
    picture = jpeg(100, 100)
    messages = [picture_message(uid, picture) for uid in (1, 2, 3)]
    setup = Setup(engine, tmp_path, messages, {uid: {"1": b"Hi", "2": stored(picture)} for uid in (1, 2, 3)})
    setup.run_window(first=0, last=2)
    assert setup.requested() == [[1, 2, 3]]
