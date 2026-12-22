"""Reading MP4, MOV, M4V and 3GP files, and copying what one says about itself into another.

These files are made of boxes, some with boxes inside: `moov` describes the video, with a `trak` for each
track, and `mdat` holds the pictures and sound. Works on bytes only.
"""

import struct
from collections.abc import Callable, Iterator
from dataclasses import dataclass

# Boxes of information, copied as they are: in the file, in what describes it, and in each track.
INFORMATION = (b"meta", b"udta", b"uuid")
# The others that may stand beside them. One not listed could hold something that would be missed.
_AT_THE_TOP = (b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"pnot", b"PICT", *INFORMATION)
_IN_MOOV = (b"mvhd", b"trak", b"iods", b"free", b"skip", b"clip", b"ctab", *INFORMATION)

# How far into a description of pictures or sound the boxes that say more about it begin.
_IN_PICTURES = 78


class Unreadable(Exception):
    """Damaged, or not a file of this kind."""


class Unknown(Exception):
    """It holds something that couldn't be carried over for certain."""


@dataclass(frozen=True)
class Box:
    kind: bytes
    start: int
    head: int  # bytes before its contents
    size: int  # all of it

    @property
    def inside(self) -> int:
        return self.start + self.head

    @property
    def end(self) -> int:
        return self.start + self.size

    def of(self, data: bytes) -> bytes:
        return data[self.start : self.end]


@dataclass(frozen=True)
class Track:
    kind: str  # "vide", "soun", "meta", "tmcd"...
    codec: str  # as the file names it: "avc1", "hvc1", "mp4a"...
    samples: int  # pictures, for a video
    size: int  # bytes
    seconds: float  # of all its samples, before any trimming
    width: int  # of its pictures as stored, perhaps on their side
    height: int
    channels: int  # of sound
    extras: frozenset[bytes]  # the boxes that say more about its pictures

    @property
    def rate(self) -> float:
        """Bits a second."""
        return self.size * 8 / self.seconds if self.seconds else 0


@dataclass(frozen=True)
class Movie:
    brand: str  # which program or standard it was made for: "qt  ", "isom", "3gp4"...
    seconds: float  # as played
    tracks: list[Track]

    def of(self, kind: str) -> list[Track]:
        return [track for track in self.tracks if track.kind == kind]


def boxes(data: bytes, start: int, end: int) -> Iterator[Box]:
    while start < end:
        if not any(data[start : min(start + 8, end)]):
            start += 4  # zeros at the end, which old programs leave
            continue
        if start + 8 > end:
            raise Unreadable()
        size, kind = struct.unpack_from(">I4s", data, start)
        head = 8
        if size == 1:
            if start + 16 > end:
                raise Unreadable()
            (size,), head = struct.unpack_from(">Q", data, start + 8), 16
        elif size == 0:
            size = end - start
        if size < head or start + size > end:
            raise Unreadable()
        yield Box(kind, start, head, size)
        start += size


def _whole(box: bytes) -> Box:
    """A box on its own."""
    return next(boxes(box, 0, len(box)))


def _box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", len(body) + 8, kind) + body


def _within(data: bytes, box: Box, *path: bytes) -> Box:
    """The first box at this path inside another."""
    for kind in path:
        found = next((b for b in boxes(data, box.inside, box.end) if b.kind == kind), None)
        if found is None:
            raise Unreadable()
        box = found
    return box


def _moov(data: bytes) -> Box:
    found = [b for b in boxes(data, 0, len(data)) if b.kind == b"moov"]
    if len(found) != 1:
        raise Unreadable()
    return found[0]


# Reading


def read(data: bytes) -> Movie:
    try:
        moov = _moov(data)
        ftyp = next((b for b in boxes(data, 0, len(data)) if b.kind == b"ftyp"), None)
        brand = data[ftyp.inside : ftyp.inside + 4].decode("latin-1") if ftyp else "qt  "
        tracks = [_track(data, b) for b in boxes(data, moov.inside, moov.end) if b.kind == b"trak"]
        return Movie(brand, _length(data, _within(data, moov, b"mvhd")), tracks)
    except struct.error, ZeroDivisionError, IndexError, StopIteration:
        raise Unreadable() from None


def _length(data: bytes, header: Box) -> float:
    """In seconds, from `mvhd` or `mdhd`."""
    scale, units = struct.unpack_from(
        *((">IQ", data, header.inside + 20) if data[header.inside] else (">II", data, header.inside + 12))
    )
    return units / scale


def _track(data: bytes, trak: Box) -> Track:
    media = _within(data, trak, b"mdia")
    handler = _within(data, media, b"hdlr")
    kind = data[handler.inside + 8 : handler.inside + 12].decode("latin-1")
    table = _within(data, media, b"minf", b"stbl")
    described = _within(data, table, b"stsd")
    (count,) = struct.unpack_from(">I", data, described.inside + 4)
    codec, width, height, channels, extras = "", 0, 0, 0, frozenset()
    if count:
        entry = next(boxes(data, described.inside + 8, described.end))
        codec = entry.kind.decode("latin-1")
        if kind == "vide":
            if count > 1:
                raise Unknown()  # it changes partway through
            width, height = struct.unpack_from(">HH", data, entry.inside + 24)
            extras = frozenset(b.kind for b in boxes(data, entry.inside + _IN_PICTURES, entry.end))
        elif kind == "soun":
            (channels,) = struct.unpack_from(">H", data, entry.inside + 16)
    times = _within(data, table, b"stts")
    (count,) = struct.unpack_from(">I", data, times.inside + 4)
    numbers = struct.unpack_from(f">{count * 2}I", times.of(data), times.head + 8)
    each = list(zip(numbers[::2], numbers[1::2], strict=True))
    header = _within(data, media, b"mdhd")
    (scale,) = struct.unpack_from(">I", data, header.inside + (20 if data[header.inside] else 12))
    return Track(
        kind,
        codec,
        samples=sum(count for count, _ in each),
        size=_size(_within(data, table, b"stsz").of(data)) if kind in ("vide", "soun") else 0,
        seconds=sum(count * units for count, units in each) / scale,
        width=width,
        height=height,
        channels=channels,
        extras=extras,
    )


def _size(stsz: bytes) -> int:
    each, count = struct.unpack_from(">II", stsz, 12)
    return each * count if each else sum(struct.unpack_from(f">{count}I", stsz, 20))


# Copying the information


def information(data: bytes) -> list[bytes]:
    """What a file says about itself: each box, and when it was made. Raises Unknown if there's more."""
    top, moov = list(boxes(data, 0, len(data))), _moov(data)
    inside = list(boxes(data, moov.inside, moov.end))
    if any(b.kind not in _AT_THE_TOP for b in top) or any(b.kind not in _IN_MOOV for b in inside):
        raise Unknown()
    found = [b for b in [*inside, *top] if b.kind in INFORMATION]
    # One with pictures of its own says where in the file they are, which would be wrong in another.
    if any(b.kind == b"meta" and b"iloc" in b.of(data) for b in found):
        raise Unknown()
    try:
        dates = struct.pack(">QQ", *_dates(_within(data, moov, b"mvhd").of(data)))
    except struct.error, IndexError:
        raise Unreadable() from None
    return [dates, *(b.of(data) for b in found)]


def with_information(new: bytes, original: bytes, sources: list[int]) -> bytes:
    """The new file, saying about itself what the original does: when, where and with what it was made.

    `sources` has the place in the original of the track each new one was made from. The new file's `moov`
    must be its last box, so that nothing it points to moves.
    """
    information(original)
    try:
        moov, old = _moov(new), _moov(original)
        if moov.end != len(new):
            raise Unknown()
        tracks = [b.of(original) for b in boxes(original, old.inside, old.end) if b.kind == b"trak"]
        news = [b.of(new) for b in boxes(new, moov.inside, moov.end) if b.kind == b"trak"]
        header = _dated(_within(new, moov, b"mvhd").of(new), _within(original, old, b"mvhd").of(original))
        body = [header, *(_track_with(n, tracks[s]) for n, s in zip(news, sources, strict=True))]
        body += _information(original, old)
        top = [b.of(original) for b in boxes(original, 0, len(original)) if b.kind in INFORMATION]
        return new[: moov.start] + _box(b"moov", b"".join(body)) + b"".join(top)
    except struct.error, ValueError, IndexError, StopIteration:
        raise Unknown() from None


def _information(data: bytes, box: Box) -> list[bytes]:
    return [b.of(data) for b in boxes(data, box.inside, box.end) if b.kind in INFORMATION]


def _track_with(new: bytes, original: bytes) -> bytes:
    """A new track with the original's dates, information and description of its colors."""
    source = _whole(original)
    for path in ((b"tkhd",), (b"mdia", b"mdhd")):
        new = _changed(
            new, path, lambda box, path=path: _dated(box, _within(original, source, *path).of(original))
        )
    if _within(original, source, b"mdia", b"hdlr").of(original)[16:20] == b"vide":
        path = (b"mdia", b"minf", b"stbl", b"stsd")
        new = _changed(new, path, lambda box: _colored(box, _within(original, source, *path).of(original)))
    kept = [b.of(new) for b in boxes(new, 8, len(new)) if b.kind not in INFORMATION]
    return _box(b"trak", b"".join(kept + _information(original, source)))


def _changed(box: bytes, path: tuple[bytes, ...], change: Callable[[bytes], bytes]) -> bytes:
    """A box, with the one at this path inside it changed."""
    if not path:
        return change(box)
    whole = _whole(box)
    inside = [b.of(box) for b in boxes(box, whole.inside, whole.end)]
    return _box(
        whole.kind, b"".join(_changed(b, path[1:], change) if b[4:8] == path[0] else b for b in inside)
    )


def _colored(new: bytes, original: bytes) -> bytes:
    """A description of pictures, with the original's words about colors.

    The pictures themselves say it too, and ffmpeg keeps that. Some phones say one thing here and another
    there, and players differ in which they believe, so both have to stay as they were.
    """
    entry, old = _whole(new[16:]), _whole(original[16:])
    at = 16 + entry.inside + _IN_PICTURES
    said = [b.of(new) for b in boxes(new, at, 16 + entry.end) if b.kind != b"colr"]
    old_at = 16 + old.inside + _IN_PICTURES
    said += [b.of(original) for b in boxes(original, old_at, 16 + old.end) if b.kind == b"colr"]
    return _box(b"stsd", new[8:16] + _box(entry.kind, new[16 + entry.inside : at] + b"".join(said)))


def _dates(header: bytes) -> tuple[int, int]:
    """When it was made and changed, from `mvhd`, `tkhd` or `mdhd`."""
    return struct.unpack_from(">QQ" if header[8] else ">II", header, 12)


def _dated(new: bytes, original: bytes) -> bytes:
    """A header with the original's dates, and a track's language."""
    kind = new[4:8]
    if kind == b"mdhd":
        new = new[:-4] + original[-4:]
    dates = struct.pack(">QQ", *_dates(original))
    if new[8]:
        return new[:12] + dates + new[28:]
    if not original[8]:
        return new[:12] + original[12:20] + new[20:]
    # Its dates need the long form, as from Google Photos, which counts in thousandths of a second.
    before = 8 if kind == b"tkhd" else 4  # bytes between the dates and the length
    (length,) = struct.unpack_from(">I", new, 20 + before)
    rest = new[20 : 20 + before] + struct.pack(">Q", length) + new[24 + before :]
    return _box(kind, b"\x01" + new[9:12] + dates + rest)
