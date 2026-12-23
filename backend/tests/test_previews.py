import base64
import time
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session, selectinload

from gmail_attachment_cleaner import previews as previews_module
from gmail_attachment_cleaner.database import Message
from gmail_attachment_cleaner.files import Files
from gmail_attachment_cleaner.reader import GmailReader, Pause, PauseFile, Priority
from gmail_attachment_cleaner.scan import add_messages

from .conftest import wait_for
from .fakes import FakeGmail, message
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
            engine, self.reader, tmp_path / "thumbnails", self.published.extend
        )

    def message(self, uid) -> Message:
        with Session(self.engine) as session:
            return session.get(Message, f"{uid:x}0", options=[selectinload(Message.attachments)])

    def thumbnails(self) -> list[str | None]:
        """Of the files in the first email."""
        return [a.thumbnail for a in self.message(1).attachments]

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
    return Setup(engine, tmp_path, [text_only(uid) for uid in range(1, 31)])


def ids(first, last) -> list[str]:
    return [f"{uid:x}0" for uid in range(first, last + 1)]


def test_the_screen_comes_first_then_ahead_then_behind(thirty):
    thirty.previews.show(previews_module.Window(screen=ids(11, 12), ahead=ids(13, 14), behind=ids(9, 10)))
    _, needs = thirty.previews._next()
    assert [need.uid for need in needs] == [11, 12, 13, 14, 9, 10]


@pytest.mark.parametrize("group", ["screen", "ahead", "behind", "later"])
def test_a_window_can_never_ask_for_a_whole_mailbox(group):
    with pytest.raises(ValidationError):
        previews_module.Window(**{group: ids(1, 201)})


def test_start_of_the_text_is_fetched_for_the_window_in_small_batches(thirty, monkeypatch):
    monkeypatch.setattr(previews_module, "BATCH", 5)
    thirty.run_window(screen=ids(1, 5), ahead=ids(6, 15))
    assert thirty.requested()[0] == [1, 2, 3, 4, 5]
    assert thirty.message(1).text_start == "Hello from 1"
    assert len(thirty.requested()) == 3  # the screen, then two batches ahead
    assert {p.id for p in thirty.published} == set(ids(1, 15))


def test_rows_the_window_has_left_are_not_fetched(thirty):
    thirty.previews.show(previews_module.Window(screen=ids(1, 5)))
    thirty.previews.show(previews_module.Window(screen=ids(26, 30)))  # scrolled to the end before any fetch
    _, needs = thirty.previews._next()
    assert [need.uid for need in needs] == [26, 27, 28, 29, 30]


def test_nothing_is_fetched_twice(thirty):
    thirty.run_window(screen=ids(1, 5))
    thirty.run_window(screen=ids(1, 5))
    assert len(thirty.gmail.part_requests) == 1


def test_when_the_person_stops_scrolling_the_next_rows_are_filled_in_a_batch_at_a_time(thirty, monkeypatch):
    monkeypatch.setattr(previews_module, "BATCH", 5)
    thirty.run_window(screen=ids(1, 5), later=ids(6, 15))
    monkeypatch.setattr(previews_module, "WARM_UP_AFTER", 0)  # the person stopped scrolling
    batches = []
    while (work := thirty.previews._next()) is not None:
        priority, needs = work
        assert priority == Priority.WARM_UP
        batches.append([need.uid for need in needs])
        thirty.previews._fetch(priority, needs)
    assert batches == [[6, 7, 8, 9, 10], [11, 12, 13, 14, 15]]


def test_nothing_is_filled_in_ahead_while_the_queue_runs(thirty, monkeypatch):
    monkeypatch.setattr(previews_module, "WARM_UP_AFTER", 0)
    thirty.previews.show(previews_module.Window(later=ids(6, 15)))
    assert thirty.previews._next() is not None
    thirty.previews.busy = lambda: True
    assert thirty.previews._next() is None


def test_rows_on_screen_come_at_once_and_rows_ahead_with_a_short_gap(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(previews_module, "BATCH", 5)
    monkeypatch.setattr(previews_module, "WINDOW_GAP", 0.3)
    monkeypatch.setattr(previews_module, "WARM_UP_AFTER", 60)
    setup = Setup(engine, tmp_path, [text_only(uid) for uid in range(1, 31)])
    setup.previews.start()
    setup.previews.show(previews_module.Window(screen=ids(1, 5), ahead=ids(6, 15)))  # 5 on screen, 10 ahead
    time.sleep(0.15)
    assert len(setup.gmail.part_requests) == 1  # the screen, at once
    wait_for(lambda: len(setup.gmail.part_requests) == 3)  # then two batches ahead, 0.3 s apart
    setup.reader.close()
    setup.previews.stop()


def test_when_gmail_refuses_to_sign_in_previews_wait_longer_each_time(engine, tmp_path, monkeypatch):
    import imaplib

    monkeypatch.setattr(previews_module, "RETRY_AFTER", 0.05)
    setup = Setup(engine, tmp_path, [text_only(uid) for uid in range(1, 40)])
    setup.gmail.failures = [imaplib.IMAP4.error("AUTHENTICATE failed")] * 100
    setup.previews.start()
    setup.previews.show(previews_module.Window(screen=ids(1, 10)))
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
    setup.previews.show(previews_module.Window(screen=ids(1, 1)))
    wait_for(lambda: expired)
    setup.previews.stop()


def test_warm_up_waits_until_scrolling_stops(thirty, monkeypatch):
    monkeypatch.setattr(previews_module, "WARM_UP_AFTER", 60)
    thirty.run_window(screen=ids(1, 5), later=ids(6, 15))
    assert thirty.previews._next() is None


def test_while_paused_nothing_is_fetched(engine, tmp_path):
    PauseFile(tmp_path / "gmail-pause.json").save(Pause(1, datetime.now(UTC) + timedelta(hours=1)))
    setup = Setup(engine, tmp_path, [text_only(1)])
    setup.previews.start()
    setup.previews.show(previews_module.Window(screen=ids(1, 1)))
    wait_for(lambda: setup.previews._thread.is_alive())
    setup.previews.stop()
    assert setup.gmail.requests == 0
    assert setup.message(1).text_start is None


def test_the_background_thread_fills_in_the_window(engine, tmp_path):
    setup = Setup(engine, tmp_path, [text_only(uid) for uid in range(1, 4)])
    setup.previews.start()
    setup.previews.show(previews_module.Window(screen=ids(1, 3)))
    wait_for(lambda: setup.message(1).text_start is not None)
    setup.reader.close()
    setup.previews.stop()


def picture_message(uid, data, name="IMG.jpg", content_type="image/jpeg"):
    return message(uid, files=[(name, content_type, len(data))])


def test_thumbnail_comes_from_the_preview_in_the_start_of_a_photo(engine, tmp_path):
    picture = photo()
    setup = Setup(engine, tmp_path, [picture_message(1, picture)], {1: {"1": b"Hi", "2": stored(picture)}})
    setup.run_window(screen=ids(1, 1))
    [attachment] = setup.message(1).attachments
    assert attachment.thumbnail == "ready"
    assert (tmp_path / "thumbnails" / "10-2.jpg").exists()
    [(_, sections)] = setup.gmail.part_requests
    assert {s.part: s.length for s in sections}["2"] < 100_000  # only the start was downloaded


def test_photo_without_a_preview_under_1_mb_is_fetched_whole(engine, tmp_path):
    picture = photo(600, 400, preview=False, grainy=True)
    assert 64 * 1024 < len(picture) < MB
    setup = Setup(engine, tmp_path, [picture_message(1, picture)], {1: {"1": b"Hi", "2": stored(picture)}})
    setup.run_window(screen=ids(1, 1))
    assert setup.message(1).attachments[0].thumbnail == "ready"
    assert [s.length for _, sections in setup.gmail.part_requests for s in sections if s.part == "2"] == [
        pytest.approx(87_000, rel=0.1),
        None,
    ]


def test_big_picture_of_another_kind_is_not_downloaded_with_the_list(engine, tmp_path):
    big = message(1, files=[("scan.png", "image/png", 5 * MB)])
    setup = Setup(engine, tmp_path, [big], {1: {"1": b"Hi"}})
    setup.run_window(screen=ids(1, 1))
    assert setup.message(1).attachments[0].thumbnail == "large"
    assert all("2" not in {s.part for s in sections} for _, sections in setup.gmail.part_requests)


@pytest.fixture
def large(engine, tmp_path, monkeypatch):
    """An email with two large photos that have no preview in their start, which are known to be large."""
    monkeypatch.setattr(previews_module.content, "WHOLE_PICTURE", 100_000)
    monkeypatch.setattr(previews_module, "SETTLED", 0)
    picture = photo(600, 400, preview=False, grainy=True)
    files = [(name, "image/jpeg", len(picture)) for name in ("a.jpg", "b.jpg")]
    contents = {1: {"1": b"Hi", "2": stored(picture), "3": stored(picture)}}
    setup = Setup(engine, tmp_path, [message(1, files=files)], contents)
    setup.previews.load = Files(
        engine, setup.reader, tmp_path, on_preview=setup.published.extend
    ).load_thumbnail
    setup.run_window(screen=ids(1, 1))
    assert setup.thumbnails() == ["large", "large"]
    assert len(setup.gmail.part_requests) == 1  # the starts of both
    return setup


def test_only_the_large_pictures_that_can_be_seen_are_downloaded(large):
    first, _ = [a.id for a in large.message(1).attachments]
    large.previews.start()
    large.previews.show(previews_module.Window(screen=ids(1, 1), pictures=[first]))
    wait_for(lambda: large.thumbnails() == ["ready", "large"])
    wait_for(lambda: large.previews._large() is None)
    large.reader.close()
    large.previews.stop()
    assert large.thumbnails() == ["ready", "large"]
    assert large.published[-1].thumbnails[first] == "ready"


def test_large_pictures_wait_until_scrolling_stops(large, monkeypatch):
    pictures = [a.id for a in large.message(1).attachments]
    monkeypatch.setattr(previews_module, "SETTLED", 60)
    large.previews.show(previews_module.Window(screen=ids(1, 1), pictures=pictures))
    assert large.previews._large() is None
    large.previews._moved_at -= 61
    assert large.previews._large() == pictures[0]


def test_large_pictures_count_towards_the_daily_limit_and_stop_at_it(large, monkeypatch):
    first, second = [a.id for a in large.message(1).attachments]
    large.previews.show(previews_module.Window(screen=ids(1, 1), pictures=[first, second]))
    used = sum(size for _, size in large.previews.downloads.recent)
    monkeypatch.setattr(previews_module, "DOWNLOADS_PER_DAY", used + 1000)
    large.previews._load(large.previews._large())
    assert large.previews._large() is None
    assert large.thumbnails() == ["ready", "large"]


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
    setup.run_window(screen=ids(1, 1))
    assert setup.message(1).attachments[0].thumbnail == "ready"


def test_messages_needing_the_same_parts_share_one_request(engine, tmp_path):
    picture = jpeg(100, 100)
    messages = [picture_message(uid, picture) for uid in (1, 2, 3)]
    setup = Setup(engine, tmp_path, messages, {uid: {"1": b"Hi", "2": stored(picture)} for uid in (1, 2, 3)})
    setup.run_window(screen=ids(1, 3))
    assert setup.requested() == [[1, 2, 3]]


def test_past_the_daily_limit_text_still_comes_but_no_pictures(engine, tmp_path, monkeypatch):
    picture = photo()
    messages = [picture_message(uid, picture) for uid in (1, 2)]
    contents = {uid: {"1": b"Hi", "2": stored(picture)} for uid in (1, 2)}
    monkeypatch.setattr(previews_module, "DOWNLOADS_PER_DAY", 1000)
    setup = Setup(engine, tmp_path, messages, contents)
    setup.run_window(screen=ids(1, 1))
    assert setup.message(1).attachments[0].thumbnail == "ready"
    setup.run_window(screen=ids(1, 2))
    assert setup.message(2).text_start == "Hi"
    assert setup.message(2).attachments[0].thumbnail is None  # not given up: it comes when they carry on

    restarted = previews_module.Previews(engine, setup.reader, tmp_path / "thumbnails", lambda p: None)
    assert restarted.downloads.resume() is not None
    later = time.time() + previews_module.DAY + 1
    monkeypatch.setattr(previews_module.time, "time", lambda: later)
    setup.run_window(screen=ids(1, 2))
    assert setup.message(2).attachments[0].thumbnail == "ready"


def test_thumbnails_carry_on_once_a_tenth_of_the_limit_is_free(tmp_path, monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(previews_module.time, "time", lambda: now[0])
    monkeypatch.setattr(previews_module, "DOWNLOADS_PER_DAY", 100)
    downloads = previews_module.Downloads(tmp_path / "downloads.json")
    for size in (4, 4, 4, 88):
        assert downloads.resume() is None
        downloads.record(size)
        now[0] += 60
    # Dropping the first three leaves 88: the third was recorded two minutes after the first.
    assert downloads.resume().timestamp() == 1_000_120 + previews_module.DAY


def test_a_damaged_record_of_downloads_counts_as_half_the_day(tmp_path):
    path = tmp_path / "downloads.json"
    path.write_text("{")
    downloads = previews_module.Downloads(path)
    assert downloads.resume() is None
    downloads.record(previews_module.DOWNLOADS_PER_DAY // 2)
    assert downloads.resume() is not None


def test_the_screen_hears_when_thumbnails_stop(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(previews_module, "DOWNLOADS_PER_DAY", 5)
    setup = Setup(engine, tmp_path, [text_only(1)])
    told = []
    setup.previews.on_change = lambda: told.append(True)
    setup.previews.start()
    setup.previews.show(previews_module.Window(screen=ids(1, 1)))
    wait_for(lambda: told)
    setup.reader.close()
    setup.previews.stop()
    assert told == [True]


def test_a_clock_put_right_does_not_keep_thumbnails_off(tmp_path, monkeypatch):
    now = [2_000_000_000.0]  # years ahead
    monkeypatch.setattr(previews_module.time, "time", lambda: now[0])
    monkeypatch.setattr(previews_module, "DOWNLOADS_PER_DAY", 100)
    downloads = previews_module.Downloads(tmp_path / "downloads.json")
    downloads.record(200)
    now[0] = 1_800_000_000.0
    assert downloads.resume().timestamp() == now[0] + previews_module.DAY
    now[0] += previews_module.DAY + 1
    assert previews_module.Downloads(tmp_path / "downloads.json").resume() is None


def test_a_download_that_breaks_off_still_counts(engine, tmp_path):
    setup = Setup(engine, tmp_path, [text_only(1)])

    def breaks_off(priority, request):
        setup.reader._received_before += 500
        raise OSError("connection lost")

    setup.reader.call = breaks_off
    with pytest.raises(OSError, match="lost"):
        setup.run_window(screen=ids(1, 1))
    assert [size for _, size in setup.previews.downloads.recent] == [500]
