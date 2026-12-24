"""Making a video smaller with ffmpeg, with everything it says about itself.

A video goes in, and a smaller one of the same kind or a reason to leave it alone comes out. As with photos,
only what can be done simply and reliably is touched, and the result is checked against the original.
"""

import logging
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from . import ffmpeg, mp4
from .options import SMALLER_BY, VideoQuality, VideoSize
from .shrink import LeftAlone

log = logging.getLogger(__name__)

MOST_SECONDS = 30 * 60  # on one video, and then it's left alone
SHORT_SIDE = {"1080p": 1080, "720p": 720}

# The quality number for Best quality, by the new video's short side in pixels, at least. A lower number is
# better and larger.
_H265 = [(1400, 26), (900, 24), (600, 23), (0, 22)]
_H264 = [(1400, 25), (900, 22), (600, 21), (0, 20)]
_LOWER: dict[VideoQuality, int] = {"best": 0, "balanced": 3, "smaller": 6}

STEREO, MONO = 128_000, 80_000  # bits a second for sound

# The kinds of sound that are compressed. Any other track that isn't pictures is copied as it is, such as an
# iPhone's spatial sound and its notes about each moment, or a drone's record of where it went.
SOUND = {
    *("mp4a", "alac", "ac-3", ".mp3"),
    *("sowt", "twos", "raw ", "in24", "in32", "fl32", "lpcm", "ipcm"),  # uncompressed
    *("ulaw", "alaw", "ima4", "samr", "sawb"),  # older cameras and phones
}
# How a video says it is 3D or all around. Without it, the new one would look wrong.
SPECIAL = {b"st3d", b"sv3d", b"vexu", b"hfov", b"lhvC"}


@dataclass(frozen=True)
class Look:
    """What ffmpeg says of a video's first picture, as it's stored, which may be on its side."""

    starts: float  # seconds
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
        picture, sounds = _tracks(movie)
        converted = [track.number for track in (picture, *sounds)]
        mp4.check_tracks(data, converted)
    except mp4.Unreadable:
        raise LeftAlone("damaged" if b"moov" in data else "format") from None
    except mp4.Unknown:
        raise LeftAlone("information") from None
    with tempfile.TemporaryDirectory(dir=folder) as made_in:
        original, smaller = Path(made_in, "original"), Path(made_in, "smaller")
        original.write_bytes(data)
        look = _look(original, picture, check)
        command = [*_pictures(look, picture, size, quality), *_sounds(sounds), *_kind(movie)]
        _ffmpeg(original, [*command, str(smaller)], check)
        try:
            made = mp4.with_everything(smaller.read_bytes(), data, converted)
            if len(made) > len(data) * (1 - SMALLER_BY):
                raise LeftAlone("small")
            if mp4.information(made) != said or not mp4.same_tracks(made, data, converted):
                raise LeftAlone("information")
            new = mp4.read(made)
        except mp4.Unknown, mp4.Unreadable:
            raise LeftAlone("information") from None
        smaller.write_bytes(made)
        new_look = _look(smaller, picture, check)
        if new_look.colors != look.colors:
            raise LeftAlone("colors")
        # If the pictures began at another moment, the tracks that were copied wouldn't fit them.
        if abs(new_look.shape / look.shape - 1) > 0.02 or abs(new_look.starts - look.starts) > 0.01:
            raise LeftAlone("damaged")
        if not _as_long(movie, sounds, new):
            raise LeftAlone("damaged")
        everything = [word for number in converted for word in _only(number)]
        _ffmpeg(smaller, [*everything, "-f", "null", "-"], check)  # all of it plays
    return made


def _tracks(movie: mp4.Movie) -> tuple[mp4.Track, list[mp4.Track]]:
    """The pictures and each sound to convert. Every other track is copied."""
    pictures = movie.of("vide")
    if not pictures:
        raise LeftAlone("format")
    if len(pictures) > 1:
        raise LeftAlone("several")
    if pictures[0].extras & SPECIAL:
        raise LeftAlone("format")
    if not pictures[0].samples:
        raise LeftAlone("damaged")
    # ffmpeg reads all of a sound as what it is at the start, so one that changes would become noise.
    known = [track for track in movie.of("soun") if track.codec in SOUND and not track.changes]
    return pictures[0], [track for track in known if track.samples]


def _as_long(old: mp4.Movie, sounds: list[mp4.Track], new: mp4.Movie) -> bool:
    """Whether the new video plays as long, with as many pictures and as much of each sound."""
    [was], [now] = old.of("vide"), new.of("vide")
    pictures, slack = was.samples, 0.01
    if was.seconds > was.plays + 0.25:  # it's trimmed, and holds more than it shows
        pictures, slack = pictures * was.plays / was.seconds, 0.1  # they may not be evenly spaced
    lasts = {track.number: track.seconds for track in new.tracks}
    return (
        # If a trim cuts through a picture, ffmpeg starts with the next one, before its time.
        abs(now.plays - was.plays) <= 0.1
        and abs(now.samples - pictures) <= max(2, pictures * slack)
        # A trimmed video's sound holds more than plays, too.
        and all(lasts[sound.number] >= min(sound.seconds, sound.plays) - 0.25 for sound in sounds)
    )


# What ffmpeg is asked to do


def _only(number: int) -> list[str]:
    """Take this track. ffmpeg's own order can differ from the file's, and may start with a cover picture."""
    return ["-map", f"0:i:{number}"]


def _pictures(look: Look, picture: mp4.Track, size: VideoSize, quality: VideoQuality) -> list[str]:
    """The same kind of video, in the same colors, so that it looks the same and plays wherever it did."""
    h265 = picture.codec in ("hvc1", "hev1")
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
        encoder = ["libx265", "-tag:v", "hvc1", "-x265-params", f"pools={ffmpeg.THREADS}:log-level=error"]
    else:
        encoder = ["libx264", "-threads", ffmpeg.THREADS]
    return [
        *(*_only(picture.number), *filters, "-c:v", *encoder),
        *("-preset", "medium", "-crf", str(number), "-pix_fmt", stored),
        # Each picture at its own time, which phones vary. Otherwise, a time that isn't a whole number of
        # pictures from zero, as when a video starts late, would be rounded to one.
        *("-fps_mode", "passthrough", "-enc_time_base", "demux"),
    ]


def _sounds(sounds: list[mp4.Track]) -> list[str]:
    asked = []
    for n, sound in enumerate(sounds):
        channels, most = (1, MONO) if sound.channels == 1 else (2, STEREO)
        asked += _only(sound.number)
        if sound.codec == "mp4a" and 0 < sound.rate <= most * 1.1:
            asked += [f"-c:a:{n}", "copy"]
        else:
            asked += [f"-c:a:{n}", "aac", f"-b:a:{n}", str(most), f"-ac:a:{n}", str(channels)]
    return asked


def _kind(movie: mp4.Movie) -> list[str]:
    kind = "mov" if movie.brand == "qt  " else "3gp" if movie.brand.startswith("3g") else "mp4"
    return [
        # What the original says about itself is copied afterwards, exactly.
        *("-map_metadata", "-1", "-map_chapters", "-1", "-fflags", "+bitexact"),
        # The tracks that are copied say in these units when they start, and what starts late must stay so.
        *("-movie_timescale", str(movie.scale), "-copyts", "-f", kind),
    ]


def _look(video: Path, picture: mp4.Track, check: Callable[[], None]) -> Look:
    asked = [*_only(picture.number), "-copyts", "-vf", "showinfo", "-frames:v", "1", "-f", "null", "-"]
    said = _ffmpeg(video, asked, check, "info")
    found = re.search(r" pts_time:([\d.-]+) .*? fmt:(\w+) .*?sar:(\d+)/(\d+) s:(\d+)x(\d+) i:(\w)", said)
    colors = re.search(r"color_range:.*", said)
    if not found or not colors:
        raise LeftAlone("damaged")
    starts, stored, across, down, width, height, order = found.groups()
    pixel = Fraction(int(across), int(down)) if int(across) and int(down) else Fraction(1)
    shape = pixel * int(width) / int(height)
    return Look(float(starts), stored, int(width), int(height), shape, order != "P", colors[0].strip())


def _ffmpeg(video: Path, arguments: list[str], check: Callable[[], None], say: str = "error") -> str:
    """Have ffmpeg read a video, and return what it said. Raises LeftAlone if anything went wrong."""
    # It's read only as this kind of video, whatever it looks like: some others list more files to open.
    # Pictures stay on their side, as they're stored: a camera's notes about places in them are, too.
    reading = ["-f", "mov", "-noautorotate"]
    try:
        return ffmpeg.run(video, reading, arguments, seconds=MOST_SECONDS, check=check, say=say)
    except ffmpeg.TooSlow:
        raise LeftAlone("slow") from None
    except ffmpeg.Failed:
        raise LeftAlone("damaged") from None
    except (OSError, RuntimeError) as error:  # as in shrink.py
        log.warning("Couldn't make a video smaller, so it stays as it is: %r", error)
        raise LeftAlone("unchecked") from None
