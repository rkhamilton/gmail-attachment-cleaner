"""Small videos made with ffmpeg, like those that phones and cameras make."""

import random
import re
import struct
import subprocess
import tempfile
from functools import cache
from pathlib import Path

import imageio_ffmpeg

H264 = ("-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p")
HLG = (
    *("-c:v", "libx265", "-preset", "ultrafast", "-tag:v", "hvc1", "-pix_fmt", "yuv420p10le"),
    *("-vf", "setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc:range=tv"),
    *("-x265-params", "log-level=error"),
)


def ffmpeg(*arguments: str) -> bytes:
    command = [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", *arguments]
    done = subprocess.run(command, capture_output=True, timeout=20)
    assert done.returncode == 0, done.stderr.decode()[-1000:]
    return done.stdout + done.stderr


@cache
def video(
    size: str = "320x240",
    *,
    seconds: float = 0.4,
    encoder: tuple[str, ...] = H264,
    crf: int = 4,  # far better than it needs to be, so that it can be made smaller
    sound: tuple[str, ...] = (),
    more: tuple[str, ...] = (),
    kind: str = "mov",
) -> bytes:
    """A test pattern that moves. `sound` says how a tone is stored."""
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder, f"video.{kind}")
        tone = ("-f", "lavfi", "-i", f"sine=duration={seconds}:sample_rate=48000") if sound else ()
        ffmpeg(
            *("-f", "lavfi", "-i", f"testsrc2=duration={seconds}:size={size}:rate=25", *tone),
            *(*encoder, "-crf", str(crf), *sound, *more, str(out)),
        )
        return out.read_bytes()


def with_old_phone_sound(seconds: int) -> bytes:
    """A video with AMR sound, as old phones made it: noise, in frames of 20 ms.

    No encoder here makes AMR, but any bytes make a frame after the one that says its size.
    """
    noise = random.Random(3)
    frames = b"".join(b"\x3c" + noise.randbytes(31) for _ in range(seconds * 50))
    with tempfile.TemporaryDirectory() as folder:
        sound, picture, out = (Path(folder, name) for name in ("sound.amr", "picture.mp4", "out.3gp"))
        sound.write_bytes(b"#!AMR\n" + frames)
        picture.write_bytes(video(seconds=seconds, kind="mp4"))
        ffmpeg("-i", str(picture), "-i", str(sound), "-map", "0:v", "-map", "1:a", "-c", "copy", str(out))
        return out.read_bytes()


def changed(data: bytes, *arguments: str, before: tuple[str, ...] = (), kind: str = "mov") -> bytes:
    """A video after ffmpeg does something to it."""
    with tempfile.TemporaryDirectory() as folder:
        old, new = Path(folder, "old"), Path(folder, f"new.{kind}")
        old.write_bytes(data)
        ffmpeg(*before, "-i", str(old), *arguments, str(new))
        return new.read_bytes()


def described(data: bytes) -> str:
    """What ffmpeg says of a video's tracks."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "video")
        path.write_bytes(data)
        return ffmpeg("-i", str(path), "-map", "0:v:0", "-frames:v", "1", "-f", "null", "-").decode()


def dimensions(data: bytes) -> tuple[int, int]:
    """A video's width and height, as stored."""
    found = re.search(r"Video: .*?, (\d+)x(\d+)[ ,]", described(data))
    return int(found[1]), int(found[2])


def times(data: bytes) -> list[float]:
    """When each picture is shown, in seconds."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "video")
        path.write_bytes(data)
        showing = ("-map", "0:v:0", "-vf", "showinfo", "-fps_mode", "passthrough", "-f", "null", "-")
        said = ffmpeg("-i", str(path), "-copyts", *showing)
        return [float(t) for t in re.findall(r"pts_time:([\d.]+)", said.decode())]


def shape(data: bytes) -> float:
    """Width to height of the first picture as shown: turned, and with the shape of its pixels."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "video")
        path.write_bytes(data)
        said = ffmpeg("-i", str(path), "-vf", "showinfo", "-frames:v", "1", "-an", "-f", "null", "-").decode()
        across, down, width, height = map(int, re.search(r"sar:(\d+)/(\d+) s:(\d+)x(\d+)", said).groups())
        return (across or 1) / (down or 1) * width / height


def corners(data: bytes) -> list[tuple[int, ...]]:
    """The color of each quarter of the first picture as shown: top left, top right, and the two below."""
    with tempfile.TemporaryDirectory() as folder:
        path, out = Path(folder, "video"), Path(folder, "picture")
        path.write_bytes(data)
        # As RGB first: a picture is stored with one color for every four pixels, so all four would be alike.
        area = ("-vf", "format=rgb24,scale=2:2:flags=area", "-f", "rawvideo")
        ffmpeg("-i", str(path), "-frames:v", "1", *area, str(out))
        pixels = out.read_bytes()
        return [tuple(pixels[at : at + 3]) for at in range(0, 12, 3)]


def box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", len(body) + 8, kind) + body


def with_box(data: bytes, path: tuple[bytes, ...], added: bytes) -> bytes:
    """A video with a box added inside the first one at this path. Its `moov` must be last."""
    if not path:
        return data + added
    at = 0
    while at < len(data):
        size = struct.unpack_from(">I", data, at)[0]
        if data[at + 4 : at + 8] == path[0]:
            inside = with_box(data[at + 8 : at + size], path[1:], added)
            return data[:at] + box(path[0], inside) + data[at + size :]
        at += size
    raise AssertionError(f"no {path[0]!r}")


# Other tracks, made up, and read without the app's own code. Only for the short form of each box.

SAMPLES = [b"one", b"", random.Random(1).randbytes(1000), b"four", b"five!"]
LASTING = [100, 1, 60, 139, 100]  # thousandths of a second
EACH = [2, 2, 1]  # samples in each piece of data. Between the pieces is something else.


def with_track(
    data: bytes,
    handler: bytes = b"meta",
    codec: bytes = b"gpmd",
    *,
    number: int = 7,
    first: bool = False,  # before the other tracks
    wide: bool = False,  # with positions of 64 bits
    samples: list[bytes] = SAMPLES,
    edits: list[tuple[int, int]] = (),  # how long, and from where in its data, or -1 for nothing
    links: bytes = b"",
    flags: int = 15,
    more: bytes = b"",  # in its table
    spare: int = 0,  # unused bytes at the end of what says where its data is
) -> bytes:
    """A video with one more track. Its `moov` must be last, and count in thousandths of a second."""

    def full(kind: bytes, form: str, *values, flags: int = 0) -> bytes:
        room = bytes(spare if kind in (b"stsc", b"stco") else 0)
        return box(kind, struct.pack(">I" + form, flags, *values) + room)

    moov = next(at for kind, at, _ in _boxes(data, 0, len(data)) if kind == b"moov")
    pieces, taken = [], iter(samples)
    for count in EACH:
        pieces.append(b"".join(next(taken) for _ in range(count)))
    starts = [moov + 8 + sum(len(p) + 7 for p in pieces[:n]) for n in range(len(pieces))]
    sound = struct.pack(">8x2H4xI", 4, 16, 48000 << 16) if handler == b"soun" else bytes(20)
    alike = len(set(map(len, samples))) == 1
    lengths = (len(samples[0]), len(samples)) if alike else (0, len(samples), *map(len, samples))
    table = [
        box(b"stsd", struct.pack(">II", 0, 1) + box(codec, bytes(7) + b"\x01" + sound)),
        full(b"stts", "I10I", 5, *(n for pair in zip([1] * 5, LASTING, strict=True) for n in pair)),
        full(b"stsc", "I6I", 2, 1, 2, 1, 3, 1, 1),  # as EACH: said only where it changes
        full(b"stsz", f"{len(lengths)}I", *lengths),
        full(b"co64" if wide else b"stco", f"I{len(starts)}{'Q' if wide else 'I'}", len(starts), *starts),
        more,
    ]
    plain = struct.pack(">9I", 1 << 16, 0, 0, 0, 1 << 16, 0, 0, 0, 1 << 30)
    parts = [box(b"tkhd", struct.pack(">6I16x", flags, 0, 0, number, 0, sum(LASTING)) + plain + bytes(8))]
    if edits:
        said = b"".join(struct.pack(">IiI", *edit, 1 << 16) for edit in edits)
        parts.append(box(b"edts", box(b"elst", struct.pack(">II", 0, len(edits)) + said)))
    if links:
        parts.append(box(b"tref", links))
    here = box(b"dinf", box(b"dref", struct.pack(">II", 0, 1) + full(b"url ", "", flags=1)))
    media = [
        full(b"mdhd", "4I2H", 0, 0, 1000, sum(LASTING), 0x55C4, 0),
        box(b"hdlr", bytes(8) + handler + bytes(12) + b"made up\0"),
        box(b"minf", full(b"nmhd", "") + here + box(b"stbl", b"".join(table))),
    ]
    made = box(b"trak", b"".join(parts) + box(b"mdia", b"".join(media)))
    inside = [data[at : at + size] for _, at, size in _boxes(data, moov + 8, len(data))]
    inside.insert(1 if first else len(inside), made)
    added = box(b"mdat", b"".join(piece + b"between" for piece in pieces))
    return data[:moov] + added + box(b"moov", b"".join(inside))


def _boxes(data: bytes, at: int, end: int):
    while at < end:
        size, kind = struct.unpack_from(">I4s", data, at)
        yield kind, at, size
        at += size


def _find(data: bytes, at: int, end: int, *path: bytes) -> int:
    """Where the first box at this path begins."""
    for name in path:
        found, size = next((a, s) for kind, a, s in _boxes(data, at, end) if kind == name)
        at, end = found + 8, found + size
    return found


def _tracks(data: bytes) -> dict[int, tuple[int, int]]:
    """Where each track's box begins and ends, by its number, in order."""
    moov = _find(data, 0, len(data), b"moov")
    size = struct.unpack_from(">I", data, moov)[0]
    traks = [(at, at + n) for kind, at, n in _boxes(data, moov + 8, moov + size) if kind == b"trak"]
    return {
        struct.unpack_from(">I", data, _find(data, at + 8, end, b"tkhd") + 20)[0]: (at, end)
        for at, end in traks
    }


def carried(data: bytes, number: int = 7, samples: list[bytes] = SAMPLES) -> tuple[bytes, list[bytes]]:
    """All that a file says of a track from `with_track`, apart from where its data is, and that data."""
    at, end = _tracks(data)[number]
    table = _find(data, at + 8, end, b"mdia", b"minf", b"stbl")
    until = table + struct.unpack_from(">I", data, table)[0]
    kind, places, size = next(b for b in _boxes(data, table + 8, until) if b[0] in (b"stco", b"co64"))
    starts = struct.unpack_from(">3I" if kind == b"stco" else ">3Q", data, places + 16)
    lengths = [sum(map(len, samples[a:b])) for a, b in ((0, 2), (2, 4), (4, 5))]
    pieces = [data[start : start + length] for start, length in zip(starts, lengths, strict=True)]
    return data[at : places + 16] + data[places + size : end], pieces


def kinds(data: bytes) -> list[bytes]:
    """The boxes at the top of a file."""
    return [kind for kind, _, _ in _boxes(data, 0, len(data))]


def languages(data: bytes) -> list[int]:
    """The language of each track, as stored."""
    headers = [_find(data, at + 8, end, b"mdia", b"mdhd") for at, end in _tracks(data).values()]
    return [struct.unpack_from(">H", data, header + 28)[0] for header in headers]


def identities(data: bytes) -> list[tuple]:
    """Each track's number, flags, group, volume and links to others."""
    found = []
    for number, (at, end) in _tracks(data).items():
        header = _find(data, at + 8, end, b"tkhd")
        links = [data[a : a + size] for kind, a, size in _boxes(data, at + 8, end) if kind == b"tref"]
        _, group, volume = struct.unpack_from(">hhH", data, header + 40)
        found.append((number, data[header + 11], group, volume, links))
    return found


def with_header(data: bytes, number: int | None, at: int, form: str, *values) -> bytes:
    """A video with numbers changed in a track's header, or in the movie's."""
    changed = bytearray(data)
    struct.pack_into(form, changed, _header(data, number) + at, *values)
    return bytes(changed)


def _header(data: bytes, number: int | None) -> int:
    if number is None:
        return _find(data, 0, len(data), b"moov", b"mvhd")
    return _find(data, _tracks(data)[number][0] + 8, _tracks(data)[number][1], b"tkhd")


def turned(data: bytes, number: int | None, *turn: int) -> bytes:
    """A video whose picture track or whole movie says to turn it: a, b, c, d, and a step across and down."""
    a, b, c, d, x, y = (v << 16 for v in turn)
    return with_header(data, number, 44 if number is None else 48, ">9i", a, b, 0, c, d, 0, x, y, 1 << 30)


def turn(data: bytes, number: int | None) -> tuple[float, ...]:
    at = _header(data, number) + (44 if number is None else 48)
    a, b, _, c, d, _, x, y = struct.unpack_from(">8i", data, at)
    return tuple(v / 65536 for v in (a, b, c, d, x, y))


def clock(data: bytes) -> tuple[int, int]:
    """How many units make a second in a movie, and how many it lasts."""
    return struct.unpack_from(">II", data, _header(data, None) + 20)
