"""Making photos smaller and saving files, for real, on the test account. Then undoing a few.

    uv run pytest -m live tests/live/test_live_downsizing.py -s

Needs the app closed, but signed in to the test account, and real photos in scratch/test-mailbox/photos (see
PHOTOS). It adds 14 emails, cleans one first, then the rest, and compares every copy with what was sent. It
stops at the first difference. Originals only go to Trash. It takes under 5,000 units, about 30 MB up and
50 MB down.

What isn't undone is left cleaned, to look at in Gmail. `python -m tests.live.mailbox clear` removes it all.
"""

import base64
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from email.message import EmailMessage, Message
from email.utils import format_datetime, make_msgid
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from gmail_attachment_cleaner.database import Cleaned, open_database
from gmail_attachment_cleaner.database import Message as Indexed
from gmail_attachment_cleaner.gmail import Gmail, as_sent, send_to_google
from gmail_attachment_cleaner.google import Key, RealGoogle
from gmail_attachment_cleaner.marks import Marks
from gmail_attachment_cleaner.options import DownsizeSettings, Options
from gmail_attachment_cleaner.reader import GmailReader
from gmail_attachment_cleaner.runner import Runner
from gmail_attachment_cleaner.scan import Turns
from gmail_attachment_cleaner.shrink import LeftAlone, shrink
from gmail_attachment_cleaner.storage import hold

from ..pictures import jpeg
from . import mailbox
from .test_live_run import finish, header_lines
from .test_live_scan import pause_file, run_scan

pytestmark = [pytest.mark.live, pytest.mark.timeout(560)]

FOLDER = mailbox.PRIVATE / "photos"
PHOTOS = {  # name in the folder to name in the emails
    "iphone.heic": "IMG_1042.HEIC",
    "iphone-small.heic": "beach.heic",
    "iphone-edited.heic": "crop.heic",
    "iphone.jpg": "IMG_0931.jpg",
    "iphone-2.jpg": "IMG_0932.JPG",
    "android.jpg": "20230402_120000.jpg",
    "canon.jpg": "DSC_0001.jpg",
    "canon-2.jpg": "DSC_0002.jpg",
    "phone.jpg": "Été à la plage.jpg",
}
MEGAPIXELS, QUALITY = 2, 80
MOST_UNITS, MOST_UP = 5000, 35_000_000
DOWNSIZE = [f"Smaller {n}" for n in range(1, 9)]
REMOVE = [f"Saved {n}" for n in range(1, 7)]
RUNS = [  # emails, what to do, and whether to save first. One email goes first, in case something is wrong.
    (DOWNSIZE[:1], "downsize", False),
    (DOWNSIZE[1:4], "downsize", False),
    (DOWNSIZE[4:], "downsize", True),
    (REMOVE[:1], "remove", True),
    (REMOVE[1:], "remove", True),
]
UNDO = ["Smaller 2", "Smaller 5", "Saved 1", "Saved 2"]

type Sent = dict[str, tuple[bytes, list[str]]]  # by the start of the subject: the email, and its labels


def emails(address: str) -> Sent:
    missing = [name for name in PHOTOS if not (FOLDER / name).exists()]
    if missing:
        pytest.skip(f"put real photos in {FOLDER}: {', '.join(missing)}")
    maker = mailbox.Maker(5, address)

    def photo(name: str) -> tuple[str, str, bytes]:
        kind = "image/heic" if name.endswith("heic") else "image/jpeg"
        return PHOTOS[name], kind, (FOLDER / name).read_bytes()

    def email(
        subject: str, about: str, files=(), sender=("Ana García", "ana.garcia@family.example.net"), **more
    ):
        date = datetime.now(UTC).replace(microsecond=0) - timedelta(days=3, hours=len(made))
        raw, _ = maker.message(subject=f"{subject}: {about}", sender=sender, date=date, files=files, **more)
        made[subject] = raw, ["INBOX", *more_labels.get(subject, [])]

    made: Sent = {}
    more_labels = {"Smaller 1": ["UNREAD", "STARRED"], "Smaller 7": ["IMPORTANT", "CATEGORY_UPDATES"]}
    forwarded, _ = maker.message(
        subject="An older email",
        sender=mailbox.PEOPLE[0],
        date=datetime(2015, 5, 5, tzinfo=UTC),
        files=[maker.pdf("inside.pdf")],
    )
    small = "logo.jpg", "image/jpeg", jpeg(200, 100)
    pdf = maker.pdf("Contract.pdf")
    latin = "notes.txt", "application/x-latin", "Déjà vu à la crème\n".encode("latin-1") * 20

    email("Smaller 1", "a photo from an iPhone", [photo("iphone.heic")])
    email(
        "Smaller 2",
        "a photo in the text and one attached",
        [photo("canon.jpg")],
        inline=[photo("android.jpg")],
    )
    email("Smaller 3", "a photo, a drawing and a PDF", [photo("iphone.jpg"), maker.png("plan.png"), pdf])
    email("Smaller 4", "a photo and a video", [photo("iphone-small.heic"), maker.video("clip.mp4")])
    email("Smaller 5", "a photo and an attached email", [photo("iphone-edited.heic")], forward=forwarded)
    email("Smaller 6", "a photo and a text file that isn't UTF-8", [photo("canon-2.jpg"), latin])
    raw, labels = made["Smaller 6"]
    made["Smaller 6"] = raw.replace(b"application/x-latin", b'text/plain; charset="iso-8859-1"'), labels
    email("Smaller 7", "a photo and a small one", [photo("phone.jpg"), small])
    unhelpful = jpeg(1400, 1400, quality=60, grainy=True)
    email("Smaller 8", "a photo that wouldn't get smaller", [("tight.jpg", "image/jpeg", unhelpful)])

    email("Saved 1", "a photo and a PDF", [photo("iphone-2.jpg"), pdf])
    email("Saved 2", "a photo in the text and an email", inline=[photo("canon.jpg")], forward=forwarded)
    email("Saved 3", "a photo without a name", [(None, "image/jpeg", photo("canon-2.jpg")[2]), small])
    only = EmailMessage()
    only["From"], only["To"], only["Subject"] = (
        "Photo Lab <orders@photolab.example.com>",
        address,
        "Saved 4: a file",
    )
    only["Date"] = format_datetime(datetime.now(UTC) - timedelta(days=4))
    only["Message-ID"] = make_msgid(domain="test-mailbox.example")
    only[mailbox.MARK_HEADER] = "gmail-attachment-cleaner"
    only.set_content(pdf[2], "application", "pdf", filename="only.pdf")
    made["Saved 4"] = only.as_bytes(policy=policy.SMTP), ["INBOX"]
    email("Saved 5", "the same file twice", [pdf, (f"Copy of {pdf[0]}", *pdf[1:]), small])
    email("Saved 6", "one I sent", [photo("phone.jpg")], sender=("Me", address))
    made["Saved 6"] = made["Saved 6"][0], ["SENT"]
    assert list(made) == DOWNSIZE + REMOVE
    return made


# Comparing. Emails are read with Python's email library, not the app's code.


def files(message: Message) -> list[tuple[str | None, str, str | None, bytes]]:
    """Name, type, content ID and contents of every file. An attached email counts as one file."""
    if message.get_content_type() == "message/rfc822":
        attached = message.get_payload(0).as_bytes()
        if message["Content-Transfer-Encoding"] == "base64":  # as Python sends it, but doesn't read it
            attached = base64.b64decode(attached)
        return [(message.get_filename(), "message/rfc822", message["Content-ID"], attached)]
    if message.is_multipart():
        return [file for part in message.get_payload() for file in files(part)]
    if message.get_content_maintype() == "text" and not message.get_filename():
        return []
    data = message.get_payload(decode=True)
    return [(message.get_filename(), message.get_content_type(), message["Content-ID"], data)]


def words(message: Message) -> str:
    """The message's own plain text, without that of an email attached to it."""
    if message.get_content_maintype() == "multipart":
        return "\n".join(filter(None, map(words, message.get_payload())))
    if message.get_content_type() != "text/plain" or message.get_filename():
        return ""
    text = message.get_payload(decode=True).decode(message.get_content_charset() or "ascii")
    return text.replace("\r\n", "\n")


def smaller(file):
    """What a file should have become: the photo as the app makes it, or itself."""
    name, kind, cid, data = file
    if kind not in ("image/jpeg", "image/heic") or len(data) <= 150_000:
        return file
    if kind == "image/heic":
        name = str(Path(name).with_suffix(".jpg"))
    try:
        return name, "image/jpeg", cid, shrink(data, MEGAPIXELS, QUALITY)
    except LeftAlone:
        return file


def as_saved(email: bool, data: bytes) -> bytes:
    """A file's contents, to compare. Python's library changes an attached email's line endings."""
    return data.replace(b"\r\n", b"\n").strip() if email else data


def problems_with(original: bytes, copy: bytes, action: str, become=smaller) -> list[str]:
    was, now = message_from_bytes(original), message_from_bytes(copy)
    had, has = files(was), files(now)
    wanted = [become(file) for file in had] if action == "downsize" else []
    problems = []
    if has != wanted:
        brief = [[(n, k, c, len(d)) for n, k, c, d in some] for some in (wanted, has)]
        problems.append(f"files should be {brief[0]}, and are {brief[1]}")
    old, new = (header_lines(raw.partition(b"\r\n\r\n")[0] + b"\r\n") for raw in (original, copy))
    if [line for line in new if line in old] != old:
        problems.append(f"header lines are missing: {[line for line in old if line not in new]}")
    before, after = words(was).strip(), words(now)
    if before not in after:
        problems.append(f"the text changed: {after!r}")
    if action == "downsize":  # the note gives the names they have now
        changed = [b[0] for a, b in zip(had, wanted, strict=True) if a != b]
    else:
        changed = [name for name, *_ in had]
    problems += [f"the note doesn't name {name}" for name in changed if name and name not in after]
    return problems


@contextmanager
def the_test_account():
    if not mailbox.load_manifest():
        pytest.skip("the test account has no test messages yet: run `python -m tests.live.mailbox fill`")
    tool = mailbox.Gmail()  # stops unless it is signed in to the test account
    lock = hold(tool.storage.lock_file)
    if lock is None:
        pytest.fail("close the app first")
    try:
        yield tool
    finally:
        lock.close()


def connect(tool: mailbox.Gmail, down: int, up: int) -> tuple[Gmail, GmailReader]:
    """The app's connections, if Google allows this much more today.

    They use the app's own records of what it used and of any pause, so the test and the app share one
    allowance.
    """
    key = Key.parse(tool.storage.key_file(tool.address).read_bytes())
    token = RealGoogle().access_token(key, tool.storage.refresh_token(tool.address))
    gmail = Gmail(send_to_google, lambda: token, tool.storage.account_dir(tool.address))
    reader = GmailReader(tool.open_imap, pause_file(tool))
    if gmail.paused_until or reader.paused_until:
        pytest.fail("the app is keeping to a pause Google asked for")
    gmail.check_allowance(down, up)
    return gmail, reader


def test_downsize_save_and_undo(tmp_path):
    with the_test_account() as tool:
        downsize_save_and_undo(tool, tmp_path)


def add(tool: mailbox.Gmail, gmail: Gmail, sent: Sent) -> dict[str, dict]:
    """Add the emails, counted in the app's record of its use. Returns what Gmail says about each."""
    mark = tool.label_ids()[mailbox.MARK_LABEL]
    was = {}
    for subject, (raw, labels) in sent.items():
        gmail.wait_for_room(25)
        gmail.usage.record(25, len(raw), 0, gmail.clock())
        was[subject] = tool.insert(raw, [mark, *labels])
    return was


def downsize_save_and_undo(tool: mailbox.Gmail, tmp_path) -> None:
    sent = emails(tool.address)
    size = sum(len(raw) for raw, _ in sent.values())
    assert size < MOST_UP * 3 // 4, f"{size / 1e6:.0f} MB is too much to add"
    gmail, reader = connect(tool, as_sent(size) * 3, MOST_UP)

    was = add(tool, gmail, sent)
    ids = {subject: added["id"] for subject, added in was.items()}
    print(f"\nAdded {len(ids)} emails, {size / 1e6:.1f} MB")

    database = tmp_path / "index.sqlite3"
    run_scan(database, tool)
    engine = open_database(database)
    with Session(engine) as session:
        found = set(session.scalars(select(Indexed.id).where(Indexed.id.in_(ids.values()))))
    assert found == set(ids.values()), "the scan missed some"

    marks = Marks(engine)
    runner = Runner(engine, reader, gmail, marks, Turns())
    folder = tmp_path / "Saved"
    folder.mkdir()
    settings = DownsizeSettings(megapixels=MEGAPIXELS, quality=QUALITY)
    rows: dict[str, Cleaned] = {}

    def clean(subjects: list[str], action: str, save: bool) -> None:
        marks.options.set(Options(save=save, folder=str(folder)))
        marked = marks.mark([ids[s] for s in subjects], action, settings if action == "downsize" else None)
        assert marked.marked == len(subjects), marked
        runner.run()
        print(f"{action} {', '.join(subjects)}: {finish(runner)}")
        problems = []
        with Session(engine) as session:
            by_id = {row.message_id: row for row in session.scalars(select(Cleaned))}
            session.expunge_all()
        for subject in subjects:
            row = rows[subject] = by_id[ids[subject]]
            expected = "kept" if subject == "Smaller 8" else "cleaned"
            if row.state != expected:
                problems.append(f"{subject}: {row.state} ({row.reason})")
            if row.state != "cleaned":
                continue
            assert gmail.usage.total < MOST_UNITS - 300, "too many units"
            info, copy = gmail.raw(row.copy_id, row.copy_size)
            before = was[subject]
            if info.labels != set(before["labelIds"]) or info.thread_id != before["threadId"]:
                problems.append(f"{subject}: was {before}, and the copy is {info}")
            problems += [f"{subject}: {p}" for p in problems_with(sent[subject][0], copy, action)]
        assert not problems, "\n".join(problems)

    try:
        for subjects, action, save in RUNS:
            clean(subjects, action, save)

        trash = gmail.trashed()
        assert {s for s, i in ids.items() if i not in trash} == {"Smaller 8"}

        saved = [path for path in folder.rglob("*") if path.is_file()]
        print("Saved:", *sorted(str(path.relative_to(folder)) for path in saved), sep="\n  ")
        taken = []
        for subject in [s for subjects, _, save in RUNS if save for s in subjects]:
            had = files(message_from_bytes(sent[subject][0]))
            taken += [f for f in had if subject in REMOVE or smaller(f) != f]
        contents = {as_saved(path.suffix == ".eml", path.read_bytes()) for path in saved}
        assert contents == {as_saved(kind == "message/rfc822", data) for _, kind, _, data in taken}

        for subject in UNDO:
            assert gmail.usage.total < MOST_UNITS - 200, "too many units"
            runner.undo(cleaned_id=rows[subject].id)
            assert finish(runner).failed == 0, subject
            info = gmail.info(ids[subject])
            assert info.labels == set(was[subject]["labelIds"]), subject
        trash = gmail.trashed()
        for subject in UNDO:
            assert rows[subject].copy_id in trash and ids[subject] not in trash
        print(f"Undone: {', '.join(UNDO)}. The rest are left cleaned, to look at.")
    finally:
        used = gmail.usage
        print(f"Used {used.total} units and {reader.received / 1e6:.2f} MB over IMAP")
        print(f"Today: {sum(n for _, n in used.downloads) / 1e6:.0f} MB down, ", end="")
        print(f"{sum(n for _, n in used.uploads) / 1e6:.0f} MB up over the API")
        runner.close()
        reader.close()
        engine.dispose()
