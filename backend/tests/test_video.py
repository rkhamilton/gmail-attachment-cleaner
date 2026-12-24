"""Videos made smaller by the real ffmpeg, checked by reading what comes out."""

import os
import struct
import subprocess
import sys
import time

import imageio_ffmpeg
import pytest

from gmail_attachment_cleaner import ffmpeg, mp4, video
from gmail_attachment_cleaner.shrink import LeftAlone

from . import videos

PCM = ("-c:a", "pcm_s16le", "-ac", "2")


@pytest.fixture
def smaller(tmp_path):
    """Makes a video smaller, and checks that nothing is left on disk whatever happens."""

    def make(data, size="same", quality="smaller", check=lambda: None) -> bytes:
        try:
            return video.shrink_video(data, size, quality, tmp_path, check)
        finally:
            assert not list(tmp_path.iterdir())

    return make


def left_alone(smaller, data, **how) -> str:
    with pytest.raises(LeftAlone) as left:
        smaller(data, **how)
    return left.value.why


# How large


@pytest.mark.parametrize(
    ("stored", "size", "becomes"),
    [
        ("1280x960", "720p", (960, 720)),
        ("960x1280", "720p", (720, 960)),  # upright: still the short side
        ("640x360", "1080p", (640, 360)),  # never larger
        ("1280x960", "same", (1280, 960)),
    ],
)
def test_the_short_side_becomes_the_chosen_size(smaller, stored, size, becomes):
    assert videos.dimensions(smaller(videos.video(stored), size)) == becomes


def test_a_better_quality_makes_a_larger_file(smaller):
    data = videos.video()
    sizes = [len(smaller(data, quality=quality)) for quality in ("best", "balanced", "smaller")]
    assert sizes[0] > sizes[1] > sizes[2]


def test_a_video_that_would_barely_shrink_is_left_alone(smaller):
    assert left_alone(smaller, videos.video(crf=30), quality="best") == "small"


@pytest.mark.skipif(not hasattr(os, "setpriority"), reason="Windows sets it another way")
def test_a_video_never_asks_for_a_higher_priority_than_the_app_has(smaller, monkeypatch):
    asked = []
    monkeypatch.setattr(os, "getpriority", lambda which, who: 15)
    monkeypatch.setattr(os, "setpriority", lambda which, who, priority: asked.append(priority))
    smaller(videos.video())
    assert set(asked) == {15}


# How it looks and plays


def test_a_video_filmed_upright_on_a_phone_stays_upright(smaller):
    # A phone stores it on its side, and says to turn it.
    turned = videos.changed(videos.video(), "-c", "copy", before=("-display_rotation", "90"))
    made = smaller(turned)
    assert videos.dimensions(made) == (240, 320)
    for before, after in zip(videos.corners(turned), videos.corners(made), strict=True):
        assert after == pytest.approx(before, abs=6)


def test_pixels_that_are_not_square_stay_so(smaller):
    # An old camcorder's 4:3 picture that is shown at 16:9.
    made = smaller(videos.video(more=("-vf", "setsar=4/3")))
    assert "SAR 4:3 DAR 16:9" in videos.described(made)


def test_each_picture_keeps_its_own_time(smaller):
    # A phone in poor light: the pictures come further and further apart.
    uneven = videos.video(more=("-vf", "setpts=PTS*(1+N/10)", "-fps_mode", "passthrough"))
    before = videos.times(uneven)
    assert len({round(b - a, 3) for a, b in zip(before, before[1:], strict=False)}) >= 3
    assert videos.times(smaller(uneven)) == pytest.approx(before, abs=0.002)


def test_an_iphone_hdr_video_stays_hdr(smaller):
    made = videos.described(smaller(videos.video(encoder=videos.HLG)))
    assert "hevc (Main 10) (hvc1" in made
    assert "yuv420p10le(tv, bt2020nc/bt2020/arib-std-b67" in made


def test_hdr10_is_left_alone(smaller):
    hdr10 = tuple(word.replace("arib-std-b67", "smpte2084") for word in videos.HLG)
    assert left_alone(smaller, videos.video(encoder=hdr10)) == "colors"


def test_a_phone_that_describes_its_colors_two_ways_keeps_both(smaller):
    # A Nokia 6.1's pictures say one thing and the file around them another. Players differ in which counts.
    plain = videos.video(kind="mp4")
    said = videos.box(b"colr", b"nclx" + struct.pack(">HHHB", 1, 1, 1, 0))
    made = smaller(_with_colors(plain, said))
    assert said in made
    assert made.count(b"colrnclx") == 1


def _with_colors(data: bytes, said: bytes) -> bytes:
    """Put a box after the pictures' description, making every box around it larger."""
    at = data.index(b"avcC") - 4
    grown = bytearray(data[:at] + said + data[at:])
    for kind in (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd", b"avc1"):
        size_at = data.index(kind, data.index(b"moov")) - 4
        struct.pack_into(">I", grown, size_at, struct.unpack_from(">I", data, size_at)[0] + len(said))
    return bytes(grown)


# Its sound


def test_a_video_without_sound_stays_without(smaller):
    assert mp4.read(smaller(videos.video())).of("soun") == []


def cameras_sound() -> bytes:
    return videos.video(seconds=1, sound=PCM)


def old_cameras_sound() -> bytes:
    return videos.video(seconds=1, sound=("-c:a", "pcm_mulaw", "-ar", "8000", "-ac", "1"))


def old_phones_sound() -> bytes:
    return videos.with_old_phone_sound(1)


def iphones_two_tracks() -> bytes:
    """A second track of sound, for headphones that follow the head."""
    two = videos.changed(cameras_sound(), "-map", "0:v", "-map", "0:a", "-map", "0:a", "-c", "copy")
    before, _, after = two.rpartition(b"sowt")  # what the second track's sound is stored as
    return before + b"apac" + after


@pytest.mark.parametrize(
    ("make", "channels"),
    [(cameras_sound, 2), (old_cameras_sound, 1), (old_phones_sound, 1), (iphones_two_tracks, 2)],
)
def test_sound_is_compressed_and_all_of_it_kept(smaller, make, channels):
    [sound] = mp4.read(smaller(make())).of("soun")
    assert (sound.codec, sound.channels) == ("mp4a", channels)
    assert sound.seconds == pytest.approx(1, abs=0.15)  # sound comes in blocks of up to 0.13 seconds
    assert sound.rate < 150_000


def test_sound_that_is_small_already_is_not_compressed_again(smaller):
    data = videos.video(sound=("-c:a", "aac", "-b:a", "64k"))
    [before], [after] = mp4.read(data).of("soun"), mp4.read(smaller(data)).of("soun")
    assert (after.size, after.samples) == (before.size, before.samples)


# What it says about itself


def test_everything_the_video_says_about_itself_is_kept(smaller):
    told = {
        (b"moov",): videos.box(b"udta", videos.box(b"\xa9xyz", b"\x00\x12\x15\xc7+27.5916+086.5640/")),
        (b"moov", b"trak"): videos.box(b"meta", videos.box(b"hdlr", bytes(24)) + b"\x00\x00\x00\x0clens24mm"),
        (): videos.box(b"uuid", b"a camera's own notes, in its own way"),
    }
    data = videos.video(more=("-metadata", "creation_time=2019-07-24T08:25:40Z"))
    for path, said in told.items():
        data = videos.with_box(data, path, said)
    made = smaller(data)
    assert all(said in made for said in told.values())
    assert "2019-07-24T08:25:40" in videos.described(made)


def test_a_date_too_large_for_the_usual_place_is_kept(smaller):
    # Google Photos has written thousandths of a second where seconds belong.
    data = videos.video()
    at = data.index(b"mvhd") + 4
    (scale, length) = struct.unpack_from(">II", data, at + 12)
    long = b"\x01\x00\x00\x00" + struct.pack(">QQIQ", 0x1189E40BE0C, 0xD45FE269, scale, length)
    header = videos.box(b"mvhd", long + data[at + 20 : at + 100])
    moov = data.index(b"moov") - 4
    body = data[moov + 8 : at - 8] + header + data[at + 100 :]
    made = smaller(data[:moov] + videos.box(b"moov", body))
    assert made[made.index(b"mvhd") + 8 :][:16] == struct.pack(">QQ", 0x1189E40BE0C, 0xD45FE269)


CLOCK = ("-timecode", "01:00:00:00")


def with_notes(codec: bytes) -> bytes:
    """A video with a track of notes about each moment, made from a clock's, which has much the same shape."""
    entry = b"\x00\x00\x00\x01\x00\x00\x00$"  # one description, of 36 bytes
    noted = videos.video(more=CLOCK).replace(b"mhlrtmcd", b"mhlrmeta").replace(entry + b"tmcd", entry + codec)
    assert [(t.kind, t.codec) for t in mp4.read(noted).tracks][1] == ("meta", codec.decode())
    return noted


@pytest.mark.parametrize("codec", [b"gpmd", b"camm", b"djmd"], ids=["gopro", "google", "dji"])
def test_a_video_with_a_record_of_where_it_went_is_left_alone(smaller, codec):
    assert left_alone(smaller, with_notes(codec)) == "information"


@pytest.mark.parametrize("make", [lambda: with_notes(b"mebx"), lambda: videos.video(more=CLOCK)])
def test_an_iphones_notes_and_a_clock_do_not_keep_a_video_from_getting_smaller(smaller, make):
    assert [track.kind for track in mp4.read(smaller(make())).tracks] == ["vide"]


def test_a_video_with_something_unknown_in_it_is_left_alone(smaller):
    data = videos.with_box(videos.video(), (b"moov",), videos.box(b"what", b"?"))
    assert left_alone(smaller, data) == "information"


# What can't be made smaller for certain


def test_two_videos_in_one_file_are_left_alone(smaller):
    two = videos.changed(videos.video(), "-map", "0:v", "-map", "0:v", "-c", "copy")
    assert left_alone(smaller, two) == "several"


def test_a_video_with_two_languages_is_left_alone(smaller):
    data = videos.video(sound=PCM)
    two = videos.changed(data, "-map", "0:v", "-map", "0:a", "-map", "0:a", "-c", "copy")
    assert left_alone(smaller, two) == "several"


def test_a_360_degree_video_is_left_alone(smaller):
    round_one = _with_colors(videos.video(), videos.box(b"sv3d", b""))
    assert left_alone(smaller, round_one) == "format"


def test_another_kind_of_video_is_left_alone(smaller):
    assert left_alone(smaller, videos.video(kind="avi")) == "format"


def test_a_video_cut_off_partway_is_left_alone(smaller):
    data = videos.changed(videos.video(), "-c", "copy", "-movflags", "+faststart")
    assert left_alone(smaller, data[: len(data) * 2 // 3]) == "damaged"


def test_a_video_with_damaged_pictures_is_left_alone(smaller):
    data = bytearray(videos.video())
    middle = len(data) // 2
    data[middle : middle + 20_000] = bytes(20_000)
    assert left_alone(smaller, bytes(data)) == "damaged"


def stops_partway(command, start):
    """As if ffmpeg wrote only the start of the video, and said that all was well."""
    return start([*command[:-1], "-t", "0.2", command[-1]])


def loses_sound(command, start):
    return start([*command[:-1], "-af", "atrim=0:0.2", command[-1]])


def is_killed(command, start):
    process = start(command)
    process.kill()
    return process


@pytest.mark.parametrize("trouble", [stops_partway, loses_sound, is_killed])
def test_a_video_that_did_not_come_out_whole_is_refused(smaller, monkeypatch, trouble):
    data = cameras_sound()
    real = subprocess.Popen

    def popen(command, **how):
        if not command[-1].endswith("smaller"):  # only the run that makes the new video
            return real(command, **how)
        return trouble(command, lambda changed: real(changed, **how))

    monkeypatch.setattr(ffmpeg.subprocess, "Popen", popen)
    assert left_alone(smaller, data) == "damaged"


@pytest.mark.parametrize("seed", range(3))
def test_nonsense_in_the_description_never_crashes(smaller, seed):
    import random

    data, rng = bytearray(videos.video(sound=PCM)), random.Random(seed)
    moov = data.index(b"moov")
    for _ in range(40):
        broken = bytearray(data)
        for _ in range(4):
            broken[rng.randrange(moov + 4, len(data))] = rng.randrange(256)
        try:
            mp4.information(bytes(broken))
            mp4.read(bytes(broken))
        except mp4.Unreadable, mp4.Unknown:
            pass


# Stopping


class Stopped(Exception):
    pass


def test_stopping_ends_it_at_once(smaller):
    slow = videos.video("1920x1080", seconds=3, crf=20)

    def stop():
        raise Stopped()

    start = time.monotonic()
    with pytest.raises(Stopped):
        smaller(slow, quality="best", check=stop)
    assert time.monotonic() - start < 2


def test_a_video_is_left_alone_if_ffmpeg_cannot_be_run(smaller, monkeypatch):
    monkeypatch.setattr(imageio_ffmpeg, "get_ffmpeg_exe", lambda: "no-such-ffmpeg")
    assert left_alone(smaller, videos.video()) == "unchecked"


@pytest.mark.skipif(sys.platform == "win32", reason="there, ffmpeg has no window that Ctrl+C could reach")
def test_ctrl_c_reaches_only_the_app(smaller):
    """It goes to a whole group of programs. An ffmpeg that it stopped would make the video seem damaged."""
    groups = []
    real = subprocess.Popen

    def popen(command, **how):
        process = real(command, **how)
        groups.append(os.getpgid(process.pid))
        return process

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ffmpeg.subprocess, "Popen", popen)
        smaller(videos.video())
    assert groups and os.getpgrp() not in groups


def test_a_video_that_takes_too_long_is_left_alone(smaller, monkeypatch):
    monkeypatch.setattr(video, "MOST_SECONDS", 0)
    monkeypatch.setattr(ffmpeg, "LOOK_EVERY", 0.001)
    assert left_alone(smaller, videos.video("1280x960")) == "slow"
