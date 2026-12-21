"""Building the copy of an email without its attachments, from only the parts it keeps.

Works on bytes and never touches Gmail. The attachments are never needed: only their names and sizes, for
the note. Everything kept goes into the copy exactly as Gmail stores it, apart from the text the note is
added to.
"""

import base64
import binascii
import html
import re
from collections.abc import Callable
from dataclasses import dataclass
from email import message_from_bytes, policy
from email.message import Message
from typing import Literal

from .content import message_text
from .imap import Outline, Section, TextPart

MARKER = "X-Gmail-Attachment-Cleaner"  # a header on every copy, so the app can recognise its own
HEADER = Section("HEADER")

# Attachments that show a message is signed or encrypted. Any change would break that.
SIGNATURES = {
    *("application/pkcs7-signature", "application/x-pkcs7-signature"),
    *("application/pkcs7-mime", "application/x-pkcs7-mime"),
    *("application/pgp-signature", "application/pgp-encrypted"),
}

_PARSE = policy.compat32.clone(linesep="\r\n", max_line_length=None, mangle_from_=False)
_CONTENT_HEADERS = {b"content-type", b"content-transfer-encoding", b"content-disposition", b"content-id"}
_PLAIN = b'Content-Type: text/plain; charset="utf-8"\r\nContent-Transfer-Encoding: base64\r\n'

type Reason = Literal["signed", "nothing", "unreadable"]


class CannotRebuild(Exception):
    def __init__(self, reason: Reason):
        super().__init__(reason)
        self.reason: Reason = reason


@dataclass(frozen=True)
class Removed:
    name: str
    size: int


@dataclass(frozen=True)
class Built:
    raw: bytes
    removed: list[Removed]
    text: str  # what the email says now, as plain text


def sections(outline: Outline) -> list[Section]:
    """What has to be read from Gmail to build the copy: never an attachment."""
    needed = [HEADER]
    if "" in outline.groups:
        needed += [Section(f"{group}.MIME") for group in outline.groups if group]
        for text in outline.text_parts:
            needed += [Section(f"{text.part}.MIME"), Section(text.part)]
    return needed


def without_attachments(outline: Outline, parts: dict[Section, bytes], mark: str) -> Built:
    """The message without its attachments, with a note of what was removed. `mark` goes in its header."""
    if not outline.attachments:
        raise CannotRebuild("nothing")
    signed = {"signed", "encrypted"} & set(outline.groups.values())
    if signed or any(a.content_type in SIGNATURES for a in outline.attachments):
        raise CannotRebuild("signed")
    if any(section not in parts for section in sections(outline)):
        raise CannotRebuild("unreadable")
    return _Builder(outline, parts).build(mark)


class _Builder:
    def __init__(self, outline: Outline, parts: dict[Section, bytes]):
        self.outline = outline
        self.parts = parts
        self.texts = {text.part: text for text in outline.text_parts}
        self.removed = [Removed(a.name or f"unnamed {a.content_type}", a.size) for a in outline.attachments]
        self.pictures = {
            outline.content_ids[a.part]: removed.name
            for a, removed in zip(outline.attachments, self.removed, strict=True)
            if a.part in outline.content_ids
        }
        self.decoded = {
            text.part: _decoded(parts.get(Section(text.part), b""), text.encoding)
            for text in outline.text_parts
        }
        self.noted = self._where_the_note_goes()
        if any(self.decoded[part] is None for part in self.noted):
            self.noted = set()  # it can't be changed safely, so the note goes in a part of its own
        self.edited: dict[str, bytes] = {}  # the text parts changed, decoded

    def build(self, mark: str) -> Built:
        header = _lines(self.parts[HEADER])
        marker = f"{MARKER}: {mark}\r\n".encode()
        body = self._group("") if "" in self.outline.groups and self.outline.text_parts else None
        if body is not None:
            return Built(b"".join(header) + marker + b"\r\n" + body, self.removed, self._reads())
        # Nothing is left but the note, as when the whole message was one file.
        kept = [line for line in header if _name(line) not in _CONTENT_HEADERS]
        if not any(_name(line) == b"mime-version" for line in kept):
            marker += b"MIME-Version: 1.0\r\n"
        note = self._plain_note()
        raw = b"".join(kept) + marker + _PLAIN + b"\r\n" + _base64(note.encode())
        return Built(raw, self.removed, note.strip().replace("\r\n", "\n"))

    # The message's parts

    def _children(self, group: str) -> list[str]:
        parts = [*(g for g in self.outline.groups if g), *self.texts]
        inside = [part for part in parts if part.rpartition(".")[0] == group]
        return sorted(inside, key=lambda part: int(part.rpartition(".")[2]))

    def _group(self, group: str) -> bytes | None:
        """A group's body with only the parts kept, or None if nothing in it is."""
        pieces = []
        for part in self._children(group):
            if part in self.texts:
                pieces.append(self._text(self.texts[part]))
            elif (body := self._group(part)) is not None:
                pieces.append(b"".join(_lines(self.parts[Section(f"{part}.MIME")])) + b"\r\n" + body)
        if not pieces:
            return None
        if group == "" and not self.noted:
            if self.outline.groups[""] != "mixed":
                raise CannotRebuild("unreadable")  # a part of its own could hide the others
            pieces.append(_PLAIN + b"\r\n" + _base64(self._plain_note().encode()))
        boundary = _parsed(self.parts[Section(f"{group}.MIME") if group else HEADER]).get_boundary()
        if not boundary:
            raise CannotRebuild("unreadable")
        edge = b"--" + boundary.encode("ascii", "surrogateescape")
        return b"".join(edge + b"\r\n" + piece + b"\r\n" for piece in pieces) + edge + b"--\r\n"

    def _text(self, text: TextPart) -> bytes:
        """A text part, header and all: untouched, unless the note goes in it or it showed a picture."""
        header, stored = self.parts[Section(f"{text.part}.MIME")], self.parts[Section(text.part)]
        noted, markup = text.part in self.noted, text.subtype == "html"
        original = self.decoded[text.part]
        if original is None:
            return b"".join(_lines(header)) + b"\r\n" + stored

        def change(words: str) -> str:
            if markup:
                words = _replace_pictures(words, self.pictures)
            if noted:
                words = (
                    _add_html_note(words, self._html_note()) if markup else words + self._plain_note(words)
                )
            return words

        data, charset = _edit(original, text.charset, change)
        if data == original:
            return b"".join(_lines(header)) + b"\r\n" + stored
        self.edited[text.part] = data
        described = _parsed(header)
        if charset != text.charset:
            described.set_param("charset", charset)
            self.texts[text.part] = TextPart(text.part, text.subtype, charset, text.encoding, text.size)
        del described["Content-Transfer-Encoding"]
        described["Content-Transfer-Encoding"] = "base64"
        lines = _lines(described.as_bytes(policy=_PARSE))
        return b"".join(lines) + b"\r\n" + _base64(data)

    # The note

    def _where_the_note_goes(self) -> set[str]:
        """The end of the message's text. If it comes in several versions, the end of each."""
        readable = [t.part for t in self.outline.text_parts if t.subtype in ("plain", "html")]
        if not readable:
            return set()
        group = readable[-1].rpartition(".")[0]
        while group and self.outline.groups.get(group) != "alternative":
            group = group.rpartition(".")[0]
        if self.outline.groups.get(group) != "alternative":
            return {readable[-1]}
        inside = f"{group}." if group else ""
        versions = {}
        for part in readable:
            if part.startswith(inside):
                versions[part.removeprefix(inside).partition(".")[0]] = part  # the last one in each version
        return set(versions.values())

    def _plain_note(self, after: str = "") -> str:
        lines = [f"{r.name} ({size_text(r.size)})" for r in self.removed]
        space = "" if not after else "\r\n" if after.endswith("\n") else "\r\n\r\n"
        return space + "[" + "\r\n".join(["Attachments removed:", *lines]) + "]\r\n"

    def _html_note(self) -> str:
        lines = "".join(f"<br>{_escape(r.name)} ({size_text(r.size)})" for r in self.removed)
        return f'<div style="margin-top:16px;color:#555">[Attachments removed:{lines}]</div>'

    def _reads(self) -> str:
        """What the message says, from its plain version if it has one."""
        readable = [t for t in self.texts.values() if t.subtype in ("plain", "html")]
        if not readable:
            return self._plain_note().strip().replace("\r\n", "\n")
        subtype = "plain" if any(t.subtype == "plain" for t in readable) else "html"
        said = []
        for text in readable:
            if text.subtype == subtype:
                data = self.edited.get(text.part)
                encoding = text.encoding if data is None else ""
                said.append(
                    message_text(data or self.parts[Section(text.part)], subtype, text.charset, encoding)
                )
        if not self.noted:
            said.append(self._plain_note().strip().replace("\r\n", "\n"))
        return "\n\n".join(filter(None, said))


def _decoded(stored: bytes, encoding: str) -> bytes | None:
    """A text part's bytes, or None if they aren't certain: changing a misread part would ruin it."""
    match encoding.lower():
        case "" | "7bit" | "8bit" | "binary":
            return stored
        case "quoted-printable":
            return binascii.a2b_qp(stored)
        case "base64":
            try:
                return base64.b64decode(b"".join(stored.split()), validate=True)
            except binascii.Error:
                return None
        case _:
            return None


def size_text(size: int) -> str:
    if size >= 1_000_000_000:
        return f"{size / 1e9:.1f} GB"
    return f"{size / 1e6:.1f} MB" if size >= 1_000_000 else f"{max(1, round(size / 1000))} KB"


def _edit(data: bytes, charset: str, change: Callable[[str], str]) -> tuple[bytes, str]:
    """Change a text part's words, leaving every other byte as it was. Returns its new character set too."""
    try:
        text = data.decode(charset or "ascii")
        exact = text.encode(charset or "ascii") == data
    except LookupError, UnicodeError:
        exact = False
    if not exact:
        # Not what it claims to be. Latin-1 stands for every byte as it is, so only the note is new.
        return change(data.decode("latin-1")).encode("latin-1", "replace"), charset
    changed = change(text)
    try:
        return changed.encode(charset or "ascii"), charset
    except UnicodeEncodeError:
        return changed.encode("utf-8"), "utf-8"


def _escape(text: str) -> str:
    """Text for HTML in any character set."""
    return html.escape(text).encode("ascii", "xmlcharrefreplace").decode()


def _replace_pictures(markup: str, pictures: dict[str, str]) -> str:
    """Swap the <img> tags of removed pictures for their names."""

    def swap(match: re.Match) -> str:
        source = re.search(r"""src\s*=\s*["']?cid:([^"'\s>]+)""", match.group(0), re.I)
        name = pictures.get(source.group(1)) if source else None
        return f"[Picture removed: {_escape(name)}]" if name else match.group(0)

    return re.sub(r"<img\b[^>]*>", swap, markup, flags=re.I) if pictures else markup


def _add_html_note(markup: str, note: str) -> str:
    end = markup.lower().rfind("</body>")
    return markup[:end] + note + markup[end:] if end >= 0 else markup + note


def _lines(header: bytes) -> list[bytes]:
    """A header's lines, each with the folded lines that continue it."""
    text = re.sub(rb"\r?\n", b"\r\n", header).rstrip(b"\r\n") + b"\r\n"
    return re.findall(rb"[^\r\n]+\r\n(?:[ \t][^\r\n]*\r\n)*", text)


def _name(line: bytes) -> bytes:
    return line.split(b":", 1)[0].strip().lower()


def _parsed(header: bytes) -> Message:
    return message_from_bytes(b"".join(_lines(header)) + b"\r\n", policy=_PARSE)


def _base64(data: bytes) -> bytes:
    return base64.encodebytes(data).replace(b"\n", b"\r\n")
