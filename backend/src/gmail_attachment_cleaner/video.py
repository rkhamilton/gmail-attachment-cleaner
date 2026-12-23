"""Making a video smaller with ffmpeg, with everything it says about itself.

A video goes in, and a smaller one of the same kind or a reason to leave it alone comes out. As with photos,
only what can be done simply and reliably is touched, and the result is checked against the original.
"""

import logging
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import imageio_ffmpeg

from . import mp4
from .options import SMALLER_BY, VideoQuality, VideoSize
from .shrink import LeftAlone

log = logging.getLogger(__name__)

MOST_SECONDS = 30 * 60  # on one video, and then it's left alone
LOOK_EVERY = 0.25  # seconds between checks that the person hasn't pressed Stop
THREADS = str(max(1, (os.cpu_count() or 2) // 2))  # so the computer can still be used
SHORT_SIDE = {"1080p": 1080, "720p": 720}

# The quality number for Best quality, by the new video's short side in pixels, at least. A lower number is
# better and larger.
_H265 = [(1400, 26), (900, 24), (600, 23), (0, 22)]
_H264 = [(1400, 25), (900, 22), (600, 21), (0, 20)]
_LOWER: dict[VideoQuality, int] = {"best": 0, "balanced": 3, "smaller": 6}

STEREO, MONO = 128_000, 80_000  # bits a second for sound

# Tracks that aren't carried over: notes about each moment, such as where faces are, clocks, and an iPhone's
# second sound track, for headphones that follow the head.
NOTES = ("meta", "tmcd")
SPATIAL_SOUND = "apac"
# How a video says it is 3D or all around. Without it, the new one would look wrong.
SPECIAL = {b"st3d", b"sv3d", b"vexu", b"hfov", b"lhvC"}


@dataclass(frozen=True)
class Look:
    """What ffmpeg says of a video's first picture, turned the right way up."""

    stored: str  # how its pixels are, such as "yuv420p"
    width: int
    height: int
    shape: Fraction  # width to height as shown, when its pixels aren't square
    halves: bool  # made of half pictures, as for old TVs
    colors: str


def shrink_video(
    data: bytes, size: VideoSize, quality: VideoQuality, folder: Path, check: Callable[[], None]
) -> bytes:
    """The video, smaller. Raises LeftAlone if it should stay as it is.

    `check` is called often, and what it raises ends the work. `folder` is where ffmpeg's files go meanwhile.
    """
    try:
        movie = mp4.read(data)
        said = mp4.information(data)
    except mp4.Unreadable:
        raise LeftAlone("damaged" if b"moov" in data else "format") from None
    except mp4.Unknown:
        raise LeftAlone("information") from None
    picture, sound = _tracks(movie)
    with tempfile.TemporaryDirectory(dir=folder) as made_in:
        original, smaller = Path(made_in, "original"), Path(made_in, "smaller")
        original.write_bytes(data)
        look = _look(original, check)
        command = [*_pictures(look, picture.codec, size, quality), *_sound(sound), *_kind(movie.brand)]
        _ffmpeg(original, [*command, str(smaller)], check)
        try:
            sources = [movie.tracks.index(track) for track in (picture, sound) if track]
            made = mp4.with_information(smaller.read_bytes(), data, sources)
            if mp4.information(made) != said:
                raise LeftAlone("information")
            new = mp4.read(made)
        except mp4.Unknown, mp4.Unreadable:
            raise LeftAlone("information") from None
        if len(made) > len(data) * (1 - SMALLER_BY):
            raise LeftAlone("small")
        smaller.write_bytes(made)
        new_look = _look(smaller, check)
        if new_look.colors != look.colors:
            raise LeftAlone("colors")
        if abs(new_look.shape / look.shape - 1) > 0.02 or not _as_long(movie, new):
            raise LeftAlone("damaged")
        _ffmpeg(smaller, ["-f", "null", "-"], check)  # all of it plays
    return made


def _tracks(movie: mp4.Movie) -> tuple[mp4.Track, mp4.Track | None]:
    """The pictures and the sound, if there is nothing else that would be missed."""
    pictures = movie.of("vide")
    sounds = [track for track in movie.of("soun") if track.codec != SPATIAL_SOUND]
    others = [track for track in movie.tracks if track.kind not in ("vide", "soun", *NOTES)]
    if not pictures:
        raise LeftAlone("format")
    if len(pictures) > 1 or len(sounds) > 1 or others or (movie.of("soun") and not sounds):
        raise LeftAlone("several")
    if pictures[0].extras & SPECIAL:
        raise LeftAlone("format")
    if not pictures[0].samples:
        raise LeftAlone("damaged")
    return pictures[0], sounds[0] if sounds else None


def _as_long(old: mp4.Movie, new: mp4.Movie) -> bool:
    """Whether the new video plays as long, with as many pictures and the sound."""
    [was], [now] = old.of("vide"), new.of("vide")
    pictures, slack = was.samples, 0.01
    if was.seconds > old.seconds + 0.25:  # it's trimmed, and holds more than it shows
        pictures, slack = pictures * old.seconds / was.seconds, 0.1  # they may not be evenly spaced
    return (
        abs(new.seconds - old.seconds) <= 0.25
        and abs(now.samples - pictures) <= max(2, pictures * slack)
        and bool(new.of("soun")) == bool(old.of("soun"))
    )


# What ffmpeg is asked to do


def _pictures(look: Look, codec: str, size: VideoSize, quality: VideoQuality) -> list[str]:
    """The same kind of video, in the same colors, so that it looks the same and plays wherever it did."""
    h265 = codec in ("hvc1", "hev1")
    full = look.stored.startswith("yuvj")
    if look.halves or "smpte2084" in look.colors:  # that is HDR10, which hasn't been tried
        raise LeftAlone("colors")
    if look.stored == "yuv420p10le" and h265:
        stored = look.stored
    elif look.stored in ("yuv420p", "yuv422p", "yuv444p", "yuvj420p", "yuvj422p", "yuvj444p"):
        stored = "yuvj420p" if full else "yuv420p"  # what plays everywhere
    else:
        raise LeftAlone("colors")
    short = min(look.width, look.height)
    wanted = min(short, SHORT_SIDE.get(size, short))
    filters = []
    if wanted < short:
        across, down = (-2, wanted) if look.width >= look.height else (wanted, -2)
        filters = ["-vf", f"scale={across}:{down}:flags=lanczos"]
    elif look.width % 2 or look.height % 2:
        filters = ["-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2"]
    number = next(n for least, n in (_H265 if h265 else _H264) if wanted >= least) + _LOWER[quality]
    if h265:
        encoder = ["libx265", "-tag:v", "hvc1", "-x265-params", f"pools={THREADS}:log-level=error"]
    else:
        encoder = ["libx264", "-threads", THREADS]
    return [
        *("-map", "0:v:0", *filters, "-c:v", *encoder),
        *("-preset", "medium", "-crf", str(number), "-pix_fmt", stored),
        *("-fps_mode", "passthrough"),  # each picture at its own time, which phones vary
    ]


def _sound(sound: mp4.Track | None) -> list[str]:
    if sound is None:
        return []
    channels, most = (1, MONO) if sound.channels == 1 else (2, STEREO)
    if sound.codec == "mp4a" and 0 < sound.rate <= most * 1.1:
        return ["-map", "0:a:0", "-c:a", "copy"]
    return ["-map", "0:a:0", "-c:a", "aac", "-b:a", str(most), "-ac", str(channels)]


def _kind(brand: str) -> list[str]:
    kind = "mov" if brand == "qt  " else "3gp" if brand.startswith("3g") else "mp4"
    # What the original says about itself is copied afterwards, exactly.
    return ["-map_metadata", "-1", "-map_chapters", "-1", "-fflags", "+bitexact", "-f", kind]


def _look(video: Path, check: Callable[[], None]) -> Look:
    said = _ffmpeg(
        video, ["-map", "0:v:0", "-vf", "showinfo", "-frames:v", "1", "-f", "null", "-"], check, "info"
    )
    picture = re.search(r" fmt:(\w+) .*?sar:(\d+)/(\d+) s:(\d+)x(\d+) i:(\w)", said)
    colors = re.search(r"color_range:.*", said)
    if not picture or not colors:
        raise LeftAlone("damaged")
    stored, across, down, width, height, order = picture.groups()
    pixel = Fraction(int(across), int(down)) if int(across) and int(down) else Fraction(1)
    shape = pixel * int(width) / int(height)
    return Look(stored, int(width), int(height), shape, order != "P", colors[0].strip())


def _ffmpeg(video: Path, arguments: list[str], check: Callable[[], None], say: str = "error") -> str:
    """Have ffmpeg read a video, and return what it said. Raises LeftAlone if anything went wrong."""
    command = [
        *(imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-nostdin", "-nostats", "-loglevel", say),
        *("-y", "-xerror"),  # stop at the first thing wrong, rather than leave it out
        # The file is from a stranger: it's read only as this kind of video, and can't name others to open.
        *("-threads", THREADS, "-protocol_whitelist", "file", "-f", "mov", "-i", str(video)),
        *arguments,
    ]
    end = time.monotonic() + MOST_SECONDS
    with tempfile.TemporaryFile() as said:
        # On Windows, these keep it at a low priority and without a window of its own.
        flags = [getattr(subprocess, name, 0) for name in ("BELOW_NORMAL_PRIORITY_CLASS", "CREATE_NO_WINDOW")]
        ffmpeg = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=said, stderr=said, creationflags=sum(flags)
        )
        try:
            if hasattr(os, "setpriority"):
                # Never higher than the app's own, which the system refuses.
                os.setpriority(os.PRIO_PROCESS, ffmpeg.pid, max(10, os.getpriority(os.PRIO_PROCESS, 0)))
            while True:
                try:
                    failed = ffmpeg.wait(LOOK_EVERY)
                    break
                except subprocess.TimeoutExpired:
                    check()
                    if time.monotonic() > end:
                        raise LeftAlone("slow") from None
        finally:
            if ffmpeg.poll() is None:
                ffmpeg.kill()
                ffmpeg.wait()
        said.seek(0)
        words = said.read().decode("utf-8", "replace")
    if failed:
        log.info("ffmpeg stopped with code %d", failed)
        raise LeftAlone("damaged")
    return words
