"""Test F: add copies of a real email with its photos in each image format, to see which ones mail apps can show.

    uv run formats.py EMAIL

EMAIL is a saved original, such as one in scratch/google-api-test/originals.
Each copy keeps the email's structure, so photos shown in the text stay there.
"""

import argparse
import io
import time
from email import message_from_bytes
from email.utils import format_datetime, make_msgid
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageOps

from common import connect, record
from rebuild import _PARSE, _serialize, _set_image

MEGAPIXELS = 2
# Each format's own quality scale differs, so these aim for similar-looking results.
FORMATS = [
    ("JPEG", "jpeg", {"quality": 80, "optimize": True}),
    ("WebP", "webp", {"quality": 80}),
    ("AVIF", "avif", {"quality": 60}),
    ("HEIC", "heic", {"quality": 60}),
]


def convert(data, name, options):
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    scale = min(1, (MEGAPIXELS * 1_000_000 / (image.width * image.height)) ** 0.5)
    image = image.resize((round(image.width * scale), round(image.height * scale)), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "HEIF" if name == "HEIC" else name, **options)
    return out.getvalue()


def copy_in_format(raw, name, subtype, options):
    """The email with every photo converted, a new subject and Message-ID, and the total photo size."""
    root = message_from_bytes(raw, policy=_PARSE)
    total = 0
    for part in root.walk():
        if part.get_content_maintype() == "image":
            data = convert(part.get_payload(decode=True), name, options)
            _set_image(part, data, subtype)
            total += len(data)
    root.replace_header("Subject", f"Format test {name}: {root['Subject']}")
    root.replace_header("Message-ID", make_msgid(domain="example.com"))
    root.replace_header("Date", format_datetime(datetime.now(timezone.utc)))
    return _serialize(root.as_bytes(policy=_PARSE), root), total


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Add copies of an email with its photos in each format.")
    parser.add_argument("email")
    args = parser.parse_args()

    gmail = connect()
    raw = Path(args.email).read_bytes()
    for name, subtype, options in FORMATS:
        built, total = copy_in_format(raw, name, subtype, options)
        added = gmail.insert(built, ["INBOX", "UNREAD"])
        record("added", id=added["id"], kind="formats")
        print(f"{name:5} photos {total // 1024:5} KB  https://mail.google.com/mail/#all/{added['id']}")
        time.sleep(1)  # keeps them in order in the inbox
