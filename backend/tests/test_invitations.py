"""Meeting invitations are neither listed nor touched, whatever is done to the files beside them."""

from base64 import b64encode, encodebytes
from dataclasses import replace

import pytest
from sqlalchemy import text

from gmail_attachment_cleaner.browse import Filters, Index, ListRequest
from gmail_attachment_cleaner.compare import lost
from gmail_attachment_cleaner.database import open_database
from gmail_attachment_cleaner.email_parts import Email, sections, split
from gmail_attachment_cleaner.imap import START, Section
from gmail_attachment_cleaner.options import DownsizeSettings
from gmail_attachment_cleaner.rebuild import Smaller, with_smaller, without_attachments
from gmail_attachment_cleaner.safety import CannotRebuild

from .emails import HEADERS, as_imap, crlf, whole
from .fakes import ADDRESS, FakeGmail, message
from .pictures import jpeg
from .test_database import database_at
from .test_scan import Run

# Longer than what may be missing from an email's parts before the app refuses it.
EVENT = "BEGIN:VCALENDAR\nSUMMARY:Lunch=20\n" + "X-ODD:  1\n" * 20 + "END:VCALENDAR\n"
ENCODED = b64encode(EVENT.encode()).decode() + "\n"
BESIDE = f"Content-Type: text/calendar; charset=UTF-8;  method=REQUEST\nX-Odd:   yes\n\n{EVENT}"
BESIDE_ENCODED = BESIDE.replace(EVENT, ENCODED).replace("X-Odd:   yes", "Content-Transfer-Encoding: base64")
FILE = f"""Content-Type: application/ics; name="invite.ics"
Content-Disposition: attachment; filename="invite.ics"
Content-Transfer-Encoding: base64
X-Attachment-Id: f_9

{ENCODED}"""
PHOTO = """Content-Type: image/jpeg; name="dog.jpg"
Content-Disposition: attachment; filename="dog.jpg"
Content-Transfer-Encoding: base64

QUJDRA==
"""


def group(kind: str, edge: str, *parts: str) -> str:
    inside = "".join(f"--{edge}\n{part}" for part in parts)
    return f'Content-Type: multipart/{kind}; boundary="{edge}"\n\n{inside}--{edge}--\n'


def versions(*more: str) -> str:
    """The message as plain text and as HTML, and what is beside them."""
    texts = (f"Content-Type: text/{kind}; charset=utf-8\n\nLunch?\n" for kind in ("plain", "html"))
    return group("alternative", "A", *texts, *more)


def email(*parts: str) -> bytes:
    return crlf(HEADERS + group("mixed", "B", *parts))


def cleaned(raw: bytes, make: str, photo: str):
    """The email as the app reads it for this, and its copy."""
    if make == "downsize":
        original = whole(raw)
        return original, with_smaller(original, {photo: Smaller(b"a smaller dog", 9000)}, "abc")
    original = as_imap(raw)
    asked = [*sections(original.outline), START]
    original = replace(original, parts={section: original.parts[section] for section in asked})
    return original, without_attachments(original, "abc")


@pytest.mark.parametrize("make", ["remove", "downsize"])
@pytest.mark.parametrize(
    ("parts", "invitations"),
    [
        ([versions(BESIDE), PHOTO], ["1.3"]),
        ([versions(BESIDE_ENCODED), PHOTO], ["1.3"]),
        ([versions(BESIDE), FILE, PHOTO], ["1.3", "2"]),  # as Google sends it
        ([versions(), FILE, PHOTO], ["2"]),
        ([FILE, PHOTO], ["1"]),
    ],
    ids=["beside-the-text", "beside-the-text-in-base64", "both", "a-file", "without-text"],
)
def test_an_invitation_stays_byte_for_byte(parts, invitations, make):
    raw = email(*parts)
    original, built = cleaned(raw, make, str(len(parts)))
    assert original.arrived_whole() if make == "remove" else original.agrees()
    assert lost(original, built) is None
    before, after = split(raw), split(built.raw)
    for part in invitations:
        assert after[Section(f"{part}.MIME")] == before[Section(f"{part}.MIME")]
        assert after[Section(part)] == before[Section(part)]
    assert built.raw.count(b"calendar") + built.raw.count(b"application/ics") == len(invitations)
    assert [file.name for file in built.files] == ["dog.jpg"]
    assert "dog.jpg" in built.text and "VCALENDAR" not in built.text


@pytest.mark.parametrize("make", ["remove", "downsize"])
@pytest.mark.parametrize(
    ("old", "new", "what"),
    [
        (b"SUMMARY:Lunch", b"SUMMARY:Bunch", "untouched"),
        (b"END:VCALENDAR", b"END:VCALENDAR\r\n[Attachments removed:\r\ndog.jpg (1 KB)]", "untouched"),
        (b"  method=REQUEST", b"", "untouched"),
        (b"--A\r\n" + crlf(BESIDE), b"", "parts"),
    ],
    ids=["another-word", "a-note", "less-in-its-header", "gone"],
)
def test_an_invitation_that_changed_or_is_gone_is_noticed(old, new, what, make):
    original, built = cleaned(email(versions(BESIDE), PHOTO), make, "2")
    assert old in built.raw
    assert lost(original, replace(built, raw=built.raw.replace(old, new))) == what


def test_an_invitation_missing_from_what_gmail_sent_is_refused():
    original = as_imap(email(versions(BESIDE), PHOTO))
    del original.parts[Section("1.3")]
    assert refusal(original) == "unreadable"


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (crlf(HEADERS + FILE), "nothing"),
        (email(versions(BESIDE), FILE), "nothing"),
        # The message itself, which an old program gave a file name. The invitation doesn't count as text.
        (email('Content-Type: text/plain; name="msg.txt"\n\nDear Pat\n', BESIDE), "only_text"),
    ],
    ids=["only-an-invitation", "text-and-invitations", "the-only-text-is-a-file"],
)
def test_nothing_is_removed_from_an_email_for_its_invitation(raw, reason):
    assert refusal(as_imap(raw)) == reason


def refusal(original: Email) -> str:
    with pytest.raises(CannotRebuild) as refused:
        without_attachments(original, "abc")
    return refused.value.reason


# In the app

INVITE = ("invite.ics", "text/calendar", 400)
PICTURE = ("dog.jpg", "image/jpeg", 2_000_000)
STORED = encodebytes(EVENT.encode()).replace(b"\n", b"\r\n").strip()
PIXELS = encodebytes(jpeg(1200, 1000, quality=95, grainy=True)).replace(b"\n", b"\r\n").strip()


def test_an_email_whose_only_file_is_an_invitation_is_not_listed(engine):
    Run(engine, FakeGmail([message(1, files=[INVITE]), message(2, files=[INVITE, PICTURE])])).scan()
    index = Index(engine, ADDRESS)
    assert index.list(ListRequest(filters=Filters(status="all"))).ids == ["20"]
    assert [tile.name for tile in index.rows(["20"])[0].attachments] == ["dog.jpg"]


# The update of an index in which invitations are files

MAILBOX = [
    message(1, size=3_000_000, files=[PICTURE, INVITE]),
    message(2, size=3_000_000, files=[PICTURE, ("INVITE.ICS", "application/octet-stream", 400)]),
    message(3, size=9000, files=[("", "application/ics", 400)]),
    message(4, size=9000, files=[("basics", "application/pdf", 5000)]),
    message(5, size=9000, files=[("a.pdf", "application/pdf", 5000)]),
]
CONTENTS = {1: {"2": PIXELS, "3": STORED}, 2: {"2": PIXELS, "3": STORED}, 3: {"2": STORED}}
REMOVED, DOWNSIZED, ONLY, KEPT, UNDECIDED = "10", "20", "30", "40", "50"


@pytest.fixture
def before_the_update(tmp_path):
    """The database that the `engine` fixture then opens, and so updates. Returns what no scan can restore."""
    with database_at(tmp_path, "a1b6d9305c7e") as connection:

        def insert(table: str, **values) -> None:
            names, places = ", ".join(values), ", ".join(f":{name}" for name in values)
            connection.execute(text(f"INSERT INTO {table} ({names}) VALUES ({places})"), values)

        when = "2026-12-01 00:00:00"
        for m in MAILBOX:
            about = {"thread_id": m.thread_id, "sender_name": "Pat", "sender_address": "pat@example.com"}
            about |= {"subject": "", "text_start": "Hello from me"}
            insert("messages", id=m.id, uid=m.uid, date=when, size=m.size, read=0, **about)
            insert("message_labels", message_id=m.id, label="\\Inbox")
            for a in m.attachments:
                about = {"content_type": a.content_type, "kind": "other", "size": a.size, "inline": 0}
                insert("attachments", message_id=m.id, part=a.part, name=a.name, encoding="base64", **about)
            insert("text_parts", message_id=m.id, part="1", subtype="plain", charset="", encoding="", size=9)
        settings = DownsizeSettings(megapixels=1).model_dump_json()
        for message_id, status in [
            (REMOVED, "remove"),
            (DOWNSIZED, "downsize"),
            (ONLY, "remove"),
            (KEPT, "keep"),
            ("gone", "keep"),  # not in the index now
        ]:
            chosen = settings if status == "downsize" else None
            insert("decisions", message_id=message_id, status=status, marked_at=when, settings=chosen)
        insert("runs", id=1, started_at=when, finished_at=when, ended="finished", total=1)
        about = {"thread_id": "t", "labels": "[]", "date": when, "sender_name": "", "sender_address": ""}
        about |= {"subject": "", "size": 9, "copy_size": 1, "files": '[["invite.ics", 400]]'}
        insert("cleaned", run_id=1, state="cleaned", mark="m", message_id="old", copy_id="new", **about)
        facts = {"content_type": "text/calendar", "kind": "other", "size": 4, "stored": 5, "inline": 0}
        insert("file_facts", message_id="old", part="2", name="invite.ics", **facts)
        insert("scans", started_at=when, finished_at=when, uidvalidity=1, highest_modseq=100)
        found = kept(connection)
    return found


def kept(connection) -> dict[str, list]:
    tables = ("decisions", "runs", "cleaned", "file_facts", "scans", "message_labels")
    return {table: connection.execute(text(f"SELECT * FROM {table}")).all() for table in tables}


def test_the_update_takes_only_invitations_out_of_the_index(before_the_update, engine):
    with engine.connect() as connection:
        assert kept(connection) == before_the_update
        files = connection.execute(text("SELECT message_id, part FROM attachments ORDER BY id")).all()
        emails = connection.execute(text("SELECT id FROM messages WHERE text_start = 'Hello from me'")).all()
    assert files == [(REMOVED, "2"), (DOWNSIZED, "2"), (KEPT, "2"), (UNDECIDED, "2")]
    assert len(emails) == len(MAILBOX)


def test_no_email_is_read_again_after_the_update(before_the_update, engine):
    gmail = FakeGmail(MAILBOX)
    Run(engine, gmail).scan()
    assert (gmail.fetched, gmail.part_requests, gmail.label_requests) == ([], [], 0)
    index = Index(engine, ADDRESS)
    assert index.list(ListRequest(filters=Filters(status="all"))).ids == [REMOVED, DOWNSIZED, KEPT, UNDECIDED]


def test_what_was_ready_to_clean_before_the_update_is_cleaned(before_the_update, start_app):
    app = start_app(MAILBOX, CONTENTS, indexed=True)
    assert app.queue() == [REMOVED, DOWNSIZED]  # not the one that has nothing left to clean
    app.runner.run()
    ended = app.done()
    assert (ended.ended, ended.done, ended.failed) == ("finished", 2, 0)
    app.check_one_of_each()
    for original in (REMOVED, DOWNSIZED):
        [copy] = app.copies(original)
        assert b'filename="' + (b"invite.ics" if original == REMOVED else b"INVITE.ICS") in copy.raw
        assert STORED in copy.raw


def test_the_start_of_an_invitation_is_no_longer_shown_as_the_message(tmp_path):
    """An invitation without a name counted as text, and was shown if there was no plain text before it."""
    texts = {
        "a": ["calendar"],
        "b": ["calendar", "html"],
        "c": ["html", "calendar"],
        "d": ["calendar", "plain"],
    }
    row = "(:id, :uid, 't', '2020-01-01', '', 'x@y', '', 1, 0, 'Shown')"
    with database_at(tmp_path, "a1b6d9305c7e") as connection:
        for uid, (message_id, kinds) in enumerate(texts.items()):
            connection.execute(text(f"INSERT INTO messages VALUES {row}"), {"id": message_id, "uid": uid})
            for n, kind in enumerate(kinds, 1):
                connection.execute(
                    text(
                        "INSERT INTO text_parts (message_id, part, subtype, charset, encoding, size)"
                        " VALUES (:id, :part, :kind, '', '', 9)"
                    ),
                    {"id": message_id, "part": str(n), "kind": kind},
                )
    engine = open_database(tmp_path / "index.sqlite3")
    with engine.connect() as connection:
        shown = connection.execute(text("SELECT id, text_start FROM messages ORDER BY id")).all()
        left = connection.execute(text("SELECT message_id, subtype FROM text_parts ORDER BY id")).all()
    engine.dispose()
    assert shown == [("a", None), ("b", None), ("c", "Shown"), ("d", "Shown")]
    assert left == [("b", "html"), ("c", "html"), ("d", "plain")]
