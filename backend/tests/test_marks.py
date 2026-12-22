import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from gmail_attachment_cleaner import marks as marks_module
from gmail_attachment_cleaner.browse import FacetsRequest, Filters, Index, ListRequest
from gmail_attachment_cleaner.database import Message
from gmail_attachment_cleaner.marks import CantUndo, Marks, review
from gmail_attachment_cleaner.scan import add_messages

from .fakes import ADDRESS, message

MB = 57_000_000 // 57  # stored in Gmail as 78/57 of this
STORED = MB * 78 // 57


def photo(size=MB):
    return ("photo.jpg", "image/jpeg", size)


pytestmark = pytest.mark.usefixtures("downsize_ready")

EMAILS = [
    message(1, size=5 * MB, files=[photo(), ("report.pdf", "application/pdf", MB)]),
    message(2, size=4 * MB, files=[("clip.mov", "video/quicktime", 2 * MB)]),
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
    marked = marks.mark([A, B, C, DRAFT], "downsize")
    assert (marked.marked, marked.drafts, marked.nothing_to_downsize) == (2, 1, 1)
    assert statuses(index) == {A: "downsize", B: "downsize", C: "keep", DRAFT: "unreviewed", E: "unreviewed"}
    nothing = marks.mark([DRAFT], "remove")
    assert (nothing.marked, nothing.drafts, nothing.undo) == (0, 1, None)


def test_each_row_says_which_marks_can_apply(marks, index):
    possible = {row.id: row.marks for row in index.rows([A, B, C, DRAFT])}
    assert possible == {
        A: ["keep", "remove", "downsize"],
        B: ["keep", "remove", "downsize"],
        C: ["keep", "remove"],
        DRAFT: ["keep"],
    }


def test_downsize_is_not_offered_until_it_is_built(marks, index, monkeypatch):
    monkeypatch.setattr(marks_module, "DOWNSIZE_READY", False)
    assert index.rows([A])[0].marks == ["keep", "remove"]
    assert marks.mark([A], "downsize").marked == 0


def test_signed_emails_cannot_be_cleaned(engine, index):
    signature = ("smime.p7s", "application/pkcs7-signature", 5000)
    add_messages(engine, [message(6, files=[photo(), signature])])
    [row] = index.rows(["60"])
    assert (row.marks, row.cannot) == (["keep"], "signed")
    marked = Marks(engine).mark(["60"], "remove")
    assert (marked.marked, marked.signed) == (0, 1)


def test_emails_being_cleaned_cannot_be_marked(engine):
    add_messages(engine, EMAILS)
    marks = Marks(engine)
    before = marks.mark([A], "remove")
    assert marks.start_run() == [A]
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
    marks.start_run()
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
    marks.mark([A, B], "downsize")
    marks.mark([C], "remove")
    freed = {row.id: row.frees for row in index.rows([A, B, C, E])}
    # Half of the photo; nothing for a video, until its settings exist; all of the PDF.
    assert freed == {A: STORED // 2, B: 0, C: STORED, E: None}
    found = review(engine)
    assert (found.reviewed, found.unreviewed) == (3, 2)
    assert (found.queue.remove, found.queue.downsize) == (1, 2)
    assert found.queue.frees == STORED // 2 + STORED


def test_the_status_filter_counts_with_the_other_filters(marks, index):
    marks.mark([A], "keep")
    marks.mark([B], "remove")
    facets = index.facets(FacetsRequest(filters=Filters(status="keep", kinds=["picture", "video"])))
    assert {c.value: (c.messages, c.size) for c in facets.status} == {
        "unreviewed": (2, 3 * MB),
        "keep": (1, 5 * MB),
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
