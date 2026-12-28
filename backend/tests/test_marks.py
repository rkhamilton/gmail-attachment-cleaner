from datetime import UTC, datetime

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from gmail_attachment_cleaner.browse import FacetsRequest, Filters, Index, ListRequest
from gmail_attachment_cleaner.database import Cleaned, Message, Run
from gmail_attachment_cleaner.marks import CantUndo, Marks, review
from gmail_attachment_cleaner.options import DownsizeSettings, Options, Transfers
from gmail_attachment_cleaner.scan import add_messages

from .fakes import ADDRESS, message

MB = 57_000_000 // 57  # stored in Gmail as 78/57 of this
STORED = MB * 78 // 57


def photo(size=MB):
    return ("photo.jpg", "image/jpeg", size)


EMAILS = [
    message(1, size=5 * MB, files=[photo(), ("report.pdf", "application/pdf", MB)]),
    message(2, size=4 * MB, files=[("clip.avi", "video/x-msvideo", 2 * MB)]),
    message(3, size=3 * MB, files=[("report.pdf", "application/pdf", MB)]),
    message(4, size=2 * MB, files=[photo()], labels=["\\Draft"]),
    message(5, size=1 * MB, files=[photo()]),
]
A, B, C, DRAFT, E = "10", "20", "30", "40", "50"


@pytest.fixture
def marks(engine):
    add_messages(engine, EMAILS)
    return Marks(engine)


@pytest.fixture
def index(engine):
    return Index(engine, ADDRESS)


def statuses(index) -> dict[str, str]:
    return {row.id: row.status for row in index.rows([A, B, C, DRAFT, E])}


def test_a_marked_email_leaves_the_emails_to_review(marks, index):
    marks.mark([A], "keep")
    marks.mark([B], "remove")
    assert index.list(ListRequest()).ids == [C, DRAFT, E]
    assert index.list(ListRequest(filters=Filters(status="keep"))).ids == [A]
    assert index.list(ListRequest(filters=Filters(status="all"))).ids == [A, B, C, DRAFT, E]
    assert index.list(ListRequest(view="queue")).ids == [B]
    marks.mark([A], "unreviewed")
    assert index.list(ListRequest()).ids == [A, C, DRAFT, E]


def test_emails_marked_in_a_list_can_be_kept_in_it(marks, index):
    marks.mark([A, C], "keep")
    assert index.list(ListRequest(keep=[C])).ids == [B, C, DRAFT, E]


def test_the_queue_is_never_filtered(marks, index):
    marks.mark([A, B], "remove")
    assert index.list(ListRequest(view="queue", filters=Filters(search="nothing"))).ids == [A, B]


def test_marks_that_cant_apply_leave_the_status_as_it_was(marks, index):
    marks.mark([C], "keep")
    marked = marks.mark([A, B, C, DRAFT, "gone"], "downsize")
    assert (marked.marked, marked.drafts, marked.nothing_to_downsize) == (1, 1, 2)
    assert marked.skipped == [B, C, DRAFT, "gone"]
    assert statuses(index) == {
        A: "downsize",
        B: "unreviewed",
        C: "keep",
        DRAFT: "unreviewed",
        E: "unreviewed",
    }
    nothing = marks.mark([DRAFT], "remove")
    assert (nothing.marked, nothing.drafts, nothing.undo) == (0, 1, None)


def test_each_row_says_which_marks_can_apply(marks, index):
    possible = {row.id: row.marks for row in index.rows([A, B, C, DRAFT])}
    assert possible == {
        A: ["keep", "remove", "downsize"],
        B: ["keep", "remove"],
        C: ["keep", "remove"],
        DRAFT: ["keep"],
    }


@pytest.mark.parametrize(
    ("file", "offered"),
    [
        (("IMG_1.HEIC", "application/octet-stream", 150_001), True),
        (("photo", "image/jpeg", 150_001), True),
        (("logo.jpg", "image/jpeg", 150_000), False),
        (("screen.png", "image/png", 5 * MB), False),
        (("IMG_2.MOV", "application/octet-stream", 1_000_001), True),
        (("clip", "video/mp4", 1_000_001), True),
        (("clip.mp4", "video/mp4", 1_000_000), False),
        (("MVI_1.AVI", "video/x-msvideo", 5 * MB), False),
    ],
)
def test_downsize_is_offered_for_big_files_of_the_kinds_it_can_shrink(engine, index, file, offered):
    add_messages(engine, [message(7, files=[file])])
    assert ("downsize" in index.rows(["70"])[0].marks) == offered
    assert Marks(engine).mark(["70"], "downsize").marked == offered  # the same rule, in the database


@pytest.mark.parametrize(
    ("beside", "untouched"),
    [
        (("IMG_1.jpg", "image/jpeg", 200_000), []),
        (("logo.jpg", "image/jpeg", 20_000), ["picture"]),
        (("report.pdf", "application/pdf", 5 * MB), []),
    ],
)
def test_the_estimate_says_when_pictures_beside_a_video_stay_as_they_are(engine, beside, untouched):
    add_messages(engine, [message(7, files=[("clip.mp4", "video/mp4", 5 * MB), beside])])
    assert Marks(engine).estimate(["70"], DownsizeSettings()).untouched == untouched


def test_an_email_made_smaller_and_cleaned_again_was_decided_on_once(marks, engine):
    def cleaned(original, copy):
        about = dict(thread_id="t", labels="[]", date=datetime.now(UTC), sender_name="", sender_address="")
        sizes = dict(subject="", size=1, copy_size=0, files="[]")
        return Cleaned(
            run_id=1, state="cleaned", mark="m", message_id=original, copy_id=copy, **about, **sizes
        )

    with Session(engine) as session:
        session.add(Run(id=1, started_at=datetime.now(UTC), total=1))
        session.flush()
        session.add(cleaned("gone", A))  # A is the smaller copy, which the last scan found
        session.commit()
    marks.mark([A], "keep")
    assert review(engine).reviewed == 1
    with Session(engine) as session:
        session.add(cleaned(A, "newest"))
        session.execute(delete(Message).where(Message.id == A))
        session.commit()
    assert review(engine).reviewed == 1


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("signature", "application/pkcs7-signature"),
        ("smime.p7m", "application/octet-stream"),
        ("SMIME.P7S", "application/octet-stream"),
        ("encrypted.asc", "application/octet-stream"),
    ],
)
def test_signed_emails_cannot_be_cleaned(engine, index, name, kind):
    add_messages(engine, [message(6, files=[photo(), (name, kind, 5000)])])
    [row] = index.rows(["60"])
    assert (row.marks, row.cannot) == (["keep"], "signed")
    marked = Marks(engine).mark(["60"], "remove")
    assert (marked.marked, marked.signed) == (0, 1)


def test_emails_being_cleaned_cannot_be_marked(engine):
    add_messages(engine, EMAILS)
    marks = Marks(engine)
    before = marks.mark([A], "remove")
    assert [work.id for work in marks.start_run(Options())] == [A]
    marked = marks.mark([A, B], "keep")
    assert (marked.marked, marked.running) == (1, 1)
    assert Index(engine, ADDRESS, marks).rows([A])[0].cannot == "running"
    with pytest.raises(CantUndo):
        marks.undo(before.undo)
    marks.end_run()
    assert marks.mark([A], "keep").marked == 1


def test_emails_being_cleaned_are_not_work_for_the_next_run(engine):
    add_messages(engine, EMAILS)
    marks = Marks(engine)
    index = Index(engine, ADDRESS, marks)
    marks.mark([A], "remove")
    marks.start_run(Options())
    marked = marks.mark([B], "remove")
    found = review(engine, marks.running)
    assert marked.queue == found.queue
    assert (found.queue.remove, found.reviewed) == (1, 2)
    assert found.queue.frees == index.rows([B])[0].frees
    assert index.list(ListRequest(view="queue")).ids == [B]
    facets = index.facets(FacetsRequest())
    assert (facets.queued, facets.cleaning) == (1, 1)
    marks.end_run()  # stopped before it got to the email
    assert review(engine, marks.running).queue.remove == 2
    assert index.list(ListRequest(view="queue")).ids == [A, B]


def test_undo_gives_back_mixed_statuses(marks, index):
    marks.mark([A], "keep")
    marks.mark([B], "remove")
    before = statuses(index)
    marked = marks.mark([A, B, C], "remove")
    marks.undo(marked.undo)
    assert statuses(index) == before
    with pytest.raises(CantUndo):
        marks.undo(marked.undo)


def test_only_the_latest_mark_can_be_undone(marks):
    first = marks.mark([A], "keep")
    marks.mark([B], "keep")
    with pytest.raises(CantUndo):
        marks.undo(first.undo)


def test_pressing_a_mark_twice_leaves_the_first_undoable(marks, index):
    first = marks.mark([A], "keep")
    again = marks.mark([A], "keep")
    assert (again.marked, again.undo) == (1, None)
    marks.undo(first.undo)
    assert statuses(index)[A] == "unreviewed"


def test_a_mark_that_marked_nothing_leaves_the_one_before_undoable(marks, index):
    first = marks.mark([A], "keep")
    marks.mark([DRAFT], "remove")
    marks.undo(first.undo)
    assert statuses(index)[A] == "unreviewed"


def test_space_to_free_is_what_gmail_stores(marks, index, engine):
    marks.mark([A], "downsize")
    marks.mark([C], "remove")
    freed = {row.id: row.frees for row in index.rows([A, C, E])}
    # The photo becomes about 310 KB, of which 690 KB less is stored as 78/57 of that. All of the PDF.
    assert freed == {A: 944_210, C: STORED, E: None}
    found = review(engine)
    assert (found.reviewed, found.unreviewed) == (2, 3)
    assert (found.queue.remove, found.queue.downsize) == (1, 1)
    assert found.queue.frees == 944_210 + STORED


def test_only_the_copies_of_downsized_emails_count_as_storage_used_meanwhile(marks, engine, filmed):
    marks.mark([C], "remove")
    assert review(engine).queue.adds == 0
    marks.mark([A, filmed], "downsize", TWO)
    video = 2_500_000 * 78 / 57  # what halving it frees
    copies = (5 * MB - 944_210) + (8 * MB - 944_210 - video)
    assert review(engine).queue.adds == pytest.approx(copies, abs=1)


def test_a_photo_that_would_hardly_get_smaller_frees_nothing(marks, index, engine):
    big = DownsizeSettings(megapixels=4, quality=95)  # about 1.3 MB each, and this one is 1 MB
    marks.mark([A], "downsize", big)
    queue = review(engine).queue
    assert (index.rows([A])[0].frees, queue.frees) == (0, 0)
    assert queue.adds == 0  # it gets no copy


FOUR = DownsizeSettings(megapixels=4)  # about 530 KB a photo, so a photo of 1 MB frees 470,000 * 78 / 57
TWO = DownsizeSettings()  # about 310 KB, which frees 690,000 * 78 / 57


def test_each_email_is_counted_with_its_own_settings(marks, index, engine):
    marks.mark([A], "downsize", FOUR)
    marks.mark([E], "downsize", TWO)
    assert {row.id: (row.downsize, row.frees) for row in index.rows([A, E])} == {
        A: (FOUR, 643_157),
        E: (TWO, 944_210),
    }
    assert review(engine).queue.frees == 643_157 + 944_210


def test_an_estimate_covers_the_emails_that_can_be_downsized_and_marks_none(marks, index):
    estimate = marks.estimate([A, B, C, DRAFT, E], FOUR)
    assert (estimate.emails, estimate.frees, estimate.photo_size) == (2, 2 * 643_157, 530_000)
    assert set(statuses(index).values()) == {"unreviewed"}


def test_an_estimate_gives_the_time_that_ready_to_clean_then_shows(marks, engine):
    add_messages(engine, [message(9, size=1990 * MB, files=[photo()])])
    estimate = marks.estimate(["90"], FOUR)
    assert estimate.days == 7  # 1,989 MB to upload, at 300 MB a day
    marks.mark(["90"], "downsize", FOUR)
    queue = review(engine).queue
    assert (estimate.seconds, estimate.days) == (queue.seconds, queue.days)
    marks.transfers.set(Transfers(percent=95))
    assert marks.estimate(["90"], FOUR).days == marks.review().queue.days == 5  # at 475 MB a day


def test_the_last_copy_of_a_file_is_never_among_the_repeated(engine, index):
    marks = Marks(engine)
    file = ("plan.pdf", "application/pdf", MB)
    day = datetime(2020, 1, 1, tzinfo=UTC)

    def email(uid, thread, files=(file,), **about):
        return message(uid, thread=thread, date=day.replace(day=uid), files=list(files), **about)

    add_messages(
        engine,
        [
            email(1, 7),
            email(2, 7),
            email(3, 7, [file, photo()]),  # the photo is only here
            email(4, 8),  # the same file, in another conversation
            email(5, 9, labels=["\\Draft"]),  # a draft can still be changed or deleted
            email(6, 9),
        ],
    )

    def repeated():
        filters = Filters(repeated=True, status="all")
        assert index.facets(FacetsRequest(filters=Filters(status="all"))).repeated.messages == len(
            index.list(ListRequest(filters=filters)).ids
        )
        return index.list(ListRequest(filters=filters)).ids

    assert repeated() == ["20"]
    marks.mark(["10"], "remove")  # so the copy in the second email is the one to keep
    assert repeated() == []
    marks.mark(["10"], "keep")
    assert repeated() == ["20"]


@pytest.fixture
def filmed(marks, engine):
    add_messages(engine, [message(8, size=8 * MB, files=[photo(), ("a.mov", "video/quicktime", 5 * MB)])])
    return "80"


def test_a_video_is_expected_to_halve_beside_its_photo(marks, index, engine, filmed):
    estimate = marks.estimate([filmed, A], TWO)
    assert (estimate.photos, estimate.videos) == (2, 1)
    video = 2_500_000 * 78 / 57  # at 1080p and Balanced
    assert estimate.frees == pytest.approx(2 * 944_210 + video, abs=1)
    marks.mark([filmed], "downsize", TWO)
    assert index.rows([filmed])[0].frees == pytest.approx(944_210 + video, abs=1)
    assert review(engine).queue.frees == pytest.approx(944_210 + video, abs=1)


def test_the_daily_limits_are_planned_as_if_videos_stayed_as_large(marks, filmed):
    marks.mark([filmed], "downsize", TWO)
    [work] = marks.queued()
    assert work.upload == 8 * MB - 944_210


def test_other_settings_replace_the_ones_before_and_can_be_undone(marks, index):
    marks.mark([A], "downsize", FOUR)
    changed = marks.mark([A], "downsize", TWO)
    assert index.rows([A])[0].downsize == TWO
    marks.undo(changed.undo)
    assert index.rows([A])[0].downsize == FOUR


def test_the_same_settings_again_leave_the_first_mark_undoable(marks, index):
    first = marks.mark([A], "downsize", FOUR)
    assert marks.mark([A], "downsize", FOUR).undo is None
    marks.undo(first.undo)
    assert statuses(index)[A] == "unreviewed"


def test_the_latest_settings_are_offered_after_a_restart(marks, engine):
    marks.mark([A], "downsize", FOUR)
    assert Marks(engine).last_downsize.get() == FOUR


def test_what_needs_no_download_goes_first_then_what_frees_most_for_it(engine):
    marks = Marks(engine)
    add_messages(
        engine,
        [
            message(1, size=20 * MB, files=[photo(5 * MB), ("a.avi", "video/x-msvideo", 9 * MB)]),
            message(2, size=8 * MB, files=[photo(5 * MB)]),
            message(3, size=1 * MB, files=[("a.pdf", "application/pdf", MB // 2)]),
            message(4, size=2 * MB, files=[("b.pdf", "application/pdf", MB)]),
        ],
    )
    marks.mark(["10", "20"], "downsize")
    marks.mark(["30", "40"], "remove")
    assert [work.id for work in marks.queued()] == ["40", "30", "20", "10"]


def test_the_queue_says_what_is_downloaded_and_on_how_many_days(engine):
    marks = Marks(engine)
    many = [message(n, size=20 * MB, files=[("a.pdf", "application/pdf", 14 * MB)]) for n in range(1, 101)]
    add_messages(engine, many)
    marks.mark([m.id for m in many], "remove")
    queue = review(engine).queue
    assert (queue.download, queue.days) == (0, 1)
    marks.options.set(Options(save=True))
    queue = marks.review().queue
    # 2 GB of emails, which travel as 2.7 GB, and their small copies: two days at 1.5 GB a day.
    assert queue.download == pytest.approx(2.8e9, rel=0.05)
    assert queue.days == 2


def test_the_status_filter_counts_with_the_other_filters(marks, index):
    marks.mark([A], "keep")
    marks.mark([B], "remove")
    facets = index.facets(FacetsRequest(filters=Filters(status="keep", kinds=["picture", "video"])))
    assert {c.value: (c.messages, c.size) for c in facets.status} == {
        "unreviewed": (2, 3 * MB),
        "keep": (1, 5 * MB),
        "skipped": (0, 0),
        "failed": (0, 0),
        "all": (4, 12 * MB),
    }
    assert {c.value: c.messages for c in facets.kinds} == {
        "picture": 1,
        "video": 0,
        "document": 1,
        "other": 0,
    }


def test_decisions_outlive_the_index(marks, index, engine):
    marks.mark([A], "keep")
    marks.mark([B], "remove")
    with Session(engine) as session:  # as when Gmail renumbers All Mail
        session.execute(delete(Message))
        session.commit()
    assert review(engine).reviewed == 0  # only emails that are there count
    add_messages(engine, EMAILS)
    assert statuses(index)[A] == "keep"
    assert index.list(ListRequest(view="queue")).ids == [B]


def test_any_number_of_emails_can_be_marked_at_once(marks, engine):
    # More than SQLite takes as separate values in one query.
    ids = [A, B, *(f"gone{n}" for n in range(300_000))]
    assert marks.mark(ids, "remove").marked == 2
    assert len(Index(engine, ADDRESS).list(ListRequest(keep=ids)).ids) == 5
