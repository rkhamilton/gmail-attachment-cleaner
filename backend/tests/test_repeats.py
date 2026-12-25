"""An email chosen from Repeated files keeps its files unless an earlier email surely has the same ones."""

import logging
import random
from base64 import encodebytes
from collections import Counter
from datetime import UTC, datetime

import pytest

from gmail_attachment_cleaner import cleaner
from gmail_attachment_cleaner.repeats import PIECE

from .fakes import FakeMailbox, message

FIRST, REPLY, LAST = "10", "20", "30"
SMALL = random.Random(1).randbytes(2_000)
LARGE = random.Random(2).randbytes(200_000)


def stored(data: bytes) -> bytes:
    return encodebytes(data).replace(b"\n", b"\r\n").removesuffix(b"\r\n")


def changed(data: bytes, at: int) -> bytes:
    return data[:at] + bytes([data[at] ^ 1]) + data[at + 1 :]


def email(uid: int, **about):
    day = datetime(2020, 1, uid, tzinfo=UTC)
    return message(uid, thread=1, date=day, files=[("plan.pdf", "application/pdf", 150_000)], **about)


@pytest.fixture
def conversation(start_app):
    """Starts the app with a conversation, given the file in each of its emails as Gmail stores it."""

    def start(*files: bytes):
        messages = [email(uid) for uid in range(1, len(files) + 1)]
        return start_app(messages, {uid: {"2": file} for uid, file in enumerate(files, 1)})

    return start


def clean_repeated(app, *ids: str):
    app.marks.mark(list(ids), "remove", repeated=True)
    app.runner.run()
    return app.done()


def left_alone(app, message_id: str) -> bool:
    [row] = app.rows(message_id)
    return (
        row.problem == "last_copy"
        and "TRASH" not in app.mail.stored[message_id].labels
        and not app.copies(message_id)
    )


@pytest.mark.parametrize(
    ("first", "reply"),
    [
        (stored(SMALL), stored(SMALL)),
        (stored(LARGE), stored(LARGE)),
        (stored(SMALL), stored(SMALL) + b"\r\n"),  # as some programs end it
        (stored(LARGE) + b"\r\n", stored(LARGE)),
    ],
    ids=["small", "large", "small-with-a-line-ending", "large-with-a-line-ending"],
)
def test_a_repeated_file_is_removed_and_the_earlier_email_keeps_its_own(conversation, first, reply):
    app = conversation(first, reply)
    assert clean_repeated(app, REPLY).done == 1
    assert app.states() == {REPLY: "cleaned"}
    assert "TRASH" not in app.mail.stored[FIRST].labels


@pytest.mark.parametrize(
    ("first", "reply"),
    [
        (SMALL, changed(SMALL, 1_000)),
        (SMALL, SMALL[:-1]),
        (LARGE, changed(LARGE, 10)),
        (LARGE, changed(LARGE, 100_000)),
        (LARGE, changed(LARGE, 199_999)),
        (LARGE, LARGE[:-1]),
    ],
    ids=["small", "small-shorter", "start", "middle", "end", "large-shorter"],
)
def test_another_file_with_the_same_name_and_size_is_never_removed(conversation, first, reply):
    app = conversation(stored(first), stored(reply))
    assert clean_repeated(app, REPLY).skipped == 1
    assert left_alone(app, REPLY)


def test_only_small_pieces_of_a_large_file_are_downloaded(conversation):
    app = conversation(stored(LARGE), stored(LARGE))
    clean_repeated(app, REPLY)
    pieces = [s for _, sections in app.mail.part_requests for s in sections if s.part == "2"]
    assert len(pieces) == 6  # three from each, and only once though it is checked twice
    assert all(piece.length and piece.length <= PIECE + 1 for piece in pieces)


def trashed(app):
    app.mail.stored[FIRST].labels.add("TRASH")


def gone(app):
    del app.mail.stored[FIRST]
    app.may_go.add(FIRST)


def queued_too(app):
    app.marks.mark([FIRST], "remove")


@pytest.mark.parametrize("happens", [trashed, gone, queued_too])
def test_the_files_stay_if_the_earlier_email_no_longer_keeps_them(conversation, happens):
    app = conversation(stored(SMALL), stored(SMALL))
    app.may_go.add(FIRST)
    app.marks.mark([REPLY], "remove", repeated=True)
    happens(app)
    app.runner.run()
    app.done()
    assert left_alone(app, REPLY)


@pytest.mark.parametrize("step", ["messages.insert", "messages.get"])
def test_the_files_stay_if_the_earlier_email_is_deleted_while_this_one_is_cleaned(
    conversation, monkeypatch, step
):
    monkeypatch.setattr(cleaner, "LATELY", 0)
    app = conversation(stored(SMALL), stored(SMALL))
    app.may_go.add(FIRST)
    copied = []

    def delete(name, request):
        app.check_nothing_is_lost()
        copied.extend([name] if name == "messages.insert" else [])
        if copied and name == step:
            trashed(app)

    app.mail.on_request = delete
    assert clean_repeated(app, REPLY).skipped == 1
    assert left_alone(app, REPLY)


def delete_during_the_wait(app, monkeypatch, happens):
    """The person deletes the first email while the app waits for Google's limit to move the original."""
    wait_for_room = app.gmail.wait_for_room

    def waited(units):
        if units < cleaner.TRASH_ORIGINAL or not app.copies(app.replaced):
            return wait_for_room(units)
        if FIRST in app.mail.outside_trash():
            happens(app)
        return True

    app.may_go.add(FIRST)
    monkeypatch.setattr(app.gmail, "wait_for_room", waited)


@pytest.mark.parametrize("happens", [trashed, gone])
def test_the_files_stay_if_the_earlier_email_is_deleted_during_a_wait(conversation, monkeypatch, happens):
    app = conversation(stored(SMALL), stored(SMALL))
    app.replaced = REPLY
    delete_during_the_wait(app, monkeypatch, happens)
    assert clean_repeated(app, REPLY).skipped == 1
    assert left_alone(app, REPLY)
    assert FIRST not in app.mail.outside_trash()


def test_another_earlier_email_will_do_if_one_is_deleted_during_a_wait(conversation, monkeypatch):
    app = conversation(stored(SMALL), stored(SMALL), stored(SMALL))
    app.replaced = LAST
    delete_during_the_wait(app, monkeypatch, trashed)
    assert clean_repeated(app, LAST).done == 1
    assert FIRST not in app.mail.outside_trash()
    assert REPLY in app.mail.outside_trash()


def test_any_earlier_email_that_has_the_file_will_do(conversation):
    app = conversation(stored(changed(SMALL, 5)), stored(SMALL), stored(SMALL))
    assert clean_repeated(app, LAST).done == 1


def test_every_file_must_be_in_an_earlier_email(start_app):
    plan, photo = ("plan.pdf", "application/pdf", 150_000), ("a.jpg", "image/jpeg", 9_000)
    day = datetime(2020, 1, 1, tzinfo=UTC)
    messages = [message(uid, thread=1, date=day.replace(day=uid), files=[plan, photo]) for uid in (1, 2)]
    app = start_app(messages, {1: {"2": stored(SMALL), "3": b"QUJD"}, 2: {"2": stored(SMALL), "3": b"QUJE"}})
    assert clean_repeated(app, REPLY).skipped == 1
    assert left_alone(app, REPLY)


def test_a_file_that_gmail_did_not_send_whole_proves_nothing(conversation):
    app = conversation(stored(SMALL), stored(SMALL))
    app.mail.cut_short = {"2"}
    assert clean_repeated(app, REPLY).skipped == 1
    assert left_alone(app, REPLY)


def test_a_file_that_gmail_did_not_send_whole_is_read_again_the_next_time(conversation):
    app = conversation(stored(SMALL), stored(SMALL))
    app.mail.cut_short = {"2"}
    assert clean_repeated(app, REPLY).skipped == 1
    app.mail.cut_short = set()
    assert clean_repeated(app, REPLY).done == 1


@pytest.fixture
def lookalikes(start_app):
    """Starts the app with a conversation of emails whose pictures share a few names and one size, as when
    each reply repeats the signatures before it. Only the last two emails have the same pictures."""
    names = [f"image{group}.png" for group, n in enumerate((15, 7, 1, 1, 1, 1, 1)) for _ in range(n)]
    rng = random.Random(3)

    def start(others: int):
        def pictures():
            return {str(part): stored(rng.randbytes(12_000)) for part in range(2, len(names) + 2)}

        same = pictures()
        contents = {uid: pictures() for uid in range(1, others + 1)} | {others + 1: same, others + 2: same}
        files = [(name, "image/png", 12_000) for name in names]
        messages = [
            message(uid, thread=1, date=datetime(2020, 1, uid, tzinfo=UTC), files=files) for uid in contents
        ]
        return start_app(messages, contents), messages[-1].id

    return start


def times_read(app) -> Counter:
    """How often each piece of a file was downloaded."""
    return Counter(
        (uid, section)
        for uids, sections in app.mail.part_requests
        for uid in uids
        for section in sections
        if section.part.isdigit() and section.part != "1"
    )


@pytest.mark.parametrize("others", [0, 3])
def test_no_file_is_read_twice_however_many_look_alike(lookalikes, monkeypatch, caplog, others):
    outlines, asked = FakeMailbox.outlines, []
    monkeypatch.setattr(
        FakeMailbox, "outlines", lambda self, uids: (asked.append(uids), outlines(self, uids))[1]
    )
    caplog.set_level(logging.INFO)
    app, last = lookalikes(others)
    assert clean_repeated(app, last).done == 1
    assert set(times_read(app).values()) == {1}
    assert len(asked) <= 3  # one of them to build the copy
    said = [r for r in caplog.records if r.name.endswith("repeats")]
    assert len(said) == 1


def test_files_already_read_are_not_read_again_after_a_lost_connection(lookalikes, monkeypatch):
    app, last = lookalikes(0)
    parts, asked = FakeMailbox.parts, []

    def lost(self, uids, sections):
        asked.append(uids)
        if len(asked) in (20, 21):  # twice, because the reader tries once more by itself
            raise OSError("The connection was lost")
        return parts(self, uids, sections)

    monkeypatch.setattr(FakeMailbox, "parts", lost)
    assert clean_repeated(app, last).done == 1
    assert set(times_read(app).values()) == {1}


def test_gmail_is_not_asked_again_for_every_file_about_an_earlier_email_that_is_gone(start_app):
    files = [("logo.png", "image/png", 2_000)] * 10
    contents = {uid: {str(part): stored(SMALL) for part in range(2, 12)} for uid in (1, 2, 3)}
    day = datetime(2020, 1, 1, tzinfo=UTC)
    app = start_app(
        [message(uid, thread=1, date=day.replace(day=uid), files=files) for uid in contents], contents
    )
    gone(app)
    assert clean_repeated(app, LAST).done == 1
    looks = [r for r in app.mail.sent if r.url.endswith(f"/messages/{FIRST}")]
    assert len(looks) <= 2  # once for each time that the files are checked


def test_the_person_can_still_remove_the_files_by_choosing_the_email_itself(conversation):
    app = conversation(stored(SMALL), stored(changed(SMALL, 5)))
    clean_repeated(app, REPLY)
    assert app.clean(REPLY).done == 1


def test_choosing_an_email_itself_takes_back_that_it_was_chosen_as_a_repeat(conversation):
    app = conversation(stored(SMALL), stored(changed(SMALL, 5)))
    app.marks.mark([REPLY], "remove", repeated=True)
    again = app.marks.mark([REPLY], "remove")
    app.marks.undo(again.undo)
    app.runner.run()
    assert app.done().skipped == 1  # undone, so it counts as a repeat again
    assert app.clean(REPLY).done == 1
