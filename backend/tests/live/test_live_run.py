"""Cleaning about 20 of the test account's made-up emails for real, and undoing half of them.

    uv run pytest -m live tests/live/test_live_run.py -s

Needs the app closed, but signed in to the test account, and the test mailbox tool's messages. It cleans one
email first, then a few at a time, and compares each with what Gmail had before; it stops at the first
difference. Originals only go to Trash. It takes about 5,000 units, a few KB up and a few MB down.

The other half is left cleaned, to look at in Gmail. `python -m tests.live.mailbox clear` removes everything.
"""

import base64
import html
import re
import time
from datetime import UTC, datetime, timedelta
from email import message_from_bytes
from email.header import Header
from email.utils import format_datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from gmail_attachment_cleaner.database import Cleaned, Message, open_database
from gmail_attachment_cleaner.email_parts import MARKER, sections
from gmail_attachment_cleaner.gmail import Gmail, send_to_google
from gmail_attachment_cleaner.google import Key, RealGoogle
from gmail_attachment_cleaner.imap import Outline, Section
from gmail_attachment_cleaner.marks import Marks
from gmail_attachment_cleaner.reader import GmailReader, Priority
from gmail_attachment_cleaner.runner import Runner
from gmail_attachment_cleaner.scan import Turns

from . import mailbox
from .test_live_scan import pause_file, run_scan

pytestmark = [pytest.mark.live, pytest.mark.timeout(480)]

LONGEST = 200  # seconds for one run or undo: a full minute's allowance may have to pass first
FROM_THE_MAILBOX = [
    *("Documents 1", "Documents 14", "Newsletter 4", "Mixed 3", "Video from the weekend 1"),
    *("Fwd: Original 3", "Sent by me 1", "Photos 2", "Party photos 2", "Re: Party photos 2"),
]


# Unusual emails, written out byte by byte


PDF = base64.encodebytes(b"%PDF-1.4 " + b"made up " * 300).replace(b"\n", b"\r\n")


def _file(name: str = 'filename="report.pdf"') -> bytes:
    head = f"Content-Type: application/pdf\r\nContent-Disposition: attachment; {name}\r\n"
    return head.encode() + b"Content-Transfer-Encoding: base64\r\n\r\n" + PDF


def _mixed(*parts: bytes, subtype: str = "mixed", edge: str = "edge-1") -> bytes:
    head = f'Content-Type: multipart/{subtype}; boundary="{edge}"\r\n\r\n'.encode()
    return head + b"".join(f"--{edge}\r\n".encode() + p + b"\r\n" for p in parts) + f"--{edge}--\r\n".encode()


def _text(charset: str, encoding: str, body: bytes, subtype: str = "plain") -> bytes:
    head = f"Content-Type: text/{subtype}; charset={charset}\r\nContent-Transfer-Encoding: {encoding}\r\n\r\n"
    return head.encode() + body


def unusual() -> dict[str, bytes]:
    """Kinds of email the test mailbox doesn't have: subject to content, from its Content-Type on."""
    japanese = "こんにちは。\r\n写真を送ります。\r\n".encode("iso-2022-jp")
    invitation = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\nUID:made-up\r\n"
        b"DTSTART:20270105T100000Z\r\nSUMMARY:Made-up meeting\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    page = b"<html><body><p>Caf=E9 cr=E8me, 50=80</p></body></html>\r\n"
    return {
        "Unusual: HTML only": _mixed(_text("windows-1252", "quoted-printable", page, "html"), _file()),
        "Unusual: Japanese": _mixed(
            _text("iso-2022-jp", "7bit", japanese), _file("filename*=UTF-8''%E5%86%99%E7%9C%9F.pdf")
        ),
        "Unusual: only a file": _file(),
        "Unusual: files and no text": _mixed(_file(), _file('filename="second.pdf"')),
        "Unusual: mislabelled text": _mixed(
            _text("us-ascii", "8bit", "Déjà vu\r\n".encode("latin-1")), _file()
        ),
        "Unusual: base64 text": _mixed(
            _text("utf-8", "base64", base64.encodebytes("Grüße 👋\n".encode()).replace(b"\n", b"\r\n")),
            _file(),
        ),
        "Unusual: bare line feeds": _mixed(
            _text("utf-8", "8bit", "Déjà vu\r\n\r\nTwice\r\n".encode()), _file()
        ).replace(b"\r\n", b"\n"),
        # Gmail changes these lines if it is asked for the header alone.
        "Unusual: letters not encoded": 'Cc: "Zoë, Dr." <zoe@example.net>, Pat <pat@example.net>\r\n'.encode()
        + "X-Old: Die Frösche\r\n".encode("latin-1")
        + _mixed(_text("utf-8", "7bit", b"Hello.\r\n"), _file()),
        "Unusual: long header": b"".join(b"X-Long-%d: %s\r\n" % (n, b"x" * 60) for n in range(300))
        + _mixed(_text("utf-8", "7bit", b"Hello.\r\n"), _file()),
        "Unusual: invitation": _mixed(
            _mixed(
                _text("utf-8", "7bit", b"Please come.\r\n"),
                _text("utf-8; method=REQUEST", "7bit", invitation, "calendar"),
                subtype="alternative",
                edge="edge-2",
            ),
            _file(),
        ),
        "Unusual: signed": _mixed(
            _text("utf-8", "7bit", b"Signed.\r\n"),
            b'Content-Type: application/pkcs7-signature; name="smime.p7s"\r\n'
            b'Content-Disposition: attachment; filename="smime.p7s"\r\n'
            b"Content-Transfer-Encoding: base64\r\n\r\nbWFkZSB1cA==\r\n",
            subtype='signed; protocol="application/pkcs7-signature"; micalg=sha-256',
        ),
    }


def add_unusual(gmail: mailbox.Gmail) -> dict[str, str]:
    """Add them to the test account. Returns ID to subject."""
    labels = [gmail.label_ids()[mailbox.MARK_LABEL], "INBOX", "UNREAD", "STARRED", "CATEGORY_UPDATES"]
    added = {}
    for n, (subject, content) in enumerate(unusual().items()):
        date = format_datetime(datetime.now(UTC) - timedelta(days=7, minutes=n))
        head = [
            # Repeated, folded and oddly spaced lines, which must all come through as they are.
            "Received: from a.example (a.example [192.0.2.1])\r\n\tby b.example; " + date,
            "Received: from c.example by a.example; " + date,
            f"From: {Header('Zoë Lefèvre', 'utf-8').encode()} <zoe.lefevre@example.net>",
            f"To: {gmail.address}",
            f"Subject: {subject}",
            f"Date: {date}",
            f"Message-ID: <{time.time_ns()}.{n}@test-mailbox.example>",
            "List-Unsubscribe: <mailto:leave@example.net>,\r\n <https://example.net/leave>",
            "X-Odd:   three spaces, then a trailing one ",
            f"{mailbox.MARK_HEADER}: gmail-attachment-cleaner",
            "MIME-Version: 1.0",
        ]
        raw = "\r\n".join(head).encode() + b"\r\n" + content
        added[gmail.insert(raw, labels)["id"]] = subject
    return added


# Comparing


def kept_sections(outline: Outline) -> frozenset[Section]:
    only_text = "" not in outline.groups and not outline.attachments
    return frozenset([*sections(outline), *([Section("TEXT")] if only_text else [])])


class Look:
    """What Gmail has, read apart from the run: contents over IMAP, and labels and dates over the API."""

    def __init__(self, reader: GmailReader, gmail: Gmail):
        self.reader, self.gmail = reader, gmail

    def contents(self, uids: list[int]) -> dict[str, tuple[Outline, dict[Section, bytes]]]:
        """Everything but the attachments, by Gmail's ID."""
        outlines = self.reader.call(Priority.RUN, lambda m: m.outlines(uids), fresh=True)
        groups: dict[frozenset[Section], list[int]] = {}
        for uid, outline in outlines.items():
            groups.setdefault(kept_sections(outline), []).append(uid)
        found = {}
        for wanted, group in groups.items():
            parts = self.reader.call(Priority.RUN, lambda m, g=group, w=wanted: m.parts(g, list(w)))
            found |= {outlines[uid].id: (outlines[uid], parts[uid]) for uid in group}
        return found

    def newer_than(self, uid: int) -> list[int]:
        def ask(m):
            _, data = m.imap.uid("SEARCH", "UID", f"{uid + 1}:*")
            return [int(n) for n in (data[0] or b"").split() if int(n) > uid]

        return self.reader.call(Priority.RUN, ask, fresh=True)


def header_lines(raw: bytes) -> list[bytes]:
    """The header's lines byte for byte, without those that describe the content, and the app's own."""
    raw = re.sub(rb"\r?\n", b"\r\n", raw)  # one of the unusual emails is stored with bare line feeds
    lines = re.findall(rb"[^\r\n]+\r\n(?:[ \t][^\r\n]*\r\n)*", raw)
    apart = (b"content-", b"mime-version", MARKER.lower().encode())
    return [line for line in lines if not line.lower().startswith(apart)]


def texts(outline: Outline, parts: dict[Section, bytes]) -> list[tuple[str, str]]:
    """Each text part's kind and words, read with Python's email library rather than the app's code."""
    if "" not in outline.groups:
        whole = [(parts[Section("HEADER")], parts[Section("TEXT")])] if Section("TEXT") in parts else []
    else:
        whole = [(parts[Section(f"{t.part}.MIME")], parts[Section(t.part)]) for t in outline.text_parts]
    found = []
    for head, body in whole:
        part = message_from_bytes(head.rstrip(b"\r\n") + b"\r\n\r\n" + body)
        data = part.get_payload(decode=True)
        try:
            words = data.decode(part.get_content_charset() or "ascii")
        except LookupError, UnicodeError:
            words = data.decode("latin-1")
        found.append((part.get_content_type(), words))
    return found


def content_problems(before, after) -> list[str]:
    """How a copy differs from its original, other than by its attachments and the note."""
    (outline, parts), (copy, copy_parts) = before, after
    problems = []
    if copy.attachments:
        problems.append(f"still has {[a.name for a in copy.attachments]}")
    old, new = (header_lines(p[Section("HEADER")]) for p in (parts, copy_parts))
    # Gmail stamps every email added through its API. The original's own stamp, if it has one, is kept below.
    if new and re.match(rb"Received: from \S+\s+named unknown\s+by gmailapi\.google\.com\s", new[0]):
        new = new[1:]
    if old != new:
        problems.append(f"header lines differ: {set(old) ^ set(new)}")
    said, says = texts(outline, parts), texts(copy, copy_parts)
    for n, (kind, words) in enumerate(said):
        if n >= len(says) or says[n][0] != kind:
            problems.append(f"its {kind} text is missing")
            continue
        now = says[n][1]
        if kind == "text/html":
            now = re.sub(r"<div style=[^>]*>\[Attachments removed:.*?\]</div>", "", now, flags=re.S)
            now = re.sub(r"\[Picture removed: [^\]]*\]", "", now)
            words = re.sub(r"<img\b[^>]*>", "", words)
            same = now == words
        else:
            same = now.startswith(words)
        if not same:
            problems.append(f"its {kind} text changed: {words!r} became {now!r}")
    everything = html.unescape(" ".join(words for _, words in says))
    problems += [f"the note doesn't name {a.name}" for a in outline.attachments if a.name not in everything]
    return problems


def finish(runner: Runner):
    """Wait for a run or an undo. Anything that would make it wait for long ends the test instead."""
    give_up = time.monotonic() + LONGEST
    while progress := runner.progress:
        if progress.phase != "working" or time.monotonic() > give_up:
            runner.stop_run()
            pytest.fail(f"Stopped: {progress}. If Google limited the account, raise it with the owner.")
        time.sleep(0.2)
    return runner.ended


def test_clean_and_undo(tmp_path):
    if not mailbox.load_manifest():
        pytest.skip("the test account has no test messages yet: run `python -m tests.live.mailbox fill`")
    tool = mailbox.Gmail()  # stops unless it is signed in to the test account, with the app closed
    folder = tool.storage.account_dir(tool.address)
    key = Key.parse(tool.storage.key_file(tool.address).read_bytes())
    token = RealGoogle().access_token(key, tool.storage.refresh_token(tool.address))
    # The app's own records of what it used and of any pause, so the test and the app share one allowance.
    gmail = Gmail(send_to_google, lambda: token, folder)
    reader = GmailReader(tool.open_imap, pause_file(tool))
    if gmail.paused_until or reader.paused_until:
        pytest.fail("the app is keeping to a pause Google asked for")

    odd = add_unusual(tool)
    run_scan(tmp_path / "index.sqlite3", tool)
    engine = open_database(tmp_path / "index.sqlite3")
    names = dict(odd)
    for m in mailbox.load_manifest():
        if m.subject in FROM_THE_MAILBOX and m.subject not in names.values():
            names[m.id] = m.subject
    with Session(engine) as session:
        uids = dict(session.execute(select(Message.id, Message.uid).where(Message.id.in_(names))).all())
    assert uids.keys() == names.keys(), "the scan missed some"
    newest = max(uids.values())

    marks = Marks(engine)
    runner = Runner(engine, reader, gmail, marks, Turns())
    look = Look(reader, gmail)
    try:
        # A signed email can't be marked, so it can't be cleaned.
        [signed] = [i for i, name in odd.items() if name == "Unusual: signed"]
        assert marks.mark([signed], "remove").signed == 1
        ids = [i for i in names if i != signed]
        before = look.contents([uids[i] for i in ids])
        states = {i: gmail.info(i) for i in ids}

        done: dict[str, Cleaned] = {}
        # The mailbox tool's emails run out as this test uses them, so the last batches may be empty.
        for some in filter(None, (ids[:1], ids[1:6], ids[6:11], ids[11:])):
            marks.mark(some, "remove")
            runner.run()
            ended = finish(runner)
            with Session(engine) as session:
                rows = {r.message_id: r for r in session.scalars(select(Cleaned)) if r.message_id in some}
                session.expunge_all()
            problems = [
                f"{names[i]}: {rows[i].state} ({rows[i].reason})" for i in some if rows[i].state != "cleaned"
            ]
            copies = look.contents(look.newer_than(newest))
            for i in some:
                if rows[i].state != "cleaned":
                    continue
                if rows[i].copy_id not in copies:
                    problems.append(f"{names[i]}: its copy isn't in All Mail")
                    continue
                now = gmail.info(rows[i].copy_id)
                was = states[i]
                if (now.labels, now.thread_id, now.date) != (was.labels, was.thread_id, was.date):
                    problems.append(f"{names[i]}: was {was}, and the copy is {now}")
                found = content_problems(before[i], copies[rows[i].copy_id])
                problems += [f"{names[i]}: {problem}" for problem in found]
            print(f"\nCleaned {len(some)}: {ended}")
            assert problems == []
            done |= rows
        assert not look.contents(list(uids.values())).keys() & done.keys(), "an original is still in All Mail"

        undone = ids[::2]
        for i in undone:
            runner.undo(cleaned_id=done[i].id)
            assert finish(runner).failed == 0, names[i]
        back = look.contents(look.newer_than(min(uids.values()) - 1))
        problems = []
        for i in undone:
            now = gmail.info(i)
            if now != states[i]:
                problems.append(f"{names[i]}: was {states[i]}, and is {now}")
            if back.get(i) != before[i]:
                problems.append(f"{names[i]}: its contents differ after undoing")
            if done[i].copy_id in back:
                problems.append(f"{names[i]}: its copy is still there")
        print(f"Undone {len(undone)}")
        assert problems == []
        print("Left cleaned, to look at: " + "; ".join(names[i] for i in ids if i not in undone))
        kept = [m for m in mailbox.load_manifest() if m.id not in done or m.id in undone]
        mailbox.save_manifest(kept)  # the scan tests look only for emails that still have attachments
    finally:
        print(f"Used {gmail.usage.total} units and {reader.received / 1e6:.2f} MB over IMAP")
        runner.close()
        reader.close()
        engine.dispose()
