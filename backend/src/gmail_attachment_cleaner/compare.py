"""Checking a copy against the email it will replace, before it is added to Gmail.

Later, the copy that Gmail stored is compared with the one the app built. That can't show a mistake made in
building it, because both would have it. So this compares the copy with the original itself, without asking
rebuild.py what it changed.
"""

import html
import re
from email import message_from_bytes

from .content import decode_exactly
from .imap import Outline, Section
from .rebuild import HEADER, MARKER, Built, split

_CONTENT = {"content-type", "content-transfer-encoding", "content-disposition", "content-id", "mime-version"}
_HTML_NOTE = rb'<div style="margin-top:16px;color:#555">\[[^<]*(?:<br>[^<]*)*\]</div>'


def lost(outline: Outline, parts: dict[Section, bytes], built: Built) -> str | None:
    """What the copy has lost of the original that it shouldn't have, or None if it has everything."""
    made = split(built.raw)
    smaller = {file.part: file.new_size for file in built.files if file.new_size is not None}
    texts = {text.part: text for text in outline.text_parts}
    kept = [*texts, *(a.part for a in outline.attachments)] if smaller else list(texts)
    if not kept:  # only the note is left, so the header describes that instead
        return None if _about(parts[HEADER]) == _about(made[HEADER]) else "header"
    if _lines(parts[HEADER]) != _lines(made[HEADER]):
        return "header"

    found = [s.part for s in made if s != HEADER and not s.part.endswith(".MIME")]
    if len(found) == len(kept) + 1:  # the note has a part of its own, at the end
        note = found.pop()
        if not (decode_exactly(made[Section(note)], "base64") or b"").startswith(b"["):
            return "parts"
    if len(found) != len(kept):
        return "parts"
    for old, new in zip(sorted(kept, key=lambda part: [*map(int, part.split("."))]), found, strict=True):
        before, after = parts[Section(old)], made[Section(new)]
        about, now = parts[Section(f"{old}.MIME")], made[Section(f"{new}.MIME")]
        if before == after and _lines(about) == _lines(now):
            continue
        after = decode_exactly(after, "base64")  # how the app stores what it changes
        if old in texts:
            before = decode_exactly(before, texts[old].encoding)
            if before is None or after is None or not _same_text(before, about, after, now, built):
                return "text"
        elif after is None or len(after) != smaller.get(old):
            return "file"
    return None


def _same_text(before: bytes, about: bytes, after: bytes, now: bytes, built: Built) -> bool:
    """Whether a text part says what it did, apart from the app's notes. `about` and `now` are its headers."""
    old, new = message_from_bytes(about), message_from_bytes(now)
    if old.get_content_type() != new.get_content_type():
        return False
    if old.get_param("charset") != new.get_param("charset") and not before.isascii():
        return False  # the same bytes would mean something else
    if old.get_content_type() != "text/html":
        return after.startswith(before) and after[len(before) :].strip().startswith(b"[")
    names = [html.escape(file.name).encode("ascii", "xmlcharrefreplace") for file in built.files]
    pictures = b"|".join(re.escape(b"[Picture removed: " + name + b"]") for name in names)
    ours = _HTML_NOTE + rb"|<img\b[^<>]*>|" + pictures
    # Out of both, because the original may have notes from an earlier cleaning.
    return re.sub(ours, b"", before, flags=re.I) == re.sub(ours, b"", after, flags=re.I)


def _lines(header: bytes) -> list[bytes]:
    """A header's lines as they are, without the app's own."""
    marker = MARKER.lower().encode() + b":"
    return [line for line in re.split(rb"\r?\n", header) if line and not line.lower().startswith(marker)]


def _about(header: bytes) -> list[tuple[str, str]]:
    """What a header says, apart from what the email is made of."""
    ours = {*_CONTENT, MARKER.lower()}
    return [
        (name, str(value)) for name, value in message_from_bytes(header).items() if name.lower() not in ours
    ]
