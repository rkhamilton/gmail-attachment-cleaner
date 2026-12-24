"""An email taken apart: Gmail's description of it, and the parts that were downloaded.

Works on bytes and never touches Gmail. Whether an email may be changed is up to safety.py, and building its
copy is up to rebuild.py.
"""

import quopri
import re
from collections.abc import Iterator
from dataclasses import dataclass
from email import policy
from email.message import Message
from email.parser import BytesHeaderParser
from typing import Self

from .content import decode, decode_exactly, encoding_name
from .imap import HEADER, START, Outline, Section, header_end, is_whole

MARKER = "X-Gmail-Attachment-Cleaner"  # a header on every copy, so the app can recognize its own

# Python's email library may only describe a header, or change one that describes contents. It would change
# the line breaks and encoding of the others.
PARSE = policy.compat32.clone(linesep="\r\n", max_line_length=None, mangle_from_=False)

# The headers that say what a part contains. Only these may be different in a copy.
CONTENT_HEADERS = {b"content-type", b"content-transfer-encoding", b"content-disposition", b"content-id"}
_ENCODED_WORD = re.compile(rb"=\?[^?\s]+\?([bq])\?([^?]*)\?=", re.I)

type Parts = dict[Section, bytes]


def sections(outline: Outline) -> list[Section]:
    """What has to be read from Gmail to build a copy without the files, and to check that nothing else is
    missing from it: never an attachment, only its header."""
    files = [Section(f"{a.part}.MIME") for a in outline.attachments] if "" in outline.groups else []
    return kept(outline) + files


def kept(outline: Outline) -> list[Section]:
    """What a copy without the files is made of."""
    needed = [HEADER]
    if "" in outline.groups:
        needed += [Section(f"{group}.MIME") for group in outline.groups if group]
        for part in outline.kept():
            needed += [Section(f"{part}.MIME"), Section(part)]
    return needed


@dataclass(frozen=True)
class Email:
    """Its parts go by their IMAP number, such as "2.1". The email itself, or its outermost group, is ""."""

    outline: Outline
    parts: Parts  # exactly as stored. Without the files, unless the email was downloaded whole.
    size: int | None  # of the whole email, as Gmail says. None if it was downloaded whole: see `agrees`.

    @classmethod
    def from_raw(cls, outline: Outline, raw: bytes) -> Self:
        """A whole email. Gmail's description still decides which part is which: see `agrees`."""
        return cls(outline, split(raw), None)

    def header(self, part: str = "") -> bytes:
        return self.parts[Section(f"{part}.MIME") if part else HEADER]

    def body(self, part: str) -> bytes:
        return self.parts[Section(part)]

    def headers(self) -> Iterator[bytes]:
        """Every header that was downloaded: the email's own, and those of its parts."""
        return (data for section, data in self.parts.items() if _is_header(section))

    def decoded(self, part: str, encoding: str) -> bytes | None:
        """What a part contains, or None if that isn't certain. Its own header must agree with Gmail."""
        header = parsed(self.parts.get(Section(f"{part}.MIME"), self.header()))
        said = {encoding_name(str(value)) for value in header.get_all("Content-Transfer-Encoding", [""])}
        return decode_exactly(self.body(part), encoding) if said == {encoding_name(encoding)} else None

    def arrived_whole(self) -> bool:
        """Whether all of each part arrived over IMAP. Gmail gives no size for a header, but ends it with an
        empty line."""
        return all(
            header_end(data) == len(data)
            if _is_header(section)
            else is_whole(data, self.outline.sizes.get(section.part))
            for section, data in self.parts.items()
            if section != START  # which ends anywhere
        )

    def unexplained(self) -> int:
        """How many bytes of the email are in none of the headers, parts, and dividers that the app knows of.

        Needs every header. It can be a little below zero. For example, Gmail puts U+FFFD, three bytes long,
        for some letters that aren't encoded, and some emails lack their last divider.
        """
        # Gmail sends a line stored with a bare line feed a byte longer than that: see imap.is_whole.
        sizes = self.outline.sizes
        bare = any(len(self.parts.get(Section(part), b"")) > sizes[part] for part in self.outline.kept())
        ending = 1 if bare else 2

        def stored(data: bytes) -> int:
            return len(data) - (data.count(b"\r\n") if bare else 0)

        def longest(header: bytes) -> int:
            # Gmail joins a part's folded lines over IMAP. Most are folded after a semicolon. It also encodes
            # whole lines, which makes them several times longer.
            header = b"".join(map(without_encoding, lines(header))) + b"\r\n"
            return stored(header) + ending * len(re.findall(rb";(?!\r?\n)", header))

        def body(part: str) -> int:
            if part not in self.outline.groups:
                return sizes[part or "1"]
            divider = len(b"--" + boundary(self.header(part)))
            inside = self.outline.children(part)
            pieces = (longest(self.header(child)) + body(child) for child in inside)
            return sum(divider + ending + piece + ending for piece in pieces) + divider + len(b"--")

        return self.size - stored(self.header()) - stored(self._before_the_parts()) - body("")

    def _before_the_parts(self) -> bytes:
        """What the email says before its first divider, such as "This is a message in MIME format". Programs
        don't show it. Empty if that divider isn't in what was downloaded, or Gmail doesn't name it."""
        after = self.parts.get(START, b"")[len(self.header()) :]
        divider = self.outline.boundaries.get("")
        first = re.search(rb"^--" + re.escape(divider), after, re.M) if divider else None
        return after[: first.start()] if first else b""

    def agrees(self) -> bool:
        """Whether a whole email, once split, has exactly the parts, and the sizes, that Gmail describes."""
        files = {s.part for s in self.parts if not _is_header(s)}
        pieces = {s.part.removesuffix(".MIME") for s in self.parts if _is_header(s) and s != HEADER}
        described = {*(a.part for a in self.outline.attachments), *self.outline.kept()}
        if files != described or pieces - files != {group for group in self.outline.groups if group}:
            return False
        return all(len(self.body(part)) == self.outline.sizes.get(part) for part in files)


def _is_header(section: Section) -> bool:
    return section == HEADER or section.part.endswith(".MIME")


# Taking a whole email apart


def split(raw: bytes) -> Parts:
    """A whole email's parts under IMAP's names for them, each exactly as it is stored."""
    header, body = _halves(raw)
    parts = {HEADER: header}
    _divide(header, body, "", parts)
    return parts


def _halves(part: bytes) -> tuple[bytes, bytes]:
    """A part's header, with the empty line after it, and its body."""
    end = header_end(part)
    return (part, b"") if end is None else (part[:end], part[end:])


def _divide(header: bytes, body: bytes, section: str, parts: Parts) -> None:
    described = parsed(header)
    edge = boundary(header) if described.get_content_maintype() == "multipart" else None
    if not edge:
        parts[Section(section or "1")] = body
        return
    # The line ending before a boundary belongs to it. The one after is left for the next to use.
    edges = list(re.finditer(rb"(?:\A|\r?\n)--" + re.escape(edge) + rb"(--)?[ \t]*(?=\r?\n|\Z)", body))
    for number, found in enumerate(edges, 1):
        if found[1]:
            break
        following = edges[number] if number < len(edges) else None
        piece = body[found.end() : following.start() if following else len(body)]
        child = f"{section}.{number}" if section else str(number)
        parts[Section(f"{child}.MIME")], inside = _halves(re.sub(rb"\A\r?\n", b"", piece))
        _divide(parts[Section(f"{child}.MIME")], inside, child, parts)


# Headers


def lines(header: bytes) -> list[bytes]:
    """A header's lines, each with the folded lines that continue it."""
    text = re.sub(rb"\r?\n", b"\r\n", header).rstrip(b"\r\n") + b"\r\n"
    return re.findall(rb"[^\r\n]+\r\n(?:[ \t][^\r\n]*\r\n)*", text)


def line_name(line: bytes) -> bytes:
    return line.split(b":", 1)[0].strip().lower()


def is_encoded(line: bytes) -> bool:
    """Whether a line that says what a part contains is nothing but encoded words. No program writes such a
    line. Gmail makes them: see safety._has_a_header_that_gmail_changed."""
    value = line.partition(b":")[2].strip()
    return line_name(line) in CONTENT_HEADERS and bool(value) and not _ENCODED_WORD.sub(b"", value).strip()


def without_encoding(line: bytes) -> bytes:
    """About what such a line was before Gmail encoded it, and any other line as it is."""

    def said(word: re.Match) -> bytes:
        encoding, text = word.groups()
        return decode(text, "base64") if encoding in b"Bb" else quopri.decodestring(text, header=True)

    if not is_encoded(line):
        return line
    return _ENCODED_WORD.sub(said, re.sub(rb"\?=\s+=\?", b"?==?", line))  # the space between words isn't read


def parsed(header: bytes) -> Message:
    # Only as a header. Python's full parser looks for the divider itself, and raises if it is an odd one.
    return BytesHeaderParser(policy=PARSE).parsebytes(b"".join(lines(header)) + b"\r\n")


def boundary(header: bytes) -> bytes | None:
    """What separates the parts of a group, from the group's header. None if it has none that can be read."""
    try:
        found = parsed(header).get_boundary()
        # A long line may be folded inside the quotes. The line break isn't part of it, but the space is.
        return re.sub(r"[\r\n]", "", found).encode("ascii") if found else None
    except ValueError:  # letters that aren't plain English ones, or a character set that doesn't exist
        return None
