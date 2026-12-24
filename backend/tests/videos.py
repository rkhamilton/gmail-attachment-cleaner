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
        said = ffmpeg(
            "-i", str(path), "-map", "0:v:0", "-vf", "showinfo", "-fps_mode", "passthrough", "-f", "null", "-"
        )
        return [float(t) for t in re.findall(r"pts_time:([\d.]+)", said.decode())]


def corners(data: bytes) -> list[tuple[int, ...]]:
    """The color of each quarter of the first picture as shown: top left, top right, and the two below."""
    with tempfile.TemporaryDirectory() as folder:
        path, out = Path(folder, "video"), Path(folder, "picture")
        path.write_bytes(data)
        area = ("-frames:v", "1", "-vf", "scale=2:2:flags=area", "-pix_fmt", "rgb24", "-f", "rawvideo")
        ffmpeg("-i", str(path), *area, str(out))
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
