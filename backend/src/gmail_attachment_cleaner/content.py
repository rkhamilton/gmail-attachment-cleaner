"""Turning parts downloaded from Gmail into what the list shows: the start of the text, and thumbnails."""

import base64
import binascii
import codecs
import io
import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from itertools import pairwise

import pillow_heif
from PIL import Image, ImageOps, UnidentifiedImageError

pillow_heif.register_heif_opener()  # pictures from iPhones

TEXT_BYTES = 2048  # downloaded from the start of a message's text
TEXT_KEPT = 200  # characters kept
PICTURE_START = 64 * 1024  # bytes from the start of a JPEG, where phone cameras put a small preview
WHOLE_PICTURE = 1_000_000  # pictures without a preview get a thumbnail from the whole file below this size
THUMBNAIL_SIDE = 384  # pixels: the Large tile (188 px) on a sharp screen
THUMBNAIL_QUALITY = 80


def encoded_length(decoded: int, encoding: str) -> int:
    """How many stored bytes hold the first `decoded` bytes of a part."""
    if encoding.lower() == "base64":
        # Lines of 76 characters and a line ending hold 57 bytes each.
        return -(-decoded // 57) * 78
    return decoded


class Uncertain(ValueError):
    """What a file really contains can't be told, because it is stored in a damaged or unusual way."""


def encoding_name(encoding: str) -> str:
    """A Content-Transfer-Encoding in the usual form, with the four that change nothing as ""."""
    name = encoding.partition(";")[0].strip(" \t\"'").lower()
    return "" if name in ("7bit", "8bit", "binary") else name


def decode_exactly(data: bytes, encoding: str) -> bytes | None:
    """Undo a whole part's Content-Transfer-Encoding, or None unless it is certain what the part contains.

    For anything that stays after the original is gone. A wrong guess there would lose what was in it.
    """
    match encoding_name(encoding):
        case "":
            return data
        case "base64":
            return _exact_base64(data)
        case "quoted-printable":
            # Each "=" begins a byte's code, or ends a line that goes on, maybe with spaces added on the way.
            if re.search(rb"=(?![0-9A-Fa-f]{2}|[ \t]*(?:\r?\n|\Z))", data):
                return None
            return re.sub(
                rb"=(?:([0-9A-Fa-f]{2})|[ \t]*(?:\r?\n|\Z))",
                lambda code: bytes.fromhex(code[1].decode()) if code[1] else b"",
                data,
            )
        case _:
            return None


def _exact_base64(data: bytes) -> bytes | None:
    lines = [line for each in data.splitlines() if (line := each.strip())]
    compact = b"".join(lines)
    if not re.fullmatch(rb"[A-Za-z0-9+/=]*", compact):
        return None
    # A word that got in between the lines can look like base64 too. But every line has the same length, until
    # the last one before an ending.
    width = None
    for line, following in pairwise(lines):
        if line.endswith(b"="):
            width = None
        elif len(line) != (width or len(line)) or len(following) > len(line):
            return None
        else:
            width = len(line)
    # Several pieces may come one after another, each with its own ending. Only a single one may lack it.
    pieces = re.findall(rb"([^=]*)(=*)", compact)[:-1]  # without the empty match at the end
    decoded = []
    for piece, ending in pieces:
        missing = -len(piece) % 4
        if missing == 3 or (len(ending) != missing and (ending or len(pieces) > 1)):
            return None
        decoded.append(base64.b64decode(piece + b"=" * missing, validate=True))
    return b"".join(decoded)


def decode(data: bytes, encoding: str, complete: bool = True) -> bytes:
    """Undo a part's Content-Transfer-Encoding as well as it can be, to show it.

    `complete` is False when only its start was downloaded.
    """
    match encoding_name(encoding):
        case "base64":
            compact = re.sub(rb"[^A-Za-z0-9+/=]", b"", data)
            # Usually one piece, but there may be several one after another, each with its own ending. Given
            # them together, Python can return wrong bytes without an error: older versions stop at the first
            # ending, and newer ones can garble what follows it. So each piece is decoded by itself.
            pieces = [piece for piece in compact.split(b"=") if piece]
            if pieces and not complete:
                pieces[-1] = pieces[-1][: len(pieces[-1]) // 4 * 4]  # cut where the download ended
            # A stray last character can't encode a byte.
            whole = [p[:-1] if len(p) % 4 == 1 else p for p in pieces]
            return b"".join(base64.b64decode(p + b"=" * (-len(p) % 4)) for p in whole)
        case "quoted-printable":
            if not complete:
                data = re.sub(rb"=[0-9A-Fa-f]?$", b"", data)  # a code cut in half
            return binascii.a2b_qp(data)
        case _:
            return data


def to_text(data: bytes, charset: str) -> str:
    try:
        codecs.lookup(charset or "utf-8")
    except LookupError:
        charset = "utf-8"
    # A character cut in half at the end becomes a replacement character, which is dropped.
    text = data.decode(charset or "utf-8", "replace").rstrip("\ufffd")
    if "\ufffd" in text and codecs.lookup(charset or "utf-8").name in ("ascii", "utf-8"):
        # Old programs often didn't say what they used. If it isn't UTF-8 either, it was most likely Windows'.
        text = data.decode("utf-8", "replace").rstrip("\ufffd")
        if "\ufffd" in text and text.replace("\ufffd", "").isascii():
            text = data.decode("windows-1252", "replace")
    return text


class _TextOfHtml(HTMLParser):
    """The words of an email's HTML, as a reader sees them: no styles, scripts or hidden head."""

    SKIP = {"style", "script", "head", "title", "template"}
    BREAKS = {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "table", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.pieces: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BREAKS:
            self.pieces.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in self.BREAKS:
            self.pieces.append("\n")

    def handle_data(self, data):
        if not self.skipping:
            self.pieces.append(data)


def html_to_text(html: str) -> str:
    parser = _TextOfHtml()
    parser.feed(html)
    parser.close()
    lines = (re.sub(r"[ \t\xa0\u200b]+", " ", line).strip() for line in "".join(parser.pieces).split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def message_text(data: bytes, subtype: str, charset: str, encoding: str, complete: bool = True) -> str:
    """A text part as plain text, with its paragraphs."""
    text = to_text(decode(data, encoding, complete), charset)
    if subtype == "html":
        return html_to_text(text)
    return re.sub(r"\n{3,}", "\n\n", text.replace("\r\n", "\n")).strip()


def text_start(data: bytes, subtype: str, charset: str, encoding: str, complete: bool) -> str:
    """The first words of a message, on one line, as the list shows them."""
    text = message_text(data, subtype, charset, encoding, complete)
    return re.sub(r"\s+", " ", text).strip()[:TEXT_KEPT]


# Thumbnails

PICTURE_DATA = 0xDA  # the marker in a JPEG where the picture itself begins


def embedded_preview(start: bytes) -> tuple[bytes, int] | None:
    """The small preview a camera put in a JPEG's EXIF data, and the picture's orientation (EXIF 1–8).

    Only the start of the file is needed: the EXIF data comes before the picture itself.
    """
    for marker, segment in segments(start):
        if marker == 0xE1 and segment.startswith(b"Exif\x00\x00"):
            return _exif_preview(segment[6:])
    return None


def segments(jpeg: bytes) -> Iterator[tuple[int, bytes]]:
    """The marker and contents of each block of a JPEG before the picture data. The last may be cut short.

    If the picture data is reached, PICTURE_DATA comes last, without contents.
    """
    if not jpeg.startswith(b"\xff\xd8"):
        return
    position = 2
    while position + 4 <= len(jpeg) and jpeg[position] == 0xFF:
        marker = jpeg[position + 1]
        if marker == 0xFF:  # the standard allows any number of these before a block
            position += 1
            continue
        if marker == PICTURE_DATA:
            yield marker, b""
        if marker in (0xD9, PICTURE_DATA):  # 0xD9 is the end of the file
            return
        (length,) = struct.unpack(">H", jpeg[position + 2 : position + 4])
        yield marker, jpeg[position + 4 : position + 2 + length]
        position += 2 + length


def _exif_preview(tiff: bytes) -> tuple[bytes, int] | None:
    try:
        order = {b"II": "<", b"MM": ">"}[tiff[:2]]

        def number(fmt: str, at: int) -> int:
            return struct.unpack(order + fmt, tiff[at : at + struct.calcsize(fmt)])[0]

        def entries(ifd: int) -> tuple[dict[int, int], int]:
            count = number("H", ifd)
            tags = {}
            for n in range(count):
                at = ifd + 2 + n * 12
                tag, kind = number("H", at), number("H", at + 2)
                tags[tag] = number("H", at + 8) if kind == 3 else number("I", at + 8)
            return tags, number("I", ifd + 2 + count * 12)

        first, next_ifd = entries(number("I", 4))
        if not next_ifd:
            return None
        second, _ = entries(next_ifd)
        offset, length = second.get(0x0201), second.get(0x0202)
        if not offset or not length or offset + length > len(tiff):
            return None
        return tiff[offset : offset + length], first.get(0x0112, 1)
    except KeyError, IndexError, struct.error:
        return None


# What a picture is, for the app's records


@dataclass(frozen=True)
class Look:
    """What a picture really is, whatever its label says."""

    format: str  # as Pillow names it, or "unknown"
    width: int | None = None  # None if what was read of the file doesn't reach it
    height: int | None = None
    mode: str | None = None  # as Pillow names it, such as "RGB" or "CMYK"
    # The kinds of photo information in it (exif, xmp, iptc, icc, comment), and whether it hides more
    # "pictures" or a "video".
    holds: frozenset[str] = frozenset()


_JPEG_SIZES = {*range(0xC0, 0xD0)} - {0xC4, 0xC8, 0xCC}  # the blocks that give its width and height
_JPEG_BLOCKS = [
    (0xE1, b"Exif\x00", "exif"),
    (0xE1, b"http://ns.adobe.com/x", "xmp"),
    (0xE2, b"ICC_PROFILE", "icc"),
    (0xE2, b"MPF\x00", "pictures"),
    (0xED, b"Photoshop 3.0", "iptc"),
    (0xFE, b"", "comment"),
]
_MOTION = re.compile(rb"""(MotionPhoto|MicroVideo)(=["']1["']|>\s*1\s*<)""")  # Google's tags, in XMP
_SAMSUNG_MOTION = b"MotionPhoto_Data"  # after the picture, in older Samsung photos


def look(data: bytes) -> Look:
    """What a picture is, from the whole file or, for a JPEG, only its start."""
    if data.startswith(b"\xff\xd8"):
        return _look_at_jpeg(data)
    try:
        with Image.open(io.BytesIO(data)) as picture:
            info = picture.info
            holds = {kind for kind, key in _INFO_KEYS if info.get(key)}
            if getattr(picture, "n_frames", 1) > 1:
                holds.add("pictures")
            xmp = info.get("xmp")
            if isinstance(xmp, bytes) and _MOTION.search(xmp):
                holds.add("video")
            return Look(picture.format or "unknown", *picture.size, picture.mode, frozenset(holds))
    except Exception:  # damaged files make Pillow raise many kinds, and a record is never worth a failure
        return Look("unknown")


_INFO_KEYS = [("exif", "exif"), ("xmp", "xmp"), ("icc", "icc_profile"), ("comment", "comment")]


def _look_at_jpeg(data: bytes) -> Look:
    width = height = mode = None
    holds = set()
    for marker, segment in segments(data):
        if marker in _JPEG_SIZES and len(segment) >= 6:
            height, width, colors = struct.unpack(">HHB", segment[1:6])
            mode = {1: "L", 3: "RGB", 4: "CMYK"}.get(colors)
        holds |= {kind for m, start, kind in _JPEG_BLOCKS if m == marker and segment.startswith(start)}
        if marker == 0xE1 and _MOTION.search(segment):
            holds.add("video")
    if _SAMSUNG_MOTION in data:
        holds.add("video")
    return Look("JPEG", width, height, mode, frozenset(holds))


_ORIENTATIONS = {
    2: [Image.Transpose.FLIP_LEFT_RIGHT],
    3: [Image.Transpose.ROTATE_180],
    4: [Image.Transpose.FLIP_TOP_BOTTOM],
    5: [Image.Transpose.TRANSPOSE],
    6: [Image.Transpose.ROTATE_270],
    7: [Image.Transpose.TRANSVERSE],
    8: [Image.Transpose.ROTATE_90],
}


def thumbnail(data: bytes, orientation: int | None = None) -> bytes | None:
    """A small JPEG of a picture, the right way up. None if the data isn't a picture Pillow can read.

    `orientation` is for an embedded preview, which doesn't carry its picture's orientation itself.
    """
    try:
        with Image.open(io.BytesIO(data)) as picture:
            picture.seek(0)  # the first frame of an animation
            image = ImageOps.exif_transpose(picture) if orientation is None else picture.copy()
            for step in _ORIENTATIONS.get(orientation or 1, []):
                image = image.transpose(step)
            image.thumbnail((THUMBNAIL_SIDE, THUMBNAIL_SIDE))
            if image.mode != "RGB":
                background = Image.new("RGB", image.size, "white")
                rgba = image.convert("RGBA")
                background.paste(rgba, mask=rgba.getchannel("A"))
                image = background
            out = io.BytesIO()
            image.save(out, "JPEG", quality=THUMBNAIL_QUALITY)
            return out.getvalue()
    except UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError:
        return None


def as_jpeg(data: bytes) -> bytes | None:
    """A whole picture as a JPEG the browser can show, for HEIC and other formats it can't."""
    try:
        with Image.open(io.BytesIO(data)) as picture:
            image = ImageOps.exif_transpose(picture).convert("RGB")
            out = io.BytesIO()
            image.save(out, "JPEG", quality=90)
            return out.getvalue()
    except UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError:
        return None


# Shown as they are. Others are converted to JPEG. SVG isn't shown at all: it can carry scripts.
BROWSER_PICTURES = {"image/jpeg", "image/png", "image/gif", "image/webp", "image/bmp"}


def is_jpeg(content_type: str, name: str) -> bool:
    return content_type == "image/jpeg" or name.lower().endswith((".jpg", ".jpeg"))
