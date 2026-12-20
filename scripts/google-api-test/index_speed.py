"""Test E: compare the speed and details of indexing by IMAP and by the Gmail API.

    uv run index_speed.py

Reads only. Don't run anything else against the account at the same time.
"""

import argparse
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from email.utils import parseaddr

from common import Gmail, connect, connect_imap
from imap_index import index

QUERY = "has:attachment"
QUOTA_PER_MINUTE = 6000
COST = {"full": 60, "metadata": 20}
IMAP_LABELS = {"\\Inbox": "INBOX", "\\Sent": "SENT", "\\Important": "IMPORTANT", "\\Starred": "STARRED", "\\Draft": "DRAFT"}


def timed(function, *args):
    start = time.monotonic()
    result = function(*args)
    return result, time.monotonic() - start


def read_by_api(gmail, ids, fmt):
    local = threading.local()

    def read(message_id):
        if not hasattr(local, "gmail"):
            local.gmail = Gmail(gmail.creds)
        return local.gmail.message(message_id, fmt)

    with ThreadPoolExecutor(5) as pool:
        return list(pool.map(read, ids))


def api_attachments(part):
    if part.get("filename"):
        yield part["filename"], part["body"].get("size", 0)
    for child in part.get("parts", []):
        yield from api_attachments(child)


def differences(from_imap, from_api, label_names):
    """Field name to examples where the two disagree."""
    found = {}

    def compare(name, imap_value, api_value, same=None):
        if not (same if same is not None else imap_value == api_value):
            found.setdefault(name, []).append((imap_value, api_value))

    for api in from_api:
        imap = from_imap.get(api["id"])
        if imap is None:
            found.setdefault("missing from IMAP", []).append(("", api["id"]))
            continue
        headers = {h["name"].lower(): h["value"] for h in api["payload"]["headers"]}
        compare("conversation", imap.thread_id, api["threadId"])
        compare("date", int(imap.date.timestamp()), int(api["internalDate"]) // 1000)
        compare("sender", imap.sender.lower(), parseaddr(headers.get("from", ""))[1].lower())
        compare("subject", " ".join(imap.subject.split()), " ".join(headers.get("subject", "").split()))
        compare("read state", imap.read, "UNREAD" not in api.get("labelIds", []))
        compare("size", imap.size, api["sizeEstimate"], abs(imap.size - api["sizeEstimate"]) <= max(2048, imap.size * 0.02))
        compare("labels", sorted(IMAP_LABELS.get(label, label) for label in imap.labels),
                sorted(label_names[label] for label in api.get("labelIds", []) if label != "UNREAD"))
        ours = sorted((a.name, a.size) for a in imap.attachments if a.name)
        theirs = sorted(api_attachments(api["payload"]))
        compare("attachment names", [a[0] for a in ours], [a[0] for a in theirs])
        compare("attachment sizes", ours, theirs, len(ours) == len(theirs) and all(
            abs(a[1] - b[1]) <= max(100, b[1] * 0.02) for a, b in zip(ours, theirs)))
    return found


def estimates(per_minute):
    return ", ".join(f"{count:,} messages in {count / per_minute:,.0f} min" for count in (10_000, 100_000))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare indexing by IMAP and by the Gmail API.")
    parser.add_argument("--sample", type=int, default=200, help="messages to read through the API (default 200)")
    args = parser.parse_args()
    gmail = connect()

    ids, seconds = timed(gmail.search, QUERY)
    print(f"Gmail search: {len(ids)} message IDs in {seconds:.1f} s")
    big, seconds = timed(gmail.search, f"{QUERY} larger:5M")
    print(f"Gmail search, over 5 MB: {len(big)} message IDs in {seconds:.1f} s")

    imap = connect_imap()
    (messages, received), seconds = timed(index, imap, QUERY)
    imap.logout()
    if not messages:
        raise SystemExit("IMAP found no messages with attachments. Run add_messages.py first.")
    rate = len(messages) / seconds * 60
    print(f"\nIMAP: {len(messages)} messages in {seconds:.1f} s, {received / len(messages) / 1024:.1f} KB each")
    print(f"  {'PASS' if rate >= 1000 else 'FAIL'}  {rate:,.0f} messages a minute: {estimates(rate)}")

    sample = ids[: args.sample]
    details = {}
    for fmt in ("metadata", "full"):
        details[fmt], seconds = timed(read_by_api, gmail, sample, fmt)
        limit = QUOTA_PER_MINUTE / COST[fmt]
        print(f"\nGmail API, {fmt}: {len(sample)} messages in {seconds:.1f} s")
        # A short sample can finish on the first minute's quota, so the limit is what counts.
        print(f"  Google's limit is {limit:,.0f} a minute: {estimates(limit)}")

    found = differences({m.id: m for m in messages}, details["full"], gmail.label_names())
    print(f"\nIMAP details compared with the API, for {len(sample)} messages:")
    if not found:
        print("  PASS  everything matches")
    for name, examples in found.items():
        print(f"  FAIL  {name}: {len(examples)} differ. Example, IMAP then API: {examples[0][0]!r}, {examples[0][1]!r}")
