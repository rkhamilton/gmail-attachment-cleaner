"""The test mailbox tool: fills the spare test Gmail account with realistic messages, and changes them.

    uv run python -m tests.live.mailbox fill      # add the test messages
    uv run python -m tests.live.mailbox change    # add, delete, relabel and mark some of them
    uv run python -m tests.live.mailbox check     # compare the app's index with what was added
    uv run python -m tests.live.mailbox clear     # delete every message the tool added
    uv run python -m tests.live.mailbox throttled # is Gmail throttling IMAP for the account? (one NOOP)

Run from backend/. It uses the app's own sign-in, so first sign in to the app with the test account, and
close the app. The
test account's address goes in scratch/test-mailbox/config.json as {"address": "..."}, and the tool stops
unless that is the account it is signed in to. What it added is written to scratch/test-mailbox/manifest.json.
Both files are git-ignored.
"""

import argparse
import io
import json
import random
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path
from typing import IO

import requests
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from gmail_attachment_cleaner.database import Message, open_database
from gmail_attachment_cleaner.gmail import UPLOADS_PER_DAY
from gmail_attachment_cleaner.google import Key, RealGoogle
from gmail_attachment_cleaner.imap import HOST, TIMEOUT, ImapMailbox, Throttled, _Imap
from gmail_attachment_cleaner.storage import Storage, default_data_dir, hold

from ..pictures import exif_with_preview

PRIVATE = Path(__file__).resolve().parents[3] / "scratch" / "test-mailbox"
CONFIG = PRIVATE / "config.json"
MANIFEST = PRIVATE / "manifest.json"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
UPLOAD = "https://gmail.googleapis.com/upload/gmail/v1/users/me"
MARK_LABEL = "Test data"
MARK_HEADER = "X-Test-Mailbox"
SEED = 2026
MOST_IN_A_SPARE = 500  # messages, before the tool has added any

# Gmail API system labels, as IMAP names them. Categories and UNREAD don't appear over IMAP.
IMAP_SYSTEM_LABELS = {
    "INBOX": "\\Inbox",
    "STARRED": "\\Starred",
    "IMPORTANT": "\\Important",
    "SENT": "\\Sent",
}

PEOPLE = [
    ("Margaret Hill", "margaret.hill@example.com"),
    ("Tom Okafor", "tom@example.org"),
    ("Zoë Lefèvre", "zoe.lefevre@example.net"),
    ("Søren Ågård", "soren@family.example.net"),
    ("Ana García", "ana.garcia@family.example.net"),
    ("Dmitri Ivanov", "dmitri@family.example.net"),
    ("佐藤 花子", "hanako.sato@example.jp"),
    ("Priya Natarajan", "priya@family.example.net"),
    ("Photo Lab", "orders@photolab.example.com"),
    ("City Council", "no-reply@council.example.gov"),
    ("", "receipts@shop.example.com"),
    ("Grandpa Joe", "joe.hill@example.com"),
]
CUSTOM_LABELS = ["Family", "Receipts", "Voyages/Été 2019"]


@dataclass
class AddedAttachment:
    name: str
    content_type: str
    size: int
    inline: bool = False


@dataclass
class AddedMessage:
    id: str
    thread_id: str
    subject: str
    sender_name: str
    sender_address: str
    date: str
    labels: list[str]  # Gmail API label IDs and custom label names
    attachments: list[AddedAttachment] = field(default_factory=list)


# Signing in, and the guard


def stop(message: str) -> None:
    sys.exit(f"Stopped: {message}")


def test_address() -> str:
    if not CONFIG.exists():
        stop(f'write the test account\'s address to {CONFIG} as {{"address": "..."}}')
    return json.loads(CONFIG.read_text())["address"]


_lock: IO | None = None  # held until the tool ends


def close_app_first(storage: Storage) -> None:
    """Make sure that the app isn't using the account too: each would miss what the other used of Gmail."""
    global _lock
    _lock = _lock or hold(storage.lock_file)
    if _lock is None:
        stop("close the app first.")


class Gmail:
    """The Gmail API for the test account, after checking that it is the test account.

    The address in the config file could be wrong, so what is in the mailbox must fit a test account too.
    """

    def __init__(self):
        address = test_address()
        storage = Storage(default_data_dir())
        close_app_first(storage)
        refresh_token = storage.refresh_token(address)
        if not refresh_token or not storage.key_file(address).exists():
            stop(f"the app isn't signed in to {address}. Start the app and sign in with the test account.")
        key = Key.parse(storage.key_file(address).read_bytes())
        self.http = requests.Session()
        self.http.headers["Authorization"] = f"Bearer {RealGoogle().access_token(key, refresh_token)}"
        profile = self.call("GET", "/profile")
        actual = profile["emailAddress"]
        if actual.lower() != address.lower():
            stop(f"signed in as {actual}, but the test account is {address}.")
        if load_manifest():
            params = {"q": f'label:"{MARK_LABEL}"', "maxResults": 1}
            if not self.call("GET", "/messages", params=params).get("messages"):
                stop("the mailbox doesn't have the tool's messages, so it may not be the test account.")
        elif profile["messagesTotal"] > MOST_IN_A_SPARE:
            stop(f"{profile['messagesTotal']} messages are in it, so it doesn't look like a spare account.")
        self.address = actual
        self.storage = storage

    def call(self, method: str, path: str, base: str = API, **kwargs) -> dict:
        response = self.http.request(method, base + path, timeout=300, **kwargs)
        if not response.ok:
            stop(f"{method} {path} failed: {response.status_code} {response.text[:300]}")
        return response.json() if response.content else {}

    def open_imap(self) -> ImapMailbox:
        """All Mail over IMAP, as the app opens it."""
        key = Key.parse(self.storage.key_file(self.address).read_bytes())
        token = RealGoogle().access_token(key, self.storage.refresh_token(self.address))
        return ImapMailbox(self.address, token)

    def label_ids(self) -> dict[str, str]:
        """Custom label name to ID, creating the tool's labels if needed."""
        existing = {item["name"]: item["id"] for item in self.call("GET", "/labels")["labels"]}
        for name in [MARK_LABEL, *CUSTOM_LABELS]:
            if name not in existing:
                existing[name] = self.call("POST", "/labels", json={"name": name})["id"]
        return existing

    def insert(self, raw: bytes, label_ids: list[str], thread_id: str | None = None) -> dict:
        metadata: dict = {"labelIds": label_ids}
        if thread_id:
            metadata["threadId"] = thread_id
        boundary = "test-mailbox-boundary"
        body = b"".join(
            [
                f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode(),
                json.dumps(metadata).encode(),
                f"\r\n--{boundary}\r\nContent-Type: message/rfc822\r\n\r\n".encode(),
                raw,
                f"\r\n--{boundary}--\r\n".encode(),
            ]
        )
        return self.call(
            "POST",
            "/messages",
            base=UPLOAD,
            params={"uploadType": "multipart", "internalDateSource": "dateHeader"},
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
            data=body,
        )

    def marked_message_ids(self) -> list[str]:
        """Messages carrying both of the tool's marks: its label and its header."""
        ids, token = [], None
        while True:
            params = {"q": f'label:"{MARK_LABEL}"', "maxResults": 500, "includeSpamTrash": "true"}
            if token:
                params["pageToken"] = token
            page = self.call("GET", "/messages", params=params)
            ids += [m["id"] for m in page.get("messages", [])]
            token = page.get("nextPageToken")
            if not token:
                break
        marked = []
        for message_id in ids:
            headers = self.call(
                "GET",
                f"/messages/{message_id}",
                params={"format": "metadata", "metadataHeaders": MARK_HEADER},
            )["payload"]["headers"]
            if any(h["name"].lower() == MARK_HEADER.lower() for h in headers):
                marked.append(message_id)
        return marked


# Making messages


class Maker:
    """Builds the same messages each time, from a seed."""

    def __init__(self, seed: int, own_address: str):
        self.rng = random.Random(seed)
        self.own_address = own_address
        self._video: bytes | None = None

    def date(self) -> datetime:
        start = datetime(2011, 1, 1, tzinfo=UTC)
        return start + timedelta(
            seconds=self.rng.randrange(int((datetime(2026, 12, 1, tzinfo=UTC) - start).total_seconds()))
        )

    def photo(self, name: str, width: int | None = None) -> tuple[str, str, bytes]:
        from PIL import Image, ImageDraw

        width = width or self.rng.choice([1200, 2000, 3024, 4032])
        height = width * 3 // 4
        small = Image.frombytes(
            "RGB", (width // 16, height // 16), self.rng.randbytes(width // 16 * height // 16 * 3)
        )
        image = small.resize((width, height), Image.Resampling.BICUBIC)
        ImageDraw.Draw(image).text((40, 40), name, fill="white", font_size=max(24, width // 30))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=90)
        data = out.getvalue()
        # Phone cameras put a small preview in the EXIF data at the start. One photo in five has none,
        # so both ways of making a thumbnail are tested. Decided by name, so the random sequence is kept.
        if zlib.crc32(name.encode()) % 5:
            small = image.copy()
            small.thumbnail((160, 120))
            preview = io.BytesIO()
            small.save(preview, "JPEG", quality=80)
            data = data[:2] + exif_with_preview(preview.getvalue()) + data[2:]
        return name, "image/jpeg", data

    def png(self, name: str) -> tuple[str, str, bytes]:
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (1280, 800), "white")
        draw = ImageDraw.Draw(image)
        for row in range(0, 800, 40):
            draw.rectangle((40, row + 8, 40 + self.rng.randrange(200, 1200), row + 28), fill=(60, 90, 160))
        out = io.BytesIO()
        image.save(out, "PNG")
        return name, "image/png", out.getvalue()

    def video(self, name: str) -> tuple[str, str, bytes]:
        if self._video is None:
            import imageio_ffmpeg

            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "clip.mp4"
                subprocess.run(
                    [
                        imageio_ffmpeg.get_ffmpeg_exe(),
                        "-loglevel",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        "testsrc=duration=4:size=1280x720:rate=30",
                        "-pix_fmt",
                        "yuv420p",
                        str(path),
                    ],
                    check=True,
                )
                self._video = path.read_bytes()
        return name, "video/mp4", self._video

    def pdf(self, name: str) -> tuple[str, str, bytes]:
        text = f"BT /F1 24 Tf 72 720 Td ({name}) Tj ET".encode()
        padding = self.rng.randbytes(self.rng.randrange(20_000, 400_000)).hex().encode()
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(text) + text + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
        body = b"%PDF-1.4\n"
        offsets = []
        for number, content in enumerate(objects, 1):
            offsets.append(len(body))
            body += b"%d 0 obj\n" % number + content + b"\nendobj\n"
        body += b"% " + padding + b"\n"
        xref = len(body)
        body += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
        body += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
        body += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
        return name, "application/pdf", body

    def office(self, name: str) -> tuple[str, str, bytes]:
        types = {
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        }
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("docProps/padding.bin", self.rng.randbytes(self.rng.randrange(10_000, 200_000)))
        return name, types[Path(name).suffix], out.getvalue()

    def large(self, name: str) -> tuple[str, str, bytes]:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("backup.bin", self.rng.randbytes(self.rng.randrange(15_000_000, 20_000_000)))
        return name, "application/zip", out.getvalue()

    def text(self, name: str, content_type: str = "text/plain") -> tuple[str, str, bytes]:
        lines = [f"Line {n}: {self.rng.random():.6f}" for n in range(self.rng.randrange(20, 400))]
        return name, content_type, "\n".join(lines).encode()

    def calendar(self, name: str) -> tuple[str, str, bytes]:
        return name, "text/calendar", b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"

    def message(
        self,
        *,
        subject: str,
        sender: tuple[str, str],
        date: datetime,
        files=(),
        inline=(),
        html=False,
        forward: bytes | None = None,
        reply_to: str | None = None,
    ) -> tuple[bytes, str]:
        """An email, and its Message-ID."""
        email = EmailMessage()
        name, address = sender
        email["From"] = f'"{name}" <{address}>' if name else address
        email["To"] = self.own_address if address != self.own_address else "friend@example.com"
        email["Subject"] = subject
        email["Date"] = format_datetime(date)
        message_id = make_msgid(domain="test-mailbox.example")
        email["Message-ID"] = message_id
        if reply_to:
            email["In-Reply-To"] = reply_to
            email["References"] = reply_to
        email[MARK_HEADER] = "gmail-attachment-cleaner"
        body = f"Hello,\n\nThis is a test message: {subject}.\n"
        email.set_content(body)
        if html or inline:
            tags = "".join(
                f'<p><img src="cid:{cid[1:-1]}" alt=""></p>'
                for cid in [f"<inline{n}@test-mailbox.example>" for n in range(len(inline))]
            )
            email.add_alternative(f"<html><body><p>{body}</p>{tags}</body></html>", subtype="html")
            html_part = email.get_payload()[1]
            for n, (file_name, content_type, data) in enumerate(inline):
                maintype, subtype = content_type.split("/")
                html_part.add_related(
                    data,
                    maintype,
                    subtype,
                    cid=f"<inline{n}@test-mailbox.example>",
                    filename=file_name,
                    disposition="inline",
                )
        for file_name, content_type, data in files:
            maintype, subtype = content_type.split("/")
            if maintype == "text":
                email.add_attachment(data.decode(), subtype=subtype, filename=file_name)
            else:
                email.add_attachment(data, maintype, subtype, filename=file_name)
        if forward:
            email.add_attachment(forward, "message", "rfc822", filename="Forwarded message.eml")
        return email.as_bytes(policy=policy.SMTP), message_id  # line endings as in real email


def expected_attachments(files=(), inline=(), forward: bytes | None = None) -> list[AddedAttachment]:
    found = [AddedAttachment(name, kind, len(data), inline=True) for name, kind, data in inline]
    found += [AddedAttachment(name, kind, len(data)) for name, kind, data in files]
    if forward:
        found.append(AddedAttachment("Forwarded message.eml", "message/rfc822", len(forward)))
    return found


def plan(maker: Maker, own_address: str, count_scale: int = 1) -> list[dict]:
    """The messages to add: dicts of Maker.message arguments, plus labels and a thread key."""
    rng = maker.rng
    category = [
        "CATEGORY_PERSONAL",
        "CATEGORY_SOCIAL",
        "CATEGORY_PROMOTIONS",
        "CATEGORY_UPDATES",
        "CATEGORY_FORUMS",
    ]
    names = ["IMG_{:04d}.jpg", "Фото отпуска {}.jpg", "家族写真_{}.jpg", "Beach day {}.jpg"]
    messages = []

    def labels(sent=False):
        chosen = ["SENT"] if sent else ["INBOX", rng.choice(category)]
        if not sent and rng.random() < 0.3:
            chosen.remove("INBOX")  # archived
        if rng.random() < 0.2:
            chosen.append("STARRED")
        if rng.random() < 0.25:
            chosen.append("IMPORTANT")
        if not sent and rng.random() < 0.35:
            chosen.append("UNREAD")
        if rng.random() < 0.4:
            chosen.append(rng.choice(CUSTOM_LABELS))
        return chosen

    for n in range(15 * count_scale):
        files = [
            maker.photo(rng.choice(names).format(rng.randrange(1, 9999))) for _ in range(rng.randrange(1, 5))
        ]
        messages.append({"subject": f"Photos {n + 1}", "files": files})
    for n in range(4 * count_scale):
        messages.append(
            {"subject": f"Video from the weekend {n + 1}", "files": [maker.video(f"Clip {n + 1}.mp4")]}
        )
    documents = ["Résumé.pdf", "Invoice {}.pdf", "Minutes {}.docx", "Budget {}.xlsx", "notes – final {}.pdf"]
    for n in range(15 * count_scale):
        names = [rng.choice(documents).format(n + 1) for _ in range(rng.randrange(1, 3))]
        files = [maker.pdf(name) if name.endswith(".pdf") else maker.office(name) for name in names]
        messages.append({"subject": f"Documents {n + 1}", "files": files})
    for n in range(6 * count_scale):
        messages.append(
            {"subject": f"Newsletter {n + 1}", "inline": [maker.png(f"banner{n + 1}.png")], "html": True}
        )
    for n in range(4 * count_scale):
        messages.append(
            {
                "subject": f"Mixed {n + 1}",
                "files": [
                    maker.photo(f"Garden {n + 1}.jpg"),
                    maker.text(f"notes {n + 1}.txt"),
                    maker.text(f"data {n + 1}.csv", "text/csv"),
                    maker.calendar("invite.ics"),
                ],
                "inline": [maker.png(f"logo{n + 1}.png")],
            }
        )
    for n in range(1):
        messages.append({"subject": f"Backup {n + 1}", "files": [maker.large(f"backup {n + 1}.zip")]})
    for n in range(3):
        inner, _ = maker.message(
            subject=f"Original {n + 1}",
            sender=rng.choice(PEOPLE),
            date=maker.date(),
            files=[maker.photo(f"Original photo {n + 1}.jpg", 1200)],
        )
        messages.append({"subject": f"Fwd: Original {n + 1}", "forward": inner})
    for n in range(10):
        messages.append({"subject": f"Just text {n + 1}"})
    for n in range(4):
        messages.append(
            {
                "subject": f"Sent by me {n + 1}",
                "files": [maker.photo(f"Sent photo {n + 1}.jpg")],
                "sender": ("", own_address),
                "sent": True,
            }
        )
    for message in messages:
        message.setdefault("sender", rng.choice(PEOPLE))
        message["date"] = maker.date()
        message["labels"] = labels(message.pop("sent", False))
    # Conversations whose replies repeat the attachments.
    for n in range(4):
        photos = [maker.photo(f"Party {n + 1}-{k}.jpg", 2000) for k in range(3)]
        date = maker.date()
        thread_labels = labels()
        for k in range(3):
            messages.append(
                {
                    "subject": f"{'Re: ' if k else ''}Party photos {n + 1}",
                    "files": photos,
                    "sender": PEOPLE[(n + k) % len(PEOPLE)],
                    "date": date + timedelta(hours=k),
                    "labels": thread_labels,
                    "thread": f"party{n}",
                }
            )
    return messages


def upload_size(messages: list[dict]) -> int:
    """About how many bytes these messages take to upload. Attachments grow by a third or so."""
    files = [data for m in messages for kind in ("files", "inline") for *_, data in m.get(kind, ())]
    return sum(map(len, [*files, *(m["forward"] for m in messages if "forward" in m)])) * 78 // 57


# Commands


def load_manifest() -> list[AddedMessage]:
    if not MANIFEST.exists():
        return []
    return [
        AddedMessage(**{**m, "attachments": [AddedAttachment(**a) for a in m["attachments"]]})
        for m in json.loads(MANIFEST.read_text())
    ]


def save_manifest(messages: list[AddedMessage]) -> None:
    PRIVATE.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps([asdict(m) for m in messages], indent=1, ensure_ascii=False))


def add(gmail: Gmail, maker: Maker, messages: list[dict], manifest: list[AddedMessage]) -> None:
    ids = gmail.label_ids()
    threads: dict[str, tuple[str, str]] = {}  # thread key to (Gmail thread ID, first Message-ID)
    for number, spec in enumerate(messages, 1):
        thread = threads.get(spec.get("thread", ""))
        raw, message_id = maker.message(
            subject=spec["subject"],
            sender=spec["sender"],
            date=spec["date"],
            files=spec.get("files", ()),
            inline=spec.get("inline", ()),
            html=spec.get("html", False),
            forward=spec.get("forward"),
            reply_to=thread[1] if thread else None,
        )
        label_ids = sorted({ids.get(label, label) for label in [*spec["labels"], MARK_LABEL]})
        result = gmail.insert(raw, label_ids, thread[0] if thread else None)
        if spec.get("thread") and not thread:
            threads[spec["thread"]] = (result["threadId"], message_id)
        manifest.append(
            AddedMessage(
                id=result["id"],
                thread_id=result["threadId"],
                subject=spec["subject"],
                sender_name=spec["sender"][0],
                sender_address=spec["sender"][1],
                date=spec["date"].isoformat(),
                labels=sorted([*spec["labels"], MARK_LABEL]),
                attachments=expected_attachments(
                    spec.get("files", ()), spec.get("inline", ()), spec.get("forward")
                ),
            )
        )
        save_manifest(manifest)
        print(f"  added {number} of {len(messages)}: {spec['subject']}")


def fill() -> None:
    gmail = Gmail()
    if load_manifest():
        stop(f"the test account already has the tool's messages ({MANIFEST}). Run clear first.")
    maker = Maker(SEED, gmail.address)
    messages = plan(maker, gmail.address)
    size = upload_size(messages)
    if size > UPLOADS_PER_DAY:
        stop(f"that would upload {size / 1e6:.0f} MB, more than the app allows itself in a day.")
    print(f"Adding {len(messages)} messages, about {size / 1e6:.0f} MB.")
    add(gmail, maker, messages, [])
    print(f"Done. What was added is in {MANIFEST}.")


def change() -> None:
    """Add a few messages, delete a few, archive and relabel a few, and flip the read state of a few."""
    gmail = Gmail()
    manifest = load_manifest()
    if not manifest:
        stop("nothing to change. Run fill first.")
    rng = random.Random(SEED + len(manifest))
    ids = gmail.label_ids()
    candidates = [m for m in manifest if m.attachments]

    removed = rng.sample(candidates, 3)
    gmail.call("POST", "/messages/batchDelete", json={"ids": [m.id for m in removed]})
    manifest = [m for m in manifest if m not in removed]
    for m in removed:
        print(f"  deleted: {m.subject}")

    for m in rng.sample([m for m in manifest if m.attachments], 4):
        remove = [label for label in ("INBOX",) if label in m.labels]
        gmail.call(
            "POST",
            f"/messages/{m.id}/modify",
            json={"addLabelIds": [ids["Receipts"]], "removeLabelIds": remove},
        )
        m.labels = sorted({*m.labels, "Receipts"} - set(remove))
        print(f"  archived and labelled Receipts: {m.subject}")

    for m in rng.sample([m for m in manifest if m.attachments], 4):
        unread = "UNREAD" in m.labels
        key = "removeLabelIds" if unread else "addLabelIds"
        gmail.call("POST", f"/messages/{m.id}/modify", json={key: ["UNREAD"]})
        m.labels = sorted(set(m.labels) - {"UNREAD"}) if unread else sorted({*m.labels, "UNREAD"})
        print(f"  marked {'read' if unread else 'unread'}: {m.subject}")
    save_manifest(manifest)

    maker = Maker(rng.randrange(1 << 30), gmail.address)
    new = [
        {
            "subject": f"New photos {n + 1}",
            "files": [maker.photo(f"New {n + 1}.jpg", 1200)],
            "sender": PEOPLE[n],
            "date": datetime.now(UTC) - timedelta(days=n),
            "labels": ["INBOX"],
        }
        for n in range(5)
    ]
    add(gmail, maker, new, manifest)


def clear() -> None:
    gmail = Gmail()
    marked = gmail.marked_message_ids()
    for start in range(0, len(marked), 500):
        gmail.call("POST", "/messages/batchDelete", json={"ids": marked[start : start + 500]})
    MANIFEST.unlink(missing_ok=True)
    print(f"Deleted {len(marked)} messages.")


# Comparing the app's index with what was added


def differences(messages: dict[str, Message], manifest: list[AddedMessage]) -> list[str]:
    """How the index differs from the manifest. Empty if they match."""
    problems = []
    expected = {m.id: m for m in manifest if m.attachments}
    for message_id in sorted(expected.keys() - messages.keys()):
        problems.append(f"missing from the index: {expected[message_id].subject}")
    for m in manifest:
        if not m.attachments and m.id in messages and messages[m.id].attachments:
            problems.append(f"{m.subject}: has no attachments, but the index lists some")
    # The test account may hold other messages too, so those aren't compared.
    for message_id in sorted(expected.keys() & messages.keys()):
        want, got = expected[message_id], messages[message_id]
        where = f"{want.subject}:"
        if got.thread_id != want.thread_id:
            problems.append(f"{where} conversation {got.thread_id}, expected {want.thread_id}")
        if got.subject != want.subject:
            problems.append(f"{where} subject {got.subject!r}")
        if (got.sender_name, got.sender_address) != (want.sender_name, want.sender_address):
            problems.append(f"{where} sender {got.sender_name!r} <{got.sender_address}>")
        if abs(got.date - datetime.fromisoformat(want.date)) > timedelta(minutes=10):
            problems.append(f"{where} date {got.date}, expected {want.date}")
        want_labels = {
            IMAP_SYSTEM_LABELS.get(label, label)
            for label in want.labels
            if label != "UNREAD" and not label.startswith("CATEGORY_")
        }
        got_labels = {label.label for label in got.labels}
        if got_labels != want_labels:
            problems.append(f"{where} labels {sorted(got_labels)}, expected {sorted(want_labels)}")
        if got.read != ("UNREAD" not in want.labels):
            problems.append(f"{where} read is {got.read}")
        got_files = sorted((a.name, a.content_type, a.inline) for a in got.attachments)
        want_files = sorted((a.name, a.content_type, a.inline) for a in want.attachments)
        if got_files != want_files:
            problems.append(f"{where} attachments {got_files}, expected {want_files}")
        else:
            for a, b in zip(
                sorted(got.attachments, key=lambda a: (a.name, a.content_type)),
                sorted(want.attachments, key=lambda a: (a.name, a.content_type)),
                strict=True,
            ):
                if abs(a.size - b.size) > max(256, b.size * 0.02):
                    problems.append(f"{where} {a.name} is {a.size} bytes, expected about {b.size}")
    return problems


def read_index(database: Path) -> dict[str, Message]:
    engine = open_database(database)
    with Session(engine) as session:
        messages = session.scalars(
            select(Message).options(selectinload(Message.labels), selectinload(Message.attachments))
        ).all()
        session.expunge_all()
    engine.dispose()
    return {m.id: m for m in messages}


def check() -> None:
    address = test_address()
    database = Storage(default_data_dir()).database_file(address)
    if not database.exists():
        stop("the app hasn't scanned the test account yet.")
    problems = differences(read_index(database), load_manifest())
    for problem in problems:
        print(f"  {problem}")
    print("The index matches." if not problems else f"{len(problems)} differences.")
    sys.exit(1 if problems else 0)


def throttled() -> None:
    """Whether Gmail is throttling IMAP for the test account, using as little IMAP as possible: one NOOP."""
    address = test_address()
    storage = Storage(default_data_dir())
    close_app_first(storage)
    key = Key.parse(storage.key_file(address).read_bytes())
    token = RealGoogle().access_token(key, storage.refresh_token(address))
    imap = _Imap(HOST, timeout=TIMEOUT)
    imap.authenticate("XOAUTH2", lambda _: f"user={address}\x01auth=Bearer {token}\x01\x01".encode())
    start = time.perf_counter()
    try:
        imap.noop()
    except Throttled:
        imap.shutdown()  # not even LOGOUT once throttled
        print(f"Throttled: one NOOP took {time.perf_counter() - start:.1f} s.")
        sys.exit(1)
    took = time.perf_counter() - start
    imap.logout()
    print(f"Not throttled: one NOOP took {took:.1f} s.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = {"fill": fill, "change": change, "check": check, "clear": clear, "throttled": throttled}
    parser.add_argument("command", choices=list(commands))
    commands[parser.parse_args().command]()


if __name__ == "__main__":
    main()
