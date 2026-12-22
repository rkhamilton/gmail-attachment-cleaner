from datetime import datetime

import pytest
from sqlalchemy.orm import Session

from gmail_attachment_cleaner.browse import (
    FacetsRequest,
    Filters,
    Index,
    ListRequest,
    Period,
    Place,
)
from gmail_attachment_cleaner.database import Cleaned, Remembered, Run
from gmail_attachment_cleaner.scan import add_messages

from .fakes import ADDRESS, message

MB = 1_000_000
ME = ("Me", ADDRESS)
PAT = ("Pat Doe", "pat@example.com")
SAM = ("Sam Roe", "sam@example.org")
ANN = ("Ann Lee", "ann@example.org")


def local(year, month=1, day=15) -> datetime:
    """A time in this computer's time zone, as the timeline counts them."""
    return datetime(year, month, day, 12).astimezone()


@pytest.fixture
def index(engine):
    add_messages(
        engine,
        [
            message(
                1, sender=PAT, size=30 * MB, files=[("beach.jpg", "image/jpeg", 29 * MB)], date=local(2019, 3)
            ),
            message(
                2, sender=PAT, size=2 * MB, files=[("report.pdf", "application/pdf", MB)], date=local(2020, 5)
            ),
            message(
                3,
                sender=SAM,
                size=12 * MB,
                files=[("clip.mov", "video/quicktime", 11 * MB), ("notes.txt", "text/plain", 10)],
                labels=["\\Inbox", "Family"],
                date=local(2020, 7),
            ),
            message(
                4,
                sender=ME,
                to=[SAM, ANN],
                size=6 * MB,
                files=[("party.jpg", "image/jpeg", 5 * MB)],
                labels=["\\Sent"],
                date=local(2021, 2),
            ),
            message(5, sender=ME, to=[PAT], size=500_000, labels=["\\Draft"], date=local(2021, 8)),
            message(
                6, sender=ANN, size=100, attachments=0, date=local(2021, 9)
            ),  # no attachments: never listed
        ],
    )
    return Index(engine, ADDRESS)


def ids(index, sort="biggest", **filters) -> list[str]:
    return subjects(index, index.list(ListRequest(filters=Filters(**filters), sort=sort)).ids)


def subjects(index, message_ids) -> list[str]:
    return [row.subject for row in index.rows(message_ids)]


def all_rows(index) -> dict:
    return {row.subject: row for row in index.rows(index.list(ListRequest()).ids)}


def test_list_is_biggest_first_with_sizes(index):
    found = index.list(ListRequest())
    assert subjects(index, found.ids) == ["Message 1", "Message 3", "Message 4", "Message 2", "Message 5"]
    assert found.sizes == [30 * MB, 12 * MB, 6 * MB, 2 * MB, 500_000]


def test_list_can_be_sorted_by_date_or_sender(index):
    assert ids(index, "newest")[0] == "Message 5"
    assert ids(index, "oldest")[0] == "Message 1"
    # By name, then newest first.
    assert ids(index, "sender") == ["Message 5", "Message 4", "Message 2", "Message 1", "Message 3"]


def test_rows_come_in_the_order_asked_for_without_emails_no_longer_there(index):
    assert subjects(index, ["20", "gone", "10"]) == ["Message 2", "Message 1"]


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"kinds": ["video"]}, ["Message 3"]),
        (
            {"kinds": ["picture", "document"]},
            ["Message 1", "Message 3", "Message 4", "Message 2", "Message 5"],
        ),
        ({"sizes": ["over_25"]}, ["Message 1"]),
        ({"sizes": ["10_25", "1_5"]}, ["Message 3", "Message 2"]),
        ({"sizes": ["under_1"]}, ["Message 5"]),
        ({"labels": ["Family"]}, ["Message 3"]),
        ({"people": ["pat@example.com"]}, ["Message 1", "Message 2"]),
        ({"people": ["@EXAMPLE.ORG"]}, ["Message 3"]),
        ({"period": Period(start="2020", end="2020")}, ["Message 3", "Message 2"]),
        ({"period": Period(start="2020-07", end="2021-02")}, ["Message 3", "Message 4"]),
        ({"who": ["me"]}, ["Message 4", "Message 5"]),
        ({"who": ["others"]}, ["Message 1", "Message 3", "Message 2"]),
        ({"who": ["others", "me"]}, ["Message 1", "Message 3", "Message 4", "Message 2", "Message 5"]),
        ({"kinds": ["picture"], "people": ["pat@example.com"]}, ["Message 1"]),
    ],
)
def test_each_filter_narrows_the_list(index, filters, expected):
    assert ids(index, **filters) == expected


def test_who_counts_what_choosing_each_value_would_show(index):
    # Recipients chosen while "Me" is chosen; choosing Others would clear them.
    facets = index.facets(FacetsRequest(filters=Filters(who=["me"], people=["ann@example.org"])))
    assert {c.value: c.messages for c in facets.who} == {"others": 3, "me": 1}


def test_with_only_me_chosen_people_are_the_recipients(index):
    assert ids(index, who=["me"], people=["ann@example.org"]) == ["Message 4"]
    facets = index.facets(FacetsRequest(filters=Filters(who=["me"])))
    assert facets.sent_to
    assert [(c.label, c.messages) for c in facets.people] == [("Ann Lee", 1), ("Sam Roe", 1), ("Pat Doe", 1)]


@pytest.mark.parametrize(
    ("search", "expected"),
    [
        ("beach", ["Message 1"]),  # attachment name
        ("SAM", ["Message 3", "Message 4"]),  # sender, or a recipient
        ("ann@example", ["Message 4"]),  # a recipient's address
        ("message 2", ["Message 2"]),  # every word must match
        ("100%", []),  # wildcards are plain characters
    ],
)
def test_search_matches_people_subjects_and_attachment_names(index, search, expected):
    assert ids(index, search=search) == expected


def test_rows_show_what_the_list_needs(index):
    rows = all_rows(index)
    sent = rows["Message 4"]
    assert sent.from_me and not sent.draft
    assert [p.name for p in sent.recipients] == ["Sam Roe", "Ann Lee"]
    assert sent.recipient_count == 2
    assert rows["Message 5"].draft
    assert not rows["Message 1"].from_me
    video, notes = rows["Message 3"].attachments
    assert (video.name, video.kind, video.thumbnail, video.repeat) == ("clip.mov", "video", None, False)
    assert notes.kind == "document"
    assert rows["Message 1"].text_start is None


def test_attachment_already_in_an_earlier_email_of_the_conversation_is_a_repeat(engine):
    photo = [("photo.jpg", "image/jpeg", 5000), ("other.jpg", "image/jpeg", 10)]
    add_messages(
        engine,
        [
            message(1, files=photo[:1], thread=9, date=local(2020, 1)),
            message(2, files=photo, thread=9, date=local(2020, 2)),  # a reply carrying it again
            message(3, files=photo[:1], thread=8, date=local(2020, 3)),  # another conversation
        ],
    )
    rows = all_rows(Index(engine, ADDRESS))
    assert [a.repeat for a in rows["Message 1"].attachments] == [False]
    assert [a.repeat for a in rows["Message 2"].attachments] == [True, False]
    assert [a.repeat for a in rows["Message 3"].attachments] == [False]


def test_each_panel_counts_what_choosing_a_value_would_show(index):
    facets = index.facets(FacetsRequest(filters=Filters(kinds=["picture"], who=["others"])))
    # The File type panel leaves its own filter out, so it shows every kind among others' emails.
    assert {c.value: c.messages for c in facets.kinds} == {
        "picture": 1,
        "video": 1,
        "document": 2,
        "other": 0,
    }
    # The other panels count only pictures from others.
    assert {c.value: c.messages for c in facets.who} == {"others": 1, "me": 2}
    assert {c.value: (c.messages, c.size) for c in facets.sizes}["over_25"] == (1, 30 * MB)
    assert [c.value for c in facets.years] == ["2019"]


def test_labels_use_gmail_names_with_gmail_s_own_first(index):
    facets = index.facets(FacetsRequest())
    assert [c.label for c in facets.labels] == ["Inbox", "Sent", "Drafts", "Family"]  # as in Gmail's sidebar


def test_timeline_has_years_and_the_months_of_a_chosen_year(index):
    facets = index.facets(
        FacetsRequest(filters=Filters(period=Period(start="2020", end="2020")), year="2020")
    )
    assert [(c.value, c.messages) for c in facets.years] == [("2019", 1), ("2020", 2), ("2021", 2)]
    assert [(c.value, c.messages) for c in facets.months] == [("2020-05", 1), ("2020-07", 1)]


def test_people_are_biggest_first_by_person_or_domain_with_more_to_show(index):
    people = index.facets(FacetsRequest(people_limit=2))
    assert [(c.label, c.messages) for c in people.people] == [("Pat Doe", 2), ("Sam Roe", 1)]
    assert people.more_people
    domains = index.facets(FacetsRequest(people_by="domains"))
    assert [c.value for c in domains.people] == ["@example.com", "@example.org"]
    found = index.facets(FacetsRequest(people_find="sam"))
    assert [c.label for c in found.people] == ["Sam Roe"]


def test_people_chosen_stay_listed_with_their_names_even_with_no_emails_left(engine, index):
    chosen = Filters(people=[SAM[1], "gone@example.net"])
    with Session(engine) as session:
        run = Run(started_at=local(2026), total=1)
        session.add(run)
        session.flush()
        session.add(cleaned_from(run, "Una Gone", "Gone@example.net"))
        session.commit()
    facets = index.facets(FacetsRequest(filters=chosen, people_limit=1))
    assert [(c.label, c.messages) for c in facets.people] == [("Pat Doe", 2), ("Sam Roe", 1), ("Una Gone", 0)]
    assert facets.cleaned == 1
    finding = index.facets(FacetsRequest(filters=chosen, people_find="pat"))
    assert [(c.label, c.messages) for c in finding.people] == [
        ("Pat Doe", 2),
        ("Sam Roe", 1),
        ("Una Gone", 0),
    ]
    assert index.facets(FacetsRequest()).cleaned == 0
    by_domain = index.facets(FacetsRequest(filters=chosen, people_by="domains"))
    assert [c.value for c in by_domain.people] == ["@example.com", "@example.org"]


def cleaned_from(run, name, address) -> Cleaned:
    return Cleaned(
        run_id=run.id,
        state="cleaned",
        mark="m",
        message_id="x",
        thread_id="x",
        labels="[]",
        date=local(2020),
        sender_name=name,
        sender_address=address,
        subject="Old",
        size=9,
        copy_size=1,
        files="[]",
        cleaned_at=local(2026),
    )


def test_a_place_saved_with_choices_the_app_no_longer_has_starts_afresh(engine, index):
    with Session(engine) as session:
        session.add(Remembered(key="place", value='{"thumbnail_size": "medium"}'))
        session.commit()
    assert index.place() == Place()


def test_a_view_saved_before_statuses_shows_unreviewed(index):
    assert Filters.model_validate_json('{"kinds": ["video"]}').status == "unreviewed"


def test_a_row_says_how_many_other_emails_its_conversation_has(engine):
    add_messages(
        engine,
        [
            message(1, thread=9, date=local(2020, 3)),
            message(2, thread=9, date=local(2020, 1)),
            message(3, thread=9, attachments=0),  # nothing attached: not counted
            message(4),
        ],
    )
    index = Index(engine, ADDRESS)
    rows = all_rows(index)
    assert [rows[f"Message {n}"].conversation for n in (1, 2, 4)] == [1, 1, 0]
    # Oldest first.
    assert subjects(index, index.conversation("90").ids) == ["Message 2", "Message 1"]


def test_saved_views_can_be_named_renamed_and_deleted(index):
    view = index.save_view(" Big videos ", Filters(kinds=["video"], sizes=["over_25"]))
    assert [(v.name, v.filters.kinds) for v in index.views()] == [("Big videos", ["video"])]
    index.rename_view(view.id, "Videos")
    assert [v.name for v in index.views()] == ["Videos"]
    index.delete_view(view.id)
    assert index.views() == []


def test_the_place_in_the_app_is_remembered(index):
    assert index.place() == Place()
    place = Place(filters=Filters(search="beach"), sort="newest", thumbnail_size="large", first_email="40")
    index.save_place(place)
    assert index.place() == place
