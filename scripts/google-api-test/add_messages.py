"""Add made-up messages to the test account. Nothing is sent to anyone.

    uv run add_messages.py old          # a few messages dated years ago, for tests B and C
    uv run add_messages.py bulk 2000    # many small messages, for test E

Running bulk again adds only what is missing, so it can be stopped and resumed.
"""

import argparse
import io
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime

from PIL import Image

from common import BULK_LABEL, Gmail, connect, ledger, record, test_address

SENDERS = [
    ("Pat Example", "pat@example.com"), ("Photo Club", "photos@example.org"),
    ("Coach Rivera", "coach@example.net"), ("Example Insurance", "statements@example.com"),
]
# Inserting costs 25 of the 6,000 quota units allowed each minute.
INSERTS_PER_SECOND = 4


def photo(width=3000, height=2000, seed=0):
    noise = Image.effect_noise((width // 4, height // 4), 60 + seed % 40).resize((width, height))
    out = io.BytesIO()
    Image.merge("RGB", [noise, noise.rotate(180), noise]).save(out, "JPEG", quality=92)
    return out.getvalue()


def message(subject, when, sender, text, message_id):
    msg = EmailMessage(policy=SMTP)
    msg["From"] = f"{sender[0]} <{sender[1]}>"
    msg["To"] = test_address()
    msg["Subject"] = subject
    msg["Date"] = format_datetime(when)
    msg["Message-ID"] = f"<{message_id}@example.com>"
    msg.set_content(text)
    return msg


def add_old(gmail):
    run = f"{time.time_ns():x}"
    inbox = ["INBOX", "UNREAD"]

    def insert(msg, labels, thread_id=None):
        added = gmail.insert(msg.as_bytes(), labels, thread_id)
        record("added", id=added["id"], kind="old")
        print(f"Added {added['id']}  {msg['Date']}  {msg['Subject']}")
        return added["threadId"]

    photos = message("Lake photos", datetime(2012, 7, 14, 16, 30, tzinfo=timezone.utc), SENDERS[0],
                     "Here are the photos from the lake.\n", f"photos-{run}")
    for number in (1, 2):
        photos.add_attachment(photo(seed=number), maintype="image", subtype="jpeg", filename=f"IMG_000{number}.jpg")
    insert(photos, inbox)

    document = message("Your 2015 statement", datetime(2015, 1, 31, 9, 0, tzinfo=timezone.utc), SENDERS[3],
                       "Your statement is attached.\n", f"document-{run}")
    document.add_attachment(b"%PDF-1.4\n" + random.randbytes(400_000), maintype="application", subtype="pdf", filename="Résumé 2015.pdf")
    insert(document, ["STARRED"])

    inline = message("Garden update", datetime(2017, 5, 2, 12, 0, tzinfo=timezone.utc), SENDERS[1],
                     "The garden is in bloom.\n", f"inline-{run}")
    inline.add_alternative('<html><body><p>The garden is in <b>bloom</b>.</p><img src="cid:garden"><p>More soon.</p></body></html>', subtype="html")
    inline.get_payload()[1].add_related(photo(1800, 1200), maintype="image", subtype="jpeg", cid="<garden>", filename="garden.jpg")
    insert(inline, inbox)

    start = datetime(2019, 10, 5, 8, 0, tzinfo=timezone.utc)
    thread_id, references = None, []
    for number, text in enumerate(["Did you get the game on video?", "Yes, here is a picture from it.", "Great, thank you!"]):
        reply = message("Saturday's game" if number == 0 else "Re: Saturday's game", start + timedelta(hours=number),
                        SENDERS[2], text + "\n", f"thread-{number}-{run}")
        if references:
            reply["In-Reply-To"], reply["References"] = references[-1], " ".join(references)
        if number == 1:
            reply.add_attachment(photo(seed=9), maintype="image", subtype="jpeg", filename="game.jpg")
        thread_id = insert(reply, ["INBOX"], thread_id)
        references.append(reply["Message-ID"])


def add_bulk(gmail, total):
    label = gmail.ensure_label(BULK_LABEL)
    done = {entry["number"] for entry in ledger() if entry["event"] == "added" and entry.get("kind") == "bulk"}
    todo = [n for n in range(total) if n not in done]
    print(f"{len(done)} already added, adding {len(todo)}. This takes at least {len(todo) / INSERTS_PER_SECOND / 60:.0f} minutes.")

    lock, local = threading.Lock(), threading.local()
    next_slot = [time.monotonic()]
    finished = [0]

    def add(number):
        if not hasattr(local, "gmail"):
            local.gmail = Gmail(gmail.creds)
        rng = random.Random(number)
        when = datetime(2010, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=rng.randrange(15 * 365 * 24 * 60))
        msg = message(f"Speed test message {number}", when, rng.choice(SENDERS), "A small made-up message.\n", f"bulk-{number}-{time.time_ns():x}")
        for index in range(rng.randint(1, 4)):
            kind, subtype, extension = rng.choice([("image", "jpeg", "jpg"), ("application", "pdf", "pdf"), ("video", "mp4", "mp4")])
            msg.add_attachment(rng.randbytes(rng.randint(500, 3000)), maintype=kind, subtype=subtype, filename=f"file_{number}_{index}.{extension}")
        with lock:
            slot = max(next_slot[0], time.monotonic())
            next_slot[0] = slot + 1 / INSERTS_PER_SECOND
        time.sleep(max(0, slot - time.monotonic()))
        added = local.gmail.insert(msg.as_bytes(), [label])
        with lock:
            record("added", id=added["id"], kind="bulk", number=number)
            finished[0] += 1
            if finished[0] % 100 == 0:
                print(f"  {finished[0]} of {len(todo)}", flush=True)

    with ThreadPoolExecutor(4) as pool:
        try:
            for _ in pool.map(add, todo):
                pass
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise
    print(f"Done. {total} messages have the label '{BULK_LABEL}'.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Add made-up messages to the test account.")
    kinds = parser.add_subparsers(dest="kind", required=True)
    kinds.add_parser("old")
    kinds.add_parser("bulk").add_argument("total", type=int)
    args = parser.parse_args()
    gmail = connect()
    add_old(gmail) if args.kind == "old" else add_bulk(gmail, args.total)
