"""Build a smaller copy of a message. Works on bytes only and never touches Gmail."""

import html
import io
import re
from dataclasses import dataclass
from email import encoders, message_from_bytes, policy
from email.header import decode_header, make_header
from email.message import Message

import pillow_heif
from PIL import Image, ImageOps

pillow_heif.register_heif_opener()

MAX_DIMENSION = 1600
JPEG_QUALITY = 80

_PARSE = policy.compat32.clone(linesep="\r\n", max_line_length=None, mangle_from_=False)
_CONTENT_HEADERS = {b"content-type", b"content-transfer-encoding", b"content-disposition", b"content-id"}


class CannotRebuild(Exception):
    """The message shouldn't be changed, with the reason."""


@dataclass
class Change:
    name: str
    before: int
    after: int  # 0 when removed


def size_text(size):
    return f"{size / 1_048_576:.1f} MB" if size >= 1_048_576 else f"{max(1, round(size / 1024))} KB"


def file_name(part):
    name = part.get_filename()
    if not name:
        return f"unnamed {part.get_content_type()}"
    try:
        return str(make_header(decode_header(name)))
    except (LookupError, UnicodeError, ValueError):
        return name


def is_attachment(part):
    if part.get_content_type() == "message/rfc822":
        return True
    if part.is_multipart():
        return False
    return (
        part.get_content_maintype() != "text"
        or part.get_content_disposition() == "attachment"
        or bool(part.get_filename())
    )


def content_size(part):
    if part.is_multipart():
        return len(part.as_bytes())
    return len(part.get_payload(decode=True) or b"")


def remove_attachments(raw):
    """The message without its attachments, and what was removed."""
    root = _parse(raw)
    changes, pictures = [], {}

    def note_removed(part):
        name = file_name(part)
        changes.append(Change(name, content_size(part), 0))
        if part["Content-ID"]:
            pictures[part["Content-ID"].strip().strip("<>")] = name

    def prune(part):
        kept = []
        for child in part.get_payload():
            if is_attachment(child):
                note_removed(child)
            elif child.is_multipart():
                prune(child)
                if child.get_payload():
                    kept.append(child)
            else:
                kept.append(child)
        part.set_payload(kept)

    if is_attachment(root):
        note_removed(root)
        _replace_with_empty_text(root)
    elif root.is_multipart():
        prune(root)
        if changes and not root.get_payload():
            _replace_with_empty_text(root)
    if not changes:
        return raw, []

    for part in root.walk():
        if part.get_content_type() == "text/html" and pictures:
            _set_text(part, _replace_pictures(_get_text(part), pictures))
    _add_note(root, "Attachments removed:", [f"{c.name} ({size_text(c.before)})" for c in changes])
    return _serialize(raw, root), changes


def downsize_images(raw):
    """The message with smaller pictures, and what was resized."""
    root = _parse(raw)
    changes = []
    for part in list(root.walk()):
        if part.is_multipart() or part.get_content_maintype() != "image":
            continue
        before = part.get_payload(decode=True) or b""
        smaller = _smaller_image(before)
        if smaller is None:
            continue
        data, subtype = smaller
        old_name = file_name(part)
        _set_image(part, data, subtype)
        changes.append(Change(old_name, len(before), len(data)))
    if not changes:
        return raw, []
    _add_note(root, "Pictures made smaller:",
              [f"{c.name} ({size_text(c.before)} to {size_text(c.after)})" for c in changes])
    return _serialize(raw, root), changes


def _parse(raw):
    root = message_from_bytes(raw, policy=_PARSE)
    for part in root.walk():
        if part.get_content_type() in (
            "multipart/signed", "multipart/encrypted", "application/pkcs7-mime", "application/x-pkcs7-mime",
        ):
            raise CannotRebuild("it is signed or encrypted, and a change would break that")
    return root


def _serialize(raw, root):
    """Keep the original header lines byte for byte, except the ones describing the content."""
    header_lines, _ = _split(raw)
    new_header_lines, new_body = _split(root.as_bytes(policy=_PARSE))
    kept = [h for h in header_lines if _header_name(h) not in _CONTENT_HEADERS]
    content = [h for h in new_header_lines if _header_name(h) in _CONTENT_HEADERS]
    if not any(_header_name(h) == b"mime-version" for h in kept):
        content.insert(0, b"MIME-Version: 1.0\r\n")
    return b"".join(kept + content) + b"\r\n" + new_body


def _split(raw):
    """Header lines (folded lines kept together) and the body."""
    match = re.search(rb"\r?\n\r?\n", raw)
    head, body = (raw[: match.start()], raw[match.end():]) if match else (raw, b"")
    return re.findall(rb"[^\r\n]+\r\n(?:[ \t][^\r\n]*\r\n)*", re.sub(rb"\r?\n", b"\r\n", head) + b"\r\n"), body


def _header_name(line):
    return line.split(b":", 1)[0].strip().lower()


def _replace_with_empty_text(root):
    for header in ("Content-Type", "Content-Transfer-Encoding", "Content-Disposition", "Content-ID"):
        del root[header]
    root["Content-Type"] = 'text/plain; charset="utf-8"'
    root.set_payload("")


def _get_text(part):
    data = part.get_payload(decode=True) or b""
    for charset in (part.get_content_charset(), "utf-8"):
        try:
            return data.decode(charset or "ascii")
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("latin-1")


def _set_text(part, text):
    """Replace a part's text, keeping its character set when the new text fits in it."""
    charset = part.get_content_charset() or "utf-8"
    try:
        data = text.encode(charset)
    except (LookupError, UnicodeEncodeError):
        charset, data = "utf-8", text.encode("utf-8")
    part.set_param("charset", charset)
    del part["Content-Transfer-Encoding"]
    part.set_payload(data)
    encoders.encode_base64(part)


def _replace_pictures(markup, pictures):
    """Swap <img> tags for removed inline pictures with their names."""
    def swap(match):
        source = re.search(r"""src\s*=\s*["']?cid:([^"'\s>]+)""", match.group(0), re.I)
        name = pictures.get(source.group(1)) if source else None
        return f"[Picture removed: {html.escape(name)}]" if name else match.group(0)
    return re.sub(r"<img\b[^>]*>", swap, markup, flags=re.I)


def _add_note(root, title, lines):
    """Add the note to the end of the message text, in every version of that text."""
    texts = [(part, parent) for part, parent in _leaves(root)
             if part.get_content_type() in ("text/plain", "text/html") and not is_attachment(part)]
    if not texts:
        note_part = Message(policy=_PARSE)
        note_part["Content-Type"] = 'text/plain; charset="utf-8"'
        root.attach(note_part)
        texts = [(note_part, root)]
    last, parent = texts[-1]
    if parent is not None and parent.get_content_type() == "multipart/related":
        # HTML with inline pictures: the plain version sits one level up.
        parent = next((p for p in root.walk() if p.get_content_type() == "multipart/alternative"
                       and any(child is parent for child in p.get_payload())), parent)
    if parent is not None and parent.get_content_type() == "multipart/alternative":
        inside = {id(p) for p in parent.walk()}
        targets = [part for part, _ in texts if id(part) in inside]
    else:
        targets = [last]

    for part in targets:
        text = _get_text(part)
        if part.get_content_type() == "text/html":
            items = "".join(f"<br>{html.escape(line)}" for line in lines)
            note = f'<div style="margin-top:16px;color:#555">[{html.escape(title)}{items}]</div>'
            end = text.lower().rfind("</body>")
            text = text[:end] + note + text[end:] if end >= 0 else text + note
        else:
            separator = "\r\n\r\n" if text else ""
            text = text + separator + "[" + "\r\n".join([title, *lines]) + "]\r\n"
        _set_text(part, text)


def _leaves(part, parent=None):
    if part.is_multipart() and part.get_content_type() != "message/rfc822":
        for child in part.get_payload():
            yield from _leaves(child, part)
    else:
        yield part, parent


def _smaller_image(data):
    """(bytes, subtype) for a smaller version, or None if it wouldn't save at least 10%."""
    try:
        image = Image.open(io.BytesIO(data))
        # iPhone photos are MPO files, with a hidden second image for HDR or depth.
        # Only the main image is kept. Animations are left alone.
        if image.format != "MPO" and getattr(image, "is_animated", False):
            return None
        image = ImageOps.exif_transpose(image)
        image.thumbnail((MAX_DIMENSION, MAX_DIMENSION), Image.Resampling.LANCZOS)
    except (OSError, ValueError):
        return None  # not a picture that Pillow can read, such as SVG
    out = io.BytesIO()
    extra = {"icc_profile": image.info["icc_profile"]} if image.info.get("icc_profile") else {}
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        subtype = "png"
        image.save(out, "PNG", optimize=True, **extra)
    else:
        subtype = "jpeg"
        image.convert("RGB").save(out, "JPEG", quality=JPEG_QUALITY, optimize=True, exif=image.getexif(), **extra)
    return (out.getvalue(), subtype) if out.tell() < 0.9 * len(data) else None


def _set_image(part, data, subtype):
    had_name = part.get_filename()
    name = file_name(part)
    if part.get_content_subtype() != subtype:
        name = re.sub(r"\.\w+$", "", name) + "." + {"jpeg": "jpg"}.get(subtype, subtype)
    part.set_type(f"image/{subtype}")
    if had_name:
        charset = None if name.isascii() else "utf-8"
        part.set_param("name", name, charset=charset)
        if part["Content-Disposition"]:
            part.set_param("filename", name, header="Content-Disposition", charset=charset)
    del part["Content-Transfer-Encoding"]
    part.set_payload(data)
    encoders.encode_base64(part)
