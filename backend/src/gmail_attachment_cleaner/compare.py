"""Checking a copy against the email it will replace, before it is added to Gmail.

Later, the copy that Gmail stored is compared with the one the app built. That can't show a mistake made in
building it, because both would have it. So this compares the copy with the original itself, without asking
rebuild.py what it changed.
"""

import html
import re
from email import message_from_bytes

from .content import decode_exactly
from .email_parts import MARKER, Email, split
from .imap import HEADER, Section
from .rebuild import Built

_CONTENT = {"content-type", "content-transfer-encoding", "content-disposition", "content-id", "mime-version"}
# In the header of a part that the app changed, the lines about how it is stored. The first two also say
# what it is, so they are compared by parameter instead.
_STORED = {
    *("content-type", "content-disposition"),
    *("content-transfer-encoding", "content-md5", "content-length", "mime-version"),
}
_OF_THE_FILE = {"name", "filename", "size"}  # the parameters that change with a file
_HTML_NOTE = rb'<div style="margin-top:16px;color:#555">\[[^<]*(?:<br>[^<]*)*\]</div>'


def lost(email: Email, built: Built) -> str | None:
    """What the copy has lost of the original that it shouldn't have, or None if it has everything."""
    outline, made = email.outline, split(built.raw)
    smaller = {file.part: file.new_size for file in built.files if file.new_size is not None}
    texts = {text.part: text for text in outline.text_parts}
    kept = outline.kept() + ([a.part for a in outline.attachments] if smaller else [])
    if not kept:  # only the note is left, so the header describes that instead
        return None if _about(email.header()) == _about(made[HEADER]) else "header"
    if _lines(email.header()) != _lines(made[HEADER]):
        return "header"

    found = [s.part for s in made if s != HEADER and not s.part.endswith(".MIME")]
    if len(found) == len(kept) + 1:  # the note has a part of its own, at the end
        note = found.pop()
        if not (decode_exactly(made[Section(note)], "base64") or b"").startswith(b"["):
            return "parts"
    if len(found) != len(kept):
        return "parts"
    for old, new in zip(sorted(kept, key=lambda part: [*map(int, part.split("."))]), found, strict=True):
        before, after = email.body(old), made[Section(new)]
        about, now = email.header(old), made[Section(f"{new}.MIME")]
        if before == after and _lines(about) == _lines(now):
            continue
        if old in outline.untouched:
            return "untouched"
        after = decode_exactly(after, "base64")  # how the app stores what it changes
        if old in texts:
            before = decode_exactly(before, texts[old].encoding)
            if before is None or after is None or not _same_text(before, about, after, now, built):
                return "text"
            if _says(about, {"charset"}) != _says(now, {"charset"}):
                return "text"
        elif (
            after is None
            or len(after) != smaller.get(old)
            or _says(about, _OF_THE_FILE) != _says(now, _OF_THE_FILE)
        ):
            return "file"
    return None


def _says(header: bytes, changing: set[str]) -> list[tuple]:
    """What a part's header says, apart from how the part is stored, and the parameters that may change."""
    message = message_from_bytes(header)
    if "Content-Type" not in message:
        message["Content-Type"] = "text/plain"  # which is what that means
    found = [
        (name.lower(), " ".join(str(value).split()))
        for name, value in message.items()
        if name.lower() not in _STORED
    ]
    for line in ("content-type", "content-disposition"):
        for name, value in message.get_params([], header=line):
            if (name := name.lower()) not in changing:
                # A photo that was HEIC is a JPEG after it was made smaller.
                name = "image/jpeg" if name in ("image/heic", "image/heif") else name
                found.append((line, name, value))
    return sorted(found, key=repr)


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
