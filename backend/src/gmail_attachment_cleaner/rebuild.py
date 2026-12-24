"""Building the copy of an email without its attachments, or with smaller ones, from the parts it keeps.

Works on bytes and never touches Gmail. What is removed is never needed: only its name and size, for the
note. Everything kept goes into the copy exactly as Gmail stores it, apart from the text the note is added
to.
"""

import base64
import binascii
import codecs
import html
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from .content import encoding_name, message_text
from .email_parts import MARKER, PARSE, Email, boundary, line_name, lines, parsed, sections
from .files import unnamed
from .imap import Section, TextPart

# Attachments that show a message is signed or encrypted. Any change would break that.
SIGNATURES = {
    *("application/pkcs7-signature", "application/x-pkcs7-signature"),
    *("application/pkcs7-mime", "application/x-pkcs7-mime"),
    *("application/pgp-signature", "application/pgp-encrypted"),
}

_CONTENT_HEADERS = {b"content-type", b"content-transfer-encoding", b"content-disposition", b"content-id"}
_ENCODED_WORD = re.compile(rb"=\?[^?\s]+\?[bq]\?[^?]*\?=", re.I)
_PLAIN = b'Content-Type: text/plain; charset="utf-8"\r\nContent-Transfer-Encoding: base64\r\n'

type Reason = Literal["signed", "nothing", "only_text", "unreadable", "damaged"]


class CannotRebuild(Exception):
    def __init__(self, reason: Reason):
        super().__init__(reason)
        self.reason: Reason = reason


@dataclass(frozen=True)
class Changed:
    """A file that was removed or made smaller, by the name it has afterwards."""

    part: str
    name: str
    size: int
    new_size: int | None = None  # None if it was removed


@dataclass(frozen=True)
class Built:
    raw: bytes
    files: list[Changed]
    text: str  # what the email says now, as plain text


@dataclass(frozen=True)
class Smaller:
    """A picture made smaller, as a JPEG, or a video, as the kind of file it was."""

    data: bytes
    was: int  # bytes
    video: bool = False


def without_attachments(email: Email, mark: str) -> Built:
    """The message without its attachments, with a note of what was removed. `mark` goes in its header."""
    _check(email)
    needed = sections(email.outline)
    if any(section not in email.parts for section in needed):
        raise CannotRebuild("unreadable")
    if any(_rewritten(email.parts[s]) for s in needed if s.part.endswith(".MIME")):
        raise CannotRebuild("damaged")
    if any(a.content_type in ("text/plain", "text/html") for a in email.outline.attachments) and not any(
        _says_something(email, text) for text in email.outline.text_parts
    ):
        raise CannotRebuild("only_text")
    return _Builder(email, "Attachments removed:").build(mark)


def _says_something(email: Email, text: TextPart) -> bool:
    if text.subtype not in ("plain", "html"):  # such as an invitation
        return True
    return bool(message_text(email.body(text.part), text.subtype, text.charset, text.encoding))


def _rewritten(header: bytes) -> bool:
    """Whether Gmail changed what the header of a part says when it sent it over IMAP.

    If it has a letter such as ü that isn't encoded as it should be, Gmail replaces the letter with U+FFFD, or
    encodes the whole line. The email's own header is read in a way that avoids this: see ImapMailbox.parts.
    That way isn't possible for a part, which may come after a large file.
    """
    if "\ufffd".encode() in header:
        return True
    about = [line.partition(b":")[2] for line in lines(header) if line_name(line) in _CONTENT_HEADERS]
    return any(value.strip() and not _ENCODED_WORD.sub(b"", value).strip() for value in about)


def with_smaller(email: Email, smaller: dict[str, Smaller], mark: str) -> Built:
    """The message with some of its pictures and videos replaced, by part number. Needs every part of it."""
    _check(email)
    if "" not in email.outline.groups or not smaller or not email.agrees():
        raise CannotRebuild("unreadable")
    kinds = {new.video for new in smaller.values()}
    what = "Pictures and videos" if len(kinds) == 2 else "Videos" if True in kinds else "Pictures"
    return _Builder(email, f"{what} made smaller:", smaller).build(mark)


def _check(email: Email) -> None:
    outline = email.outline
    if not outline.attachments:
        raise CannotRebuild("nothing")
    signed = {"signed", "encrypted"} & set(outline.groups.values())
    if signed or any(a.content_type in SIGNATURES for a in outline.attachments):
        raise CannotRebuild("signed")
    # A line ending cut in half. Programs disagree about where such a line ends, so the copy could lose it.
    if any(re.search(rb"\r(?!\n)", header) for header in email.headers()):
        raise CannotRebuild("damaged")
    for text in outline.text_parts:
        if text.size and email.parts.get(Section(text.part)) == b"":
            raise CannotRebuild("unreadable")
        header = email.parts.get(Section(f"{text.part}.MIME"))
        if header is not None and parsed(header).get_content_type() != f"text/{text.subtype}":
            raise CannotRebuild("unreadable")


class _Builder:
    def __init__(
        self,
        email: Email,
        heading: str,
        smaller: dict[str, Smaller] | None = None,  # None to remove every file
    ):
        self.email = email
        self.outline = outline = email.outline
        self.heading = heading
        self.smaller = smaller or {}
        self.texts = {text.part: text for text in outline.text_parts}
        self.files = {a.part: a for a in outline.attachments} if smaller else {}  # those kept
        names = {a.part: a.name or unnamed(a.content_type) for a in outline.attachments}
        if smaller:
            self.changed = [
                Changed(part, _as_jpg(names[part]), new.was, len(new.data)) for part, new in smaller.items()
            ]
        else:
            self.changed = [Changed(a.part, names[a.part], a.size) for a in outline.attachments]
        self.pictures = {  # those no longer there to show in the text
            content_id: names[part]
            for part, content_id in outline.content_ids.items()
            if part in names and not smaller
        }
        self.decoded = {
            text.part: _decoded(email, text)
            for text in outline.text_parts
            if Section(text.part) in email.parts
        }
        self.noted = self._where_the_note_goes()
        if any(self.decoded.get(part) is None for part in self.noted):
            self.noted = set()  # it can't be changed safely, so the note goes in a part of its own
        self.edited: dict[str, bytes] = {}  # the text parts changed, decoded

    def build(self, mark: str) -> Built:
        # An email the app made smaller before has a marker already.
        header = [line for line in lines(self.email.header()) if line_name(line) != MARKER.lower().encode()]
        marker = f"{MARKER}: {mark}\r\n".encode()
        kept = self.outline.text_parts or self.files
        body = self._group("") if "" in self.outline.groups and kept else None
        if body is not None:
            return Built(b"".join(header) + marker + b"\r\n" + body, self.changed, self._reads())
        # Nothing is left but the note, as when the whole message was one file.
        kept = [line for line in header if line_name(line) not in _CONTENT_HEADERS]
        if not any(line_name(line) == b"mime-version" for line in kept):
            marker += b"MIME-Version: 1.0\r\n"
        note = self._plain_note()
        raw = b"".join(kept) + marker + _PLAIN + b"\r\n" + _base64(note.encode())
        return Built(raw, self.changed, note.strip().replace("\r\n", "\n"))

    # The message's parts

    def _children(self, group: str) -> list[str]:
        parts = [*(g for g in self.outline.groups if g), *self.texts, *self.files]
        inside = [part for part in parts if part.rpartition(".")[0] == group]
        return sorted(inside, key=lambda part: int(part.rpartition(".")[2]))

    def _group(self, group: str) -> bytes | None:
        """A group's body with only the parts kept, or None if nothing in it is."""
        pieces = []
        for part in self._children(group):
            if part in self.texts:
                pieces.append(self._text(self.texts[part]))
            elif part in self.files:
                pieces.append(self._file(part))
            elif (body := self._group(part)) is not None:
                pieces.append(_part(self.email.header(part), body))
        if not pieces:
            return None
        if group == "" and not self.noted:
            if self.outline.groups[""] != "mixed":
                raise CannotRebuild("damaged")  # a part of its own could hide the others
            pieces.append(_PLAIN + b"\r\n" + _base64(self._plain_note().encode()))
        separator = boundary(self.email.header(group))
        if not separator:
            raise CannotRebuild("unreadable")
        edge = b"--" + separator
        return b"".join(edge + b"\r\n" + piece + b"\r\n" for piece in pieces) + edge + b"--\r\n"

    def _text(self, text: TextPart) -> bytes:
        """A text part, header and all: untouched, unless the note goes in it or it showed a picture."""
        header, stored = self.email.header(text.part), self.email.body(text.part)
        noted, markup = text.part in self.noted, text.subtype == "html"
        original = self.decoded[text.part]
        if original is None:
            return _part(header, stored)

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
            return _part(header, stored)
        self.edited[text.part] = data
        described = parsed(header)
        if charset != text.charset:
            described.set_param("charset", charset)
            self.texts[text.part] = TextPart(text.part, text.subtype, charset, text.encoding, text.size)
        del described["Content-Transfer-Encoding"]
        described["Content-Transfer-Encoding"] = "base64"
        return _part(described.as_bytes(policy=PARSE), _base64(data))

    def _file(self, part: str) -> bytes:
        """A file, header and all: untouched, unless it was made smaller."""
        header, stored = self.email.header(part), self.email.body(part)
        new = self.smaller.get(part)
        if new is None:
            return _part(header, stored)
        described = parsed(header)
        if self.files[part].content_type in ("image/heic", "image/heif"):
            described.set_type("image/jpeg")
            del described["MIME-Version"]  # set_type adds it
        old = self.files[part].name
        if (name := _as_jpg(old)) != old:
            for field, value in (("Content-Type", "name"), ("Content-Disposition", "filename")):
                if described.get_param(value, header=field) is not None:
                    charset = None if name.isascii() else "utf-8"
                    described.set_param(value, name, header=field, charset=charset)
        if described.get_param("size", header="Content-Disposition") is not None:
            described.set_param("size", str(len(new.data)), header="Content-Disposition")
        for gone in ("Content-Transfer-Encoding", "Content-MD5", "Content-Length"):
            del described[gone]
        described["Content-Transfer-Encoding"] = "base64"
        return _part(described.as_bytes(policy=PARSE), _base64(new.data))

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
        files = [f"{c.name} ({_sizes(c)})" for c in self.changed]
        space = "" if not after else "\r\n" if after.endswith("\n") else "\r\n\r\n"
        return space + "[" + "\r\n".join([self.heading, *files]) + "]\r\n"

    def _html_note(self) -> str:
        files = "".join(f"<br>{_escape(c.name)} ({_sizes(c)})" for c in self.changed)
        return f'<div style="margin-top:16px;color:#555">[{self.heading}{files}]</div>'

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
                    message_text(data or self.email.body(text.part), subtype, text.charset, encoding)
                )
        if not self.noted:
            said.append(self._plain_note().strip().replace("\r\n", "\n"))
        return "\n\n".join(filter(None, said))


def _part(header: bytes, body: bytes) -> bytes:
    return b"".join(lines(header)) + b"\r\n" + body


def _decoded(email: Email, text: TextPart) -> bytes | None:
    """A text part's bytes, or None if they aren't certain: changing a misread part would ruin it."""
    if encoding_name(text.encoding) == "base64":
        # In one whole piece. Mail programs may show only the first of several.
        try:
            base64.b64decode(b"".join(email.body(text.part).split()), validate=True)
        except binascii.Error:
            return None
    return email.decoded(text.part, text.encoding)


def _as_jpg(name: str) -> str:
    return re.sub(r"\.hei[cf]$", ".jpg", name, flags=re.I)


def _sizes(file: Changed) -> str:
    was = size_text(file.size)
    return was if file.new_size is None else f"{was} to {size_text(file.new_size)}"


def size_text(size: int) -> str:
    if size >= 1_000_000_000:
        return f"{size / 1e9:.1f} GB"
    return f"{size / 1e6:.1f} MB" if size >= 1_000_000 else f"{max(1, round(size / 1000))} KB"


def _edit(data: bytes, charset: str, change: Callable[[str], str]) -> tuple[bytes, str]:
    """Add to a text part's words, leaving every byte of them as it was. Returns its new character set too."""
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
        if text.encode("utf-8") == data:  # plain English letters, the same bytes in both
            return changed.encode("utf-8"), "utf-8"
        # Converting what the person's email says could garble it, because old programs often named the wrong
        # character set. So the note does without the characters this one lacks.
        return changed.encode(charset or "ascii", "nearest"), charset


def _nearest(error: UnicodeEncodeError) -> tuple[str, int]:
    """Plain letters for characters that a character set lacks: "e" for "é", a space for a special one."""

    def plain(character: str) -> str:
        if unicodedata.combining(character):
            return ""  # an accent, stored apart from its letter
        return unicodedata.normalize("NFKD", character).encode("ascii", "ignore").decode() or "?"

    return "".join(map(plain, error.object[error.start : error.end])), error.end


codecs.register_error("nearest", _nearest)


def _escape(text: str) -> str:
    """Text for HTML in any character set."""
    return html.escape(text).encode("ascii", "xmlcharrefreplace").decode()


def _replace_pictures(markup: str, pictures: dict[str, str]) -> str:
    """Swap the <img> tags of removed pictures for their names."""

    def swap(match: re.Match) -> str:
        source = re.search(r"""src\s*=\s*["']?cid:([^"'\s>]+)""", match.group(0), re.I)
        name = pictures.get(source.group(1)) if source else None
        return f"[Picture removed: {_escape(name)}]" if name else match.group(0)

    return re.sub(r"<img\b[^<>]*>", swap, markup, flags=re.I) if pictures else markup


def _add_html_note(markup: str, note: str) -> str:
    # Not found in markup.lower(), where some letters, such as the Turkish İ, become two and move the rest.
    ends = [match.start() for match in re.finditer("</body>", markup, re.I)]
    return markup[: ends[-1]] + note + markup[ends[-1] :] if ends else markup + note


def _base64(data: bytes) -> bytes:
    return base64.encodebytes(data).replace(b"\n", b"\r\n")
