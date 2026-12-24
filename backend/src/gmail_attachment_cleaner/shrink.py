"""Making a photo smaller, with everything it says about itself.

A picture goes in, and a JPEG or a reason to leave it alone comes out. Only what can be shrunk simply and
reliably is touched. The photo information is copied as it is, not read and written again, which loses what a
library doesn't understand. The picture libraries fill in what is missing from a damaged photo without saying
so, which is why ffmpeg reads the original too.
"""

import io
import logging
import math
import re
import struct
import tempfile
import warnings
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree

import pillow_heif
from PIL import Image, UnidentifiedImageError

from . import ffmpeg
from .content import PICTURE_DATA, segments
from .options import SMALLER_BY

pillow_heif.register_heif_opener()

log = logging.getLogger(__name__)

type Why = Literal[
    "small",  # it wouldn't come out enough smaller to be worth it
    "format",  # not a JPEG or HEIC, or not a video that video.py takes
    "damaged",
    "colors",  # stored in a way the new file can't hold, or that would change how it looks
    "large",  # more pixels than a camera makes, which would take too much memory
    "several",  # separate pictures in one file, or tracks of a video
    "information",  # something it says about itself couldn't be carried over
    "slow",  # it would take too long
    "unchecked",  # ffmpeg couldn't be run, to see whether a photo is damaged or to make a video smaller
]


class LeftAlone(Exception):
    def __init__(self, why: Why):
        super().__init__(why)
        self.why: Why = why


@dataclass(frozen=True)
class Block:
    """A block of a JPEG before the picture data."""

    marker: int
    data: bytes

    def __post_init__(self):
        if len(self.data) > MOST_IN_A_BLOCK:
            raise LeftAlone("information")

    def __bytes__(self) -> bytes:
        return b"\xff" + bytes([self.marker]) + struct.pack(">H", len(self.data) + 2) + self.data


MOST_IN_A_BLOCK = 65_533
MOST_PIXELS = 150_000_000  # under twice Pillow's own limit, where it refuses to open a picture
MOST_SECONDS = 60  # on reading one photo, which takes well under one second
EXIF, XMP, ICC = b"Exif\x00\x00", b"http://ns.adobe.com/xap/1.0/\x00", b"ICC_PROFILE\x00"
# Every block a camera or program adds (0xE0 to 0xEF) and every comment (0xFE) is copied, because cameras have
# put their date and settings in many places. Except those about the old file or a picture hidden in it:
LEFT_OUT = [
    (0xE2, b"MPF\x00"),  # where the hidden pictures are
    (0xE2, b"urn:iso:std:iso:ts:21496"),  # how a hidden picture makes this one HDR
    (0xEA, b"AROT"),  # the same, from Apple
    (0xEB, b""),  # HDR data, and signatures that hold only for the old file
    (0xEC, b"Ducky"),  # how strongly the old file was compressed
    (0xEE, b"Adobe"),  # how the old file stored its colors, which would make them wrong in the new one
]


def shrink(
    data: bytes, megapixels: int, quality: int, folder: Path, check: Callable[[], None] = lambda: None
) -> bytes:
    """The picture as a smaller JPEG. Raises LeftAlone if it should stay as it is.

    `folder` is where the file that ffmpeg reads goes meanwhile. `check` is called often while it does, and
    what it raises ends the work.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)  # MOST_PIXELS decides
            with Image.open(io.BytesIO(data)) as picture:
                if picture.width * picture.height > MOST_PIXELS:
                    raise LeftAlone("large")
                match picture.format:
                    case "JPEG" | "MPO":
                        kind = "JPEG"
                        image, blocks = _from_jpeg(picture, data, megapixels)
                    case "HEIF":
                        kind = "HEIC"
                        if _says_it_moves(data):
                            raise LeftAlone("several")
                        image, blocks = _from_heic(picture, megapixels)
                    case _:
                        raise LeftAlone("format")
    except UnidentifiedImageError:
        raise LeftAlone("damaged" if data.startswith(b"\xff\xd8") else "format") from None
    except LeftAlone:
        raise
    except Image.DecompressionBombError:
        raise LeftAlone("large") from None
    except Exception:  # damaged files make the libraries raise many kinds
        raise LeftAlone("damaged") from None
    made = _joined(image, [_sized(block, *image.size) for block in blocks], quality)
    if len(made) > len(data) * (1 - SMALLER_BY):
        raise LeftAlone("small")
    _read_strictly(data, kind, folder, check)  # last, so that only a photo that would be replaced is read
    return made


# How ffmpeg is told to read each kind of photo, and what of it to decode. The format is the one the app
# expects, never what the file looks like: some formats make ffmpeg open other files. A JPEG is read as one
# picture, so that what a phone adds after it doesn't count. An iPhone's HEIC is many tiles, each decoded.
_READ = {
    "JPEG": (["-f", "image2", "-pattern_type", "none", "-c:v", "mjpeg"], []),
    "HEIC": (["-f", "mov"], ["-map", "0:v"]),
}


def _read_strictly(data: bytes, kind: str, folder: Path, check: Callable[[], None]) -> None:
    """Raise LeftAlone unless ffmpeg reads the whole photo without a complaint."""
    reading, taking = _READ[kind]
    try:
        with tempfile.TemporaryDirectory(dir=folder) as read_in:
            photo = Path(read_in, "photo")
            photo.write_bytes(data)
            reading = ["-err_detect", "explode", *reading]
            taking = [*taking, "-f", "null", "-"]
            said = ffmpeg.run(photo, reading, taking, seconds=MOST_SECONDS, check=check)
    except ffmpeg.Failed:
        raise LeftAlone("damaged") from None
    except ffmpeg.TooSlow:
        raise LeftAlone("slow") from None
    except (OSError, RuntimeError) as error:  # ffmpeg is missing or blocked, or the file couldn't be written
        log.warning("Couldn't check a photo, so it stays as it is: %r", error)
        raise LeftAlone("unchecked") from None
    if said.strip():
        raise LeftAlone("damaged")


def _from_jpeg(picture, data: bytes, megapixels: int) -> tuple[Image.Image, list[Block]]:
    if picture.mode not in ("RGB", "L"):
        raise LeftAlone("colors")
    # An iPhone's photo hides a second picture, which only says how bright its parts are. A panorama, a 3D
    # picture and the like hold pictures that belong together.
    for entry in (getattr(picture, "mpinfo", None) or {}).get(0xB002, []):
        if str(entry["Attribute"].get("MPType", "")).startswith("Multi-Frame"):
            raise LeftAlone("several")
    size = _target(picture.size, megapixels)
    # Lets the decoder skip detail that shrinking would throw away, leaving twice what is needed.
    picture.draft(None, (size[0] * 2, size[1] * 2))
    picture.load()
    found = list(segments(data))
    if not found or found[-1][0] != PICTURE_DATA:  # not all of them could be read
        raise LeftAlone("information")
    blocks = [
        Block(marker, contents)
        for marker, contents in found
        if (0xE0 <= marker <= 0xEF or marker == 0xFE)
        and not any(marker == out and contents.startswith(start) for out, start in LEFT_OUT)
    ]
    return _resized(picture, size), blocks


def _says_it_moves(heic: bytes) -> bool:
    """Whether the names of its kinds, at the start, include one of a sequence. The library reads only the
    first picture of one. A sequence usually has the names of a still too."""
    end = min(int.from_bytes(heic[:4]), len(heic))
    kinds = {heic[at : at + 4] for at in (8, *range(16, end, 4))}
    return not kinds.isdisjoint((b"msf1", b"hevc", b"hevx"))


def _from_heic(picture, megapixels: int) -> tuple[Image.Image, list[Block]]:
    if getattr(picture, "n_frames", 1) > 1:
        raise LeftAlone("several")
    info = dict(picture.info)
    # The numbers are from the H.273 standard. HDR needs more than the 8 bits a JPEG has, and without a color
    # profile, the picture may only use the colors a JPEG is taken to have.
    colors = info.get("nclx_profile") or {}
    primaries, curve = colors.get("color_primaries", 1), colors.get("transfer_characteristics", 13)
    hdr = curve in (16, 18)
    plain = primaries in (1, 2) and curve in (1, 2, 6, 13)
    if picture.mode not in ("RGB", "L") or hdr or not (info.get("icc_profile") or plain):
        raise LeftAlone("colors")
    if info.get("metadata"):  # information that isn't EXIF or XMP, so where it goes in a JPEG isn't known
        raise LeftAlone("information")
    size = _target(picture.size, megapixels)
    picture.load()  # upright, with the orientation tag set to match
    blocks = []
    if exif := info.get("exif"):
        blocks.append(Block(0xE1, exif if exif.startswith(EXIF) else EXIF + exif))
    if xmp := info.get("xmp"):
        blocks.append(Block(0xE1, XMP + xmp))
    if icc := info.get("icc_profile"):
        most = MOST_IN_A_BLOCK - len(ICC) - 2
        pieces = [icc[at : at + most] for at in range(0, len(icc), most)]
        blocks += [
            Block(0xE2, ICC + bytes([n, len(pieces)]) + piece) for n, piece in enumerate(pieces, start=1)
        ]
    return _resized(picture, size), blocks


def _target(size: tuple[int, int], megapixels: int) -> tuple[int, int]:
    """The same shape at this many megapixels, or as it is if it's smaller already."""
    width, height = size
    scale = min(1.0, math.sqrt(megapixels * 1_000_000 / (width * height)))
    return max(1, round(width * scale)), max(1, round(height * scale))


def _resized(picture: Image.Image, size: tuple[int, int]) -> Image.Image:
    return picture.copy() if picture.size == size else picture.resize(size, Image.Resampling.LANCZOS)


def _joined(image: Image.Image, blocks: list[Block], quality: int) -> bytes:
    """The picture as a JPEG with these blocks, and none that the encoder adds."""
    image.info.clear()  # or the encoder writes the comment too
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality, optimize=True)
    plain = out.getvalue()
    start = 2
    for marker, contents in segments(plain):
        if marker != 0xE0:
            break
        start += 4 + len(contents)
    return plain[:2] + b"".join(map(bytes, blocks)) + plain[start:]


# What the information says about the picture's size and what it hides


def _sized(block: Block, width: int, height: int) -> Block:
    if block.marker != 0xE1:
        return block
    if block.data.startswith(EXIF):
        return Block(block.marker, EXIF + _sized_exif(block.data[len(EXIF) :], width, height))
    if block.data.startswith(XMP):
        return Block(block.marker, XMP + _changed_xmp(block.data[len(XMP) :], width, height))
    return block


SHORT, LONG = 3, 4
_SIZES = {0x0100: 0, 0x0101: 1, 0xA002: 0, 0xA003: 1}  # tags for the width (0) and height (1) in pixels


def _sized_exif(tiff: bytes, width: int, height: int) -> bytes:
    """The same EXIF, with only the picture's width and height changed, where they stand."""
    changed = bytearray(tiff)
    try:
        order = {b"II": "<", b"MM": ">"}[tiff[:2]]
        for at, tag, kind in _entries(tiff, order):
            if tag in _SIZES:
                value = (width, height)[_SIZES[tag]]
                if kind not in (SHORT, LONG):
                    raise LeftAlone("information")
                struct.pack_into(order + ("H" if kind == SHORT else "I"), changed, at + 8, value)
    except KeyError, struct.error:
        raise LeftAlone("information") from None
    return bytes(changed)


def _entries(tiff: bytes, order: str) -> Iterator[tuple[int, int, int]]:
    """Where each entry about the picture itself stands, its tag and its type. Not its small preview's."""
    (first,) = struct.unpack_from(order + "I", tiff, 4)
    settings = None
    for at, tag, kind in _directory(tiff, order, first):
        yield at, tag, kind
        if tag == 0x8769:  # where the camera's settings are
            (settings,) = struct.unpack_from(order + "I", tiff, at + 8)
    if settings is not None:
        yield from _directory(tiff, order, settings)


def _directory(tiff: bytes, order: str, start: int) -> Iterator[tuple[int, int, int]]:
    (count,) = struct.unpack_from(order + "H", tiff, start)
    for at in range(start + 2, start + 2 + count * 12, 12):
        yield at, *struct.unpack_from(order + "HH", tiff, at)


_XMP_SIZES = [
    (rb"(?:exif:PixelXDimension|tiff:ImageWidth)", 0),
    (rb"(?:exif:PixelYDimension|tiff:ImageLength)", 1),
]
# What points to a video or a second picture hidden in the file, both left out of the new one. They start with
# one space, not `\s+`, which would take minutes on a long run of spaces.
_HIDDEN = [
    re.compile(rb"""\s[\w-]+:(?:MotionPhoto\w*|MicroVideo\w*)\s*=\s*(?:"[^"]*"|'[^']*')"""),
    re.compile(rb"""\shdrgm:Version\s*=\s*(?:"[^"]*"|'[^']*')"""),
    re.compile(rb"<([\w-]+:(?:MotionPhoto\w*|MicroVideo\w*))>[^<]*</\1>"),
    re.compile(rb"<(hdrgm:Version)>[^<]*</\1>"),
]
_DIRECTORY = re.compile(rb"<([\w-]+:Directory)\b[^>]*>.*?</\1>", re.DOTALL)
_CONTAINER = b"http://ns.google.com/photos/1.0/container/"


def _changed_xmp(xmp: bytes, width: int, height: int) -> bytes:
    changed = xmp
    for name, which in _XMP_SIZES:
        value = str((width, height)[which]).encode()
        changed = re.sub(rb"(" + name + rb"""\s*=\s*["'])\d+""", rb"\g<1>" + value, changed)
        changed = re.sub(rb"(<" + name + rb">\s*)\d+", rb"\g<1>" + value, changed)
    for hidden in _HIDDEN:
        changed = hidden.sub(b"", changed)
    if _CONTAINER in changed:
        changed = _DIRECTORY.sub(b"", changed)
    if changed != xmp and _reads(xmp) and not _reads(changed):
        raise LeftAlone("information")
    return changed


def _reads(xmp: bytes) -> bool:
    try:
        ElementTree.fromstring(xmp.strip(b"\x00 \r\n\t"))
    except ElementTree.ParseError, ValueError:
        return False
    return True
