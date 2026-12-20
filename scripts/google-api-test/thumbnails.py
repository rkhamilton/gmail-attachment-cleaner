"""Test E: make photo thumbnails from only the first part of each file.

    uv run thumbnails.py

Reads only. Saves what it makes in scratch/google-api-test/thumbnails/ to look at.
"""

import argparse
import base64
import io
import time

from PIL import ExifTags, Image

import rebuild  # noqa: F401  (lets Pillow open HEIC photos)
from common import BULK_LABEL, PRIVATE, connect, connect_imap
from imap_index import index

FIRST_BYTES = 64 * 1024
THUMBNAIL_START, THUMBNAIL_LENGTH = 0x0201, 0x0202


def fetch(imap, uid, section, count=None):
    """An attachment, or its first `count` encoded bytes, with the time taken."""
    start = time.monotonic()
    part = f"BODY.PEEK[{section}]" + (f"<0.{count}>" if count else "")
    _, data = imap.uid("FETCH", uid, f"({part})")
    encoded = b"".join(data[0][1].split())
    return base64.b64decode(encoded[: len(encoded) // 4 * 4]), time.monotonic() - start


def embedded_preview(data):
    """The small preview that cameras store at the start of a photo, or None."""
    try:
        exif_bytes = Image.open(io.BytesIO(data)).info.get("exif", b"")
        exif = Image.Exif()
        exif.load(exif_bytes)
        details = exif.get_ifd(ExifTags.IFD.IFD1)
        start = len(b"Exif\0\0") + details[THUMBNAIL_START]
        preview = exif_bytes[start:start + details[THUMBNAIL_LENGTH]]
        Image.open(io.BytesIO(preview)).load()
        return preview
    except (KeyError, OSError, SyntaxError, ValueError):
        return None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Make thumbnails from the first part of each photo.")
    parser.add_argument("--limit", type=int, default=30, help="most photos to try (default 30)")
    args = parser.parse_args()

    connect()  # checks the account
    imap = connect_imap()
    messages, _ = index(imap, f'has:attachment -label:"{BULK_LABEL}"')
    photos = [(m, a) for m in messages for a in m.attachments if a.content_type.startswith("image/")][: args.limit]
    folder = PRIVATE / "thumbnails"
    folder.mkdir(parents=True, exist_ok=True)

    worked, part_time, full_time, full_bytes = 0, 0.0, 0.0, 0
    for message, attachment in photos:
        beginning, part_seconds = fetch(imap, message.uid, attachment.section, FIRST_BYTES * 4 // 3)
        preview = embedded_preview(beginning)
        whole, full_seconds = fetch(imap, message.uid, attachment.section)
        part_time, full_time, full_bytes = part_time + part_seconds, full_time + full_seconds, full_bytes + len(whole)
        if preview:
            worked += 1
            (folder / f"{message.id}-{attachment.section}.jpg").write_bytes(preview)
        print(f"{'preview' if preview else 'none   '}  first part {part_seconds:.2f} s, whole {full_seconds:.2f} s  "
              f"{attachment.content_type}  {len(whole) / 1_048_576:.1f} MB  {attachment.name}")
    imap.logout()

    if photos:
        print(f"\n{worked} of {len(photos)} photos had a preview in the first {FIRST_BYTES // 1024} KB.")
        print(f"First parts took {part_time:.1f} s. Whole photos took {full_time:.1f} s for {full_bytes / 1_048_576:.0f} MB.")
        print(f"Thumbnails are in {folder}")
    else:
        print("No photos found.")
