"""Tests B and C: replace messages with smaller copies, and check each copy.

    uv run clean.py remove --search "has:attachment from:me"          # shows the plan only
    uv run clean.py remove --search "has:attachment from:me" --run
    uv run clean.py downsize --id 18c2f0a1b2c3d4e5 --run

An original goes to Trash only if its copy passes every check.
"""

import argparse
import base64
import time
from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from email.utils import parsedate_to_datetime

from common import ORIGINALS, connect, ledger, record, report
from rebuild import CannotRebuild, downsize_images, remove_attachments, size_text

HEADERS = ["From", "To", "Cc", "Bcc", "Reply-To", "Subject", "Date", "Message-ID", "In-Reply-To", "References"]
SKIP_LABELS = {"TRASH", "SPAM", "DRAFT", "CHAT"}


def decode(message):
    return base64.urlsafe_b64decode(message["raw"] + "==")


def body_of(raw):
    return raw.replace(b"\r\n", b"\n").split(b"\n\n", 1)[-1].rstrip()


def thread_order(gmail, thread_id):
    thread = gmail.call("GET", f"/threads/{thread_id}", params={"format": "minimal"})
    return [m["id"] for m in thread["messages"] if "TRASH" not in m.get("labelIds", [])]


def check_copy(original, copy, built):
    before, after = message_from_bytes(decode(original)), message_from_bytes(decode(copy))
    gap = abs(int(original["internalDate"]) - int(copy["internalDate"])) / 1000
    labels_before, labels_after = set(original.get("labelIds", [])), set(copy.get("labelIds", []))
    changed = [h for h in HEADERS if before.get_all(h) != after.get_all(h)]
    lost, added = labels_before - labels_after, labels_after - labels_before
    return {
        "date": (gap <= 3600, f"{gap:.0f} seconds apart"),
        "conversation": (original["threadId"] == copy["threadId"], ""),
        "labels and read state": (not lost and not added, f"lost {sorted(lost)}, added {sorted(added)}" if lost or added else ""),
        "headers": (not changed, f"different: {changed}" if changed else ""),
        "stored as built": (body_of(decode(copy)) == body_of(built), ""),
    }


def found_by_date(gmail, message, copy_id):
    """Search the original date range for the message. New messages can take a moment to appear."""
    message_id = message["Message-ID"]
    if not message_id or not message["Date"]:
        return False, "no Message-ID or Date header to search for"
    day = parsedate_to_datetime(message["Date"]).date()
    query = f"rfc822msgid:{message_id.strip().strip('<>')} after:{day - timedelta(1):%Y/%m/%d} before:{day + timedelta(2):%Y/%m/%d}"
    deadline = time.monotonic() + 60
    while True:
        found = gmail.search(query)
        if found == [copy_id]:
            return True, ""
        if time.monotonic() > deadline:
            return False, f"search returned {found}"
        time.sleep(3)


def clean(gmail, message_id, action, run):
    original = gmail.message(message_id, "raw")
    if original is None:
        print(f"{message_id}: not found")
        return None
    raw = decode(original)
    parsed = message_from_bytes(raw)
    day = datetime.fromtimestamp(int(original["internalDate"]) / 1000, timezone.utc).date()
    print(f"\n{message_id}  {day}  {parsed['From']}  {parsed['Subject']}")

    if SKIP_LABELS & set(original.get("labelIds", [])):
        print("  Skipped: it is in Trash or Spam, or is a draft or chat.")
        return None
    try:
        built, changes = (remove_attachments if action == "remove" else downsize_images)(raw)
    except CannotRebuild as reason:
        print(f"  Skipped: {reason}.")
        return None
    if not changes:
        print("  Skipped: nothing to change.")
        return None
    for change in changes:
        result = f"becomes {size_text(change.after)}" if change.after else "removed"
        print(f"  {change.name}: {size_text(change.before)}, {result}")
    print(f"  Message size: {size_text(len(raw))} to {size_text(len(built))}")
    if not run:
        return None

    ORIGINALS.mkdir(parents=True, exist_ok=True)
    (ORIGINALS / f"{message_id}.eml").write_bytes(raw)
    order_before = thread_order(gmail, original["threadId"])

    copy_id = gmail.insert(built, original.get("labelIds", []), original["threadId"])["id"]
    record("copied", original=message_id, copy=copy_id, action=action,
           labels=original.get("labelIds", []), thread=original["threadId"])
    if not report(check_copy(original, gmail.message(copy_id, "raw"), built)):
        print(f"  The original was left alone. The copy is {copy_id}.")
        return False

    gmail.call("POST", f"/messages/{message_id}/trash")
    record("trashed", original=message_id, copy=copy_id)
    expected = [copy_id if m == message_id else m for m in order_before]
    order_after = thread_order(gmail, original["threadId"])
    passed = report({
        "position in conversation": (order_after == expected, "" if order_after == expected else f"{order_after}, expected {expected}"),
        "found by date search": found_by_date(gmail, parsed, copy_id),
    })
    print(f"  Look at it in Gmail: https://mail.google.com/mail/#all/{original['threadId']}")
    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Replace messages with smaller copies.")
    parser.add_argument("action", choices=["remove", "downsize"])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--search", help="a Gmail search")
    which.add_argument("--id", nargs="+", help="message IDs")
    parser.add_argument("--limit", type=int, default=20, help="most messages to change (default 20)")
    parser.add_argument("--run", action="store_true", help="make the changes")
    args = parser.parse_args()

    gmail = connect()
    copies = {entry["copy"] for entry in ledger() if entry["event"] == "copied"}
    ids = args.id or gmail.search(args.search)
    ids = [i for i in ids if i not in copies][: args.limit]
    results = [clean(gmail, message_id, args.action, args.run) for message_id in ids]
    if args.run:
        print(f"\n{results.count(True)} passed, {results.count(False)} failed, {results.count(None)} skipped.")
    else:
        print(f"\nNothing was changed. Add --run to change these {len(ids)} messages.")
