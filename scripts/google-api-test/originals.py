"""Test D: undo a cleaned message, or permanently delete its original.

    uv run originals.py list
    uv run originals.py undo ORIGINAL_ID
    uv run originals.py delete ORIGINAL_ID

Both act only on messages that clean.py recorded in the ledger.
"""

import argparse

from common import connect, ledger, record, report, stop


def cleaned():
    """Original ID to its ledger entry, leaving out finished ones."""
    entries = {}
    for entry in ledger():
        if entry["event"] == "copied":
            entries[entry["original"]] = {**entry, "state": "copied"}
        elif entry["event"] == "trashed":
            entries[entry["original"]]["state"] = "trashed"
        elif entry["event"] in ("undone", "deleted"):
            entries.pop(entry["original"], None)
    return entries


def undo(gmail, entry):
    original, copy = entry["original"], entry["copy"]
    if gmail.message(original) is None:
        stop("the original no longer exists, so the copy was left alone.")
    if entry["state"] == "trashed":
        gmail.call("POST", f"/messages/{original}/untrash")

    expected = set(entry["labels"])
    after_untrash = set(gmail.message(original).get("labelIds", []))
    missing, extra = expected - after_untrash, after_untrash - expected
    if missing or extra:
        print(f"  Untrash alone left labels different: missing {sorted(missing)}, extra {sorted(extra)}. Fixing them.")
        gmail.call("POST", f"/messages/{original}/modify",
                   json={"addLabelIds": sorted(missing), "removeLabelIds": sorted(extra)})
    restored = gmail.message(original)
    if "TRASH" in restored.get("labelIds", []):
        stop("the original is still in Trash, so the copy was left alone.")

    gmail.call("DELETE", f"/messages/{copy}")
    record("undone", original=original, copy=copy)
    report({
        "labels and read state": (set(restored.get("labelIds", [])) == expected, ""),
        "conversation": (restored["threadId"] == entry["thread"], ""),
        "copy is gone": (gmail.message(copy) is None, ""),
    })


def delete(gmail, entry):
    original, copy = entry["original"], entry["copy"]
    message = gmail.message(original)
    if message is None:
        stop("the original no longer exists.")
    if entry["state"] != "trashed" or "TRASH" not in message.get("labelIds", []):
        stop("the original isn't in Trash.")
    if gmail.message(copy) is None:
        stop("the copy no longer exists, so the original was left alone.")

    gmail.call("DELETE", f"/messages/{original}")
    record("deleted", original=original, copy=copy)
    report({
        "original is gone": (gmail.message(original) is None, ""),
        "copy still exists": (gmail.message(copy) is not None, ""),
    })
    print("  Compare the storage total at https://one.google.com/storage now and later.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Undo or finish a cleaned message.")
    parser.add_argument("action", choices=["list", "undo", "delete"])
    parser.add_argument("original", nargs="?", help="the original message's ID, from the list")
    args = parser.parse_args()

    entries = cleaned()
    if args.action == "list":
        for entry in entries.values():
            print(f"{entry['original']}  {entry['action']}  original is {'in Trash' if entry['state'] == 'trashed' else 'still in place'}")
        print(f"{len(entries)} messages.")
    elif args.original not in entries:
        stop("give an original message ID from 'originals.py list'.")
    else:
        (undo if args.action == "undo" else delete)(connect(), entries[args.original])
