"""Reading MP4, MOV, M4V and 3GP files, and carrying what one holds over into another.

These files are made of boxes, some with boxes inside: `moov` describes the video, with a `trak` for each
track, and `mdat` holds the pictures, the sound and the data of any other track. Works on bytes only.
"""

import struct
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from fractions import Fraction
from itertools import pairwise

# Boxes of information, copied as they are: in the file, in what describes it, and in each track. The last
# three are an old video's preview picture and colors.
INFORMATION = (b"meta", b"udta", b"uuid", b"pnot", b"PICT", b"ctab")
# Room to spare, usually all zeros. Some programs write their name in it, and then it's copied too.
_SPARE = (b"free", b"skip", b"wide")
# What else may stand beside them: what is carried over in another way, and what only says how the old file
# was made. With any other box, the video is left alone, because something would be missed.
_AT_THE_TOP = (b"ftyp", b"moov", b"mdat", *_SPARE, *INFORMATION)
_IN_MOOV = (b"mvhd", b"trak", b"iods", *_SPARE, *INFORMATION)
# The same inside a track that is converted.
_IN_CONVERTED: dict[tuple[bytes, ...], tuple[bytes, ...]] = {
    (): (b"tkhd", b"tapt", b"edts", b"tref", b"mdia", *_SPARE, *INFORMATION),
    (b"mdia",): (b"mdhd", b"elng", b"hdlr", b"minf"),
    (b"mdia", b"minf"): (b"vmhd", b"smhd", b"hdlr", b"dinf", b"stbl"),
    (b"mdia", b"minf", b"stbl"): (
        *(b"stsd", b"stts", b"ctts", b"cslg", b"stsc", b"stsz", b"stco", b"co64"),
        # Which samples can be started from, and how each depends on others.
        *(b"stss", b"stps", b"stsh", b"sdtp", b"sgpd", b"sbgp"),
    ),
}
# The same in its description of the pictures or the sound.
_OF_PICTURES = (
    # What the decoder needs, for each codec, and the bitrate.
    *(b"avcC", b"hvcC", b"av1C", b"vpcC", b"esds", b"d263", b"btrt"),
    # Colors, the shape of a pixel, the part to show, and whether it's made of half pictures. ffmpeg goes by
    # these, or video.py leaves the video alone.
    *(b"colr", b"pasp", b"clap", b"fiel", b"chrm"),
    # HDR: how bright the screen and the room were. Dolby Vision's three aren't kept, and the video stays HDR.
    *(b"mdcv", b"clli", b"amve", b"dvcC", b"dvvC", b"dvwC"),
)
_OF_SOUND = (
    # What the decoder needs, for each codec, and the bitrate.
    *(b"esds", b"wave", b"alac", b"damr", b"dac3", b"pcmC", b"btrt"),
    *(b"chan", b"chnl", b"srat"),  # which channel is which, and samples a second
)
# Some dashboard cameras write where they went between the pictures, and no track says so.
_HIDDEN_PLACES = b"freeGPS "

# How far into a description of pictures the boxes that say more about them begin.
_IN_PICTURES = 78

_TABLE = (b"mdia", b"minf", b"stbl")  # where a track says what its samples are, how long, and where
# Boxes in that table with more places in the file, which would be wrong in another.
_MORE_PLACES = {b"saio", b"saiz", b"senc"}


class Unreadable(Exception):
    """Damaged, or not a file of this kind."""


class Unknown(Exception):
    """It holds something that couldn't be carried over for certain."""


# What reading a damaged file, or one made to do harm, can raise.
_BROKEN = (struct.error, ValueError, IndexError, StopIteration, Unreadable)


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
    number: int  # its own in the file, by which other tracks name it
    kind: str  # "vide", "soun", "meta", "tmcd"...
    codec: str  # as the file names it: "avc1", "hvc1", "mp4a"...
    changes: bool  # to another codec, or another form of it, partway
    samples: int  # pictures, for a video
    size: int  # bytes
    seconds: float  # of all its samples, before any trimming
    plays: float  # seconds, after it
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
    scale: int  # units a second, in which it says how long its tracks play and when they start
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


def _put(data: bytes, at: int, form: str, *values: int) -> bytes:
    """The same bytes, with these numbers at this place."""
    changed = bytearray(data)
    struct.pack_into(form, changed, at, *values)
    return bytes(changed)


def _within(data: bytes, box: Box, *path: bytes) -> Box:
    """The first box at this path inside another."""
    for kind in path:
        found = next((b for b in boxes(data, box.inside, box.end) if b.kind == kind), None)
        if found is None:
            raise Unreadable()
        box = found
    return box


def _at(box: bytes, *path: bytes) -> bytes:
    """The first box at this path inside a box on its own."""
    return _within(box, _whole(box), *path).of(box)


def _moov(data: bytes) -> Box:
    found = [b for b in boxes(data, 0, len(data)) if b.kind == b"moov"]
    if len(found) != 1:
        raise Unreadable()
    return found[0]


def _traks(data: bytes) -> list[bytes]:
    moov = _moov(data)
    return [b.of(data) for b in boxes(data, moov.inside, moov.end) if b.kind == b"trak"]


# The headers of the movie (`mvhd`), a track (`tkhd`) and its data (`mdhd`) each have a short and a long form.


def _dates(header: bytes) -> tuple[int, int]:
    """When it was made and changed."""
    return struct.unpack_from(">QQ" if header[8] else ">II", header, 12)


def _after_dates(header: bytes) -> int:
    return 28 if header[8] else 20


def _first(header: bytes) -> int:
    """What comes after the dates: a track's number, or in the others, how many units make a second."""
    return struct.unpack_from(">I", header, _after_dates(header))[0]


def _length_in(header: bytes) -> tuple[int, str]:
    """Where its length is, and in what form."""
    return _after_dates(header) + (8 if header[4:8] == b"tkhd" else 4), ">Q" if header[8] else ">I"


def _length(header: bytes) -> int:
    at, form = _length_in(header)
    return struct.unpack_from(form, header, at)[0]


def _lasting(header: bytes, length: int) -> bytes:
    return _put(header, *_length_in(header), length)


# Reading


def read(data: bytes) -> Movie:
    try:
        moov = _moov(data)
        ftyp = next((b for b in boxes(data, 0, len(data)) if b.kind == b"ftyp"), None)
        brand = data[ftyp.inside : ftyp.inside + 4].decode("latin-1") if ftyp else "qt  "
        header = _within(data, moov, b"mvhd").of(data)
        scale = _first(header)
        tracks = [_track(data, b, scale) for b in boxes(data, moov.inside, moov.end) if b.kind == b"trak"]
        return Movie(brand, scale, _length(header) / scale, tracks)
    except struct.error, ZeroDivisionError, IndexError, StopIteration:
        raise Unreadable() from None


def _track(data: bytes, trak: Box, movie_scale: int) -> Track:
    media = _within(data, trak, b"mdia")
    handler = _within(data, media, b"hdlr")
    kind = data[handler.inside + 8 : handler.inside + 12].decode("latin-1")
    table = _within(data, media, b"minf", b"stbl")
    described = _within(data, table, b"stsd")
    (descriptions,) = struct.unpack_from(">I", data, described.inside + 4)
    codec, width, height, channels, extras = "", 0, 0, 0, frozenset()
    if descriptions:
        entry = next(boxes(data, described.inside + 8, described.end))
        codec = entry.kind.decode("latin-1")
        if kind == "vide":
            if descriptions > 1:
                raise Unknown()
            width, height = struct.unpack_from(">HH", data, entry.inside + 24)
            extras = frozenset(b.kind for b in boxes(data, entry.inside + _IN_PICTURES, entry.end))
        elif kind == "soun":
            version, channels = struct.unpack_from(">H6xH", data, entry.inside + 8)
            if version == 2:  # Apple's longest form, which always has a 3 there
                (channels,) = struct.unpack_from(">I", data, entry.inside + 40)
    times = _within(data, table, b"stts")
    (count,) = struct.unpack_from(">I", data, times.inside + 4)
    numbers = struct.unpack_from(f">{count * 2}I", times.of(data), times.head + 8)
    each = list(zip(numbers[::2], numbers[1::2], strict=True))
    seconds = sum(count * units for count, units in each) / _first(_within(data, media, b"mdhd").of(data))
    return Track(
        _first(_within(data, trak, b"tkhd").of(data)),
        kind,
        codec,
        changes=descriptions > 1,
        samples=sum(count for count, _ in each),
        size=_size(_within(data, table, b"stsz").of(data)) if kind in ("vide", "soun") else 0,
        seconds=seconds,
        plays=sum(length for length, _ in _edits(data, trak)) / movie_scale or seconds,
        width=width,
        height=height,
        channels=channels,
        extras=extras,
    )


def _edits(data: bytes, trak: Box) -> Iterator[tuple[int, float]]:
    """The parts of a track that are played: how long each lasts in the movie's units, and how fast it goes.

    There are none if the track doesn't say, and then all of it is played.
    """
    if not any(b.kind == b"edts" for b in boxes(data, trak.inside, trak.end)):
        return
    edits = _within(data, trak, b"edts", b"elst").of(data)
    form = struct.Struct(">QqI" if edits[8] else ">IiI")
    (count,) = struct.unpack_from(">I", edits, 12)
    for n in range(count):
        length, start, speed = form.unpack_from(edits, 16 + n * form.size)
        if start != -1:  # which is a pause, before the track begins or between two parts
            yield length, speed / 65536


def _size(stsz: bytes) -> int:
    each, count = struct.unpack_from(">II", stsz, 12)
    return each * count if each else sum(struct.unpack_from(f">{count}I", stsz, 20))


# Carrying everything over


def information(data: bytes) -> list[bytes]:
    """What a file says about itself and its tracks: each box, and when it was made. Raises Unknown if
    there's more."""
    top, moov = list(boxes(data, 0, len(data))), _moov(data)
    inside = list(boxes(data, moov.inside, moov.end))
    if any(b.kind not in _AT_THE_TOP for b in top) or any(b.kind not in _IN_MOOV for b in inside):
        raise Unknown()
    if any(data.find(_HIDDEN_PLACES, b.inside, b.end) >= 0 for b in top if b.kind == b"mdat"):
        raise Unknown()
    of_tracks = [b for trak in inside if trak.kind == b"trak" for b in boxes(data, trak.inside, trak.end)]
    found = _told(data, [*inside, *of_tracks, *top])
    # One with pictures of its own says where in the file they are, which would be wrong in another.
    if any(box[4:8] in (b"meta", b"udta") and b"iloc" in box for box in found):
        raise Unknown()
    try:
        dates = struct.pack(">QQ", *_dates(_within(data, moov, b"mvhd").of(data)))
    except struct.error, IndexError:
        raise Unreadable() from None
    return [dates, *found]


def _told(data: bytes, among: Iterable[Box]) -> list[bytes]:
    """The boxes that say something about the video, its tracks or the program that made it."""
    return [b.of(data) for b in among if b.kind in INFORMATION or (b.kind in _SPARE and not _blank(data, b))]


def _blank(data: bytes, box: Box) -> bool:
    return data.count(0, box.inside, box.end) == box.end - box.inside


def check_tracks(data: bytes, converted: list[int]) -> None:
    """Raises Unknown unless it's certain that nothing will be missed: of the tracks whose number is in
    `converted`, that all they hold is known, and of the others, that they can be copied whole."""
    try:
        traks, total = _traks(data), 0
        if len({_number(trak) for trak in traks}) != len(traks):
            raise Unknown()  # which of the two do the others mean?
        for trak in traks:
            if _number(trak) in converted:
                _check_converted(trak)
            else:
                total += sum(length for _, length in _chunks(trak, len(data)))
        if total > len(data):
            raise Unknown()  # tracks that share their data, which could fill the memory with copies of it
    except _BROKEN:
        raise Unknown() from None


def _check_converted(trak: bytes) -> None:
    whole = _whole(trak)
    for path, known in _IN_CONVERTED.items():
        box = _within(trak, whole, *path)
        for b in boxes(trak, box.inside, box.end):
            if b.kind not in known and not (b.kind in _SPARE and _blank(trak, b)):
                raise Unknown()
    described = _at(trak, *_TABLE, b"stsd")
    entry = next(boxes(described, 16, len(described)))
    if _at(trak, b"mdia", b"hdlr")[16:20] == b"vide":
        known, start = _OF_PICTURES, _IN_PICTURES
    else:
        known, start = _OF_SOUND, _in_sound(described, entry)
    if any(b.kind not in known for b in boxes(described, entry.inside + start, entry.end)):
        raise Unknown()
    # ffmpeg plays everything at its own speed, so only the start of what is sped up would be left.
    if any(length and speed != 1 for length, speed in _edits(trak, whole)):
        raise Unknown()


def _in_sound(described: bytes, entry: Box) -> int:
    """How far into a description of sound the boxes that say more about it begin."""
    (version,) = struct.unpack_from(">H", described, entry.inside + 8)
    if version == 0 or (version == 1 and described[8] == 1):  # the standard's own version 1 is no longer
        return 28
    if version == 1:  # Apple's, with four more numbers
        return 44
    if version == 2 and struct.unpack_from(">I", described, entry.inside + 28)[0] == 72:  # Apple's longest
        return 64
    raise Unknown()


def with_everything(new: bytes, original: bytes, converted: list[int]) -> bytes:
    """The new file, with every other track of the original, and saying about itself what the original does.

    `converted` has the number in the original of the track each new one was made from, the pictures' first.
    The new file's `moov` must be its last box, and `mdat` the one before, so that nothing it points to moves.
    """
    try:
        moov, source = _moov(new), _moov(original)
        media = list(boxes(new, 0, moov.start))[-1]
        if moov.end != len(new) or media.kind != b"mdat" or media.head != 8:
            raise Unknown()
        header = _within(original, source, b"mvhd").of(original)
        if _first(_within(new, moov, b"mvhd").of(new)) != _first(header):
            raise Unknown()  # when the other tracks start is said in these units
        made = dict(zip(converted, _traks(new), strict=True))
        # The other tracks' data goes after ffmpeg's in the same `mdat`: GoPro's reader expects only one.
        from_new, from_old = memoryview(new), memoryview(original)  # so that a piece isn't a copy
        data, end, traks = [from_new[media.inside : media.end]], media.end, []
        for trak in _traks(original):
            if _number(trak) in made:
                traks.append(_converted(made[_number(trak)], trak))
                if _number(trak) == converted[0]:
                    header = _turned(header, _size_in(trak), _size_in(traks[-1]))
                continue
            starts = []
            for start, length in _chunks(trak, len(original)):
                starts.append(end)
                data.append(from_old[start : start + length])
                end += length
            traks.append(_placed(trak, starts))
        body = b"".join([header, *traks, *_told(original, boxes(original, source.inside, source.end))])
        top = _told(original, boxes(original, 0, len(original)))
        start = struct.pack(">I4s", end - media.start, b"mdat")
        return b"".join([from_new[: media.start], start, *data, _box(b"moov", body), *top])
    except _BROKEN:
        raise Unknown() from None


def same_tracks(made: bytes, original: bytes, converted: list[int]) -> bool:
    """Whether every track is there, in the same order, and those not converted are the same byte for byte."""
    try:
        was, now = _traks(original), _traks(made)
        if [_number(trak) for trak in was] != [_number(trak) for trak in now]:
            return False
        for old, new in zip(was, now, strict=True):
            if _number(old) in converted:
                continue
            at, form = _positions(old)
            if _placed(new, struct.unpack_from(form, old, at)) != old:
                return False
            for (start, length), (place, _) in zip(_samples(old), _samples(new), strict=True):
                if original[start : start + length] != made[place : place + length]:
                    return False
        return True
    except _BROKEN:
        raise Unknown() from None


def _samples(trak: bytes) -> Iterator[tuple[int, int]]:
    """Where each sample of a track is, and its length. Only for the comparison above.

    It doesn't share the work of `_chunks`, which decides what is copied, or a mistake there would be made
    again here and not be noticed.
    """
    table = _at(trak, *_TABLE)
    lengths, runs = _at(table, b"stsz"), _at(table, b"stsc")
    places = next(b.of(table) for b in boxes(table, 8, len(table)) if b.kind in (b"stco", b"co64"))
    form = struct.Struct(">I" if places[4:8] == b"stco" else ">Q")
    # Each says how much it holds. There may be room to spare after that.
    pieces, changes = (struct.unpack_from(">I", box, 12)[0] for box in (places, runs))
    held_from = dict(struct.unpack_from(">II", runs, 16 + n * 12) for n in range(changes))
    each = struct.unpack_from(">I", lengths, 12)[0]
    held, following = 0, 20
    for n in range(pieces):
        (place,) = form.unpack_from(places, 16 + n * form.size)
        held = held_from.get(n + 1, held)
        for _ in range(held):
            length = each or struct.unpack_from(">I", lengths, following)[0]
            yield place, length
            place, following = place + length, following + 4


def _number(trak: bytes) -> int:
    return _first(_at(trak, b"tkhd"))


def _positions(trak: bytes) -> tuple[int, str]:
    """Where in a track the positions of its data in the file begin, and in what form they are."""
    table = _within(trak, _whole(trak), *_TABLE)
    found = [b for b in boxes(trak, table.inside, table.end) if b.kind in (b"stco", b"co64")]
    if len(found) != 1:
        raise Unknown()
    (count,) = struct.unpack_from(">I", trak, found[0].inside + 4)
    return found[0].inside + 8, f">{count}{'I' if found[0].kind == b'stco' else 'Q'}"


def _placed(trak: bytes, starts: Iterable[int]) -> bytes:
    """The same track, for a file where its data is at these places."""
    return _put(trak, *_positions(trak), *starts)


def _chunks(trak: bytes, most: int) -> list[tuple[int, int]]:
    """Where a track's data is in a file of `most` bytes: the start and length of each piece.

    Raises Unknown unless that is certain to be all of it.
    """
    references = _within(trak, _whole(trak), b"mdia", b"minf", b"dinf", b"dref")
    if not all(trak[b.inside + 3] & 1 for b in boxes(trak, references.inside + 8, references.end)):
        raise Unknown()  # it's in another file
    table = _within(trak, _whole(trak), *_TABLE)
    if any(b.kind in _MORE_PLACES for b in boxes(trak, table.inside, table.end)):
        raise Unknown()
    at, form = _positions(trak)
    starts = struct.unpack_from(form, trak, at)
    # How long each sample is. If they're all the same, there's only a count, which can't be trusted.
    lengths = _within(trak, table, b"stsz").of(trak)
    each, count = struct.unpack_from(">II", lengths, 12)
    sizes = () if each else struct.unpack_from(f">{count}I", lengths, 20)
    # How many samples are in each piece, said only where that changes: from which piece, counted from 1.
    runs = _within(trak, table, b"stsc").of(trak)
    (changes,) = struct.unpack_from(">I", runs, 12)
    numbers = struct.unpack_from(f">{changes * 3}I", runs, 16)
    firsts = [*numbers[::3], len(starts) + 1]
    if (starts and firsts[0] != 1) or any(a >= b for a, b in pairwise(firsts)):
        raise Unknown()
    found, sample = [], 0
    for (first, following), held in zip(pairwise(firsts), numbers[1::3], strict=True):
        for start in starts[first - 1 : following - 1]:
            length = each * held if each else sum(sizes[sample : sample + held])
            sample += held
            if start + length > most:
                raise Unknown()
            found.append((start, length))
    if sample != count:
        raise Unknown()
    return found


def _converted(new: bytes, old: bytes) -> bytes:
    """A track that ffmpeg made, saying about itself and its links to others what the original does."""
    size = _size_in(new)
    header = _lasting(_at(old, b"tkhd"), _length(_at(new, b"tkhd")))
    header = _put(_turned(header, _size_in(old), size), _matrix_in(header) + 36, ">II", *size)
    new = _changed(new, (b"tkhd",), lambda _: header)
    # Its clock and length are the new one's, and its dates, language and name the original's.
    said = _at(old, b"mdia", b"mdhd")
    longer = b"".join(_of(old, _within(old, _whole(old), b"mdia"), b"elng"))
    new = _changed(
        new,
        (b"mdia", b"mdhd"),
        lambda box: _put(_lasting(said, _length(box)), _after_dates(said), ">I", _first(box)) + longer,
    )
    name = _at(old, b"mdia", b"hdlr")
    new = _changed(new, (b"mdia", b"hdlr"), lambda _: name)
    if name[16:20] == b"vide":
        path = (*_TABLE, b"stsd")
        new = _changed(new, path, lambda box: _colored(box, _at(old, *path)))
    made, whole = _of(new, _whole(new), b"tkhd", b"tapt", b"edts", b"mdia"), _whole(old)
    told = _told(old, boxes(old, whole.inside, whole.end))
    return _box(b"trak", b"".join([*made, *_of(old, whole, b"tref"), *told]))


def _of(data: bytes, box: Box, *kinds: bytes) -> list[bytes]:
    return [b.of(data) for b in boxes(data, box.inside, box.end) if b.kind in kinds]


def _matrix_in(header: bytes) -> int:
    """Where `mvhd` or `tkhd` says how the pictures are turned. In `tkhd`, their size follows."""
    at, form = _length_in(header)
    return at + struct.calcsize(form) + 16


def _size_in(trak: bytes) -> tuple[int, int]:
    header = _at(trak, b"tkhd")
    return struct.unpack_from(">II", header, _matrix_in(header) + 36)


def _turned(header: bytes, was: tuple[int, int], now: tuple[int, int]) -> bytes:
    """A header that turns pictures of one size, for pictures of another.

    Turning or flipping a picture moves it out of view, so it's then moved back by its width or height.
    """
    if not all(was):
        return header
    at = _matrix_in(header)
    a, b, _, c, d, _, x, y = struct.unpack_from(">8i", header, at)
    across, down = (Fraction(n, w) for n, w in zip(now, was, strict=True))
    x = round(x * (across if abs(a) > abs(c) else down))
    y = round(y * (down if abs(d) > abs(b) else across))
    return _put(header, at + 24, ">ii", x, y)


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
