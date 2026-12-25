"""Videos made smaller by the real ffmpeg, checked by reading what comes out."""

import os
import struct
import subprocess
import sys
import time
from itertools import combinations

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
    # A phone stores it on its side, and says to turn it. So it stays, because the phone's notes about places
    # in the picture, such as where faces are, go by how it's stored.
    turned = videos.changed(videos.video(more=QUARTERS), "-c", "copy", before=("-display_rotation", "90"))
    made = smaller(turned)
    assert videos.dimensions(made) == (320, 240)
    looks_the_same(turned, made)


# Red at the top left and white at the bottom right. The others are yellow and blue.
QUARTERS = (
    "-vf",
    "drawbox=0:0:iw/2:ih/2:red:fill,drawbox=iw/2:ih/2:iw/2:ih/2:white:fill",
)


def looks_the_same(before: bytes, after: bytes) -> None:
    was, now = videos.corners(before), videos.corners(after)
    assert (
        min(max(abs(a - b) for a, b in zip(one, two, strict=True)) for one, two in combinations(was, 2)) > 60
    )
    for each, other in zip(was, now, strict=True):
        assert other == pytest.approx(each, abs=15)  # strong colors fade a little at a smaller size


@pytest.mark.parametrize("which", [1, None], ids=["pictures", "movie"])
@pytest.mark.parametrize(
    ("turn", "becomes"),  # a, b, c, d, and the step across and down that brings it back into view
    [
        ((0, 1, -1, 0, 998, 0), (0, 1, -1, 0, 720, 0)),
        ((-1, 0, 0, -1, 1000, 998), (-1, 0, 0, -1, 722, 720)),
        ((0, -1, 1, 0, 0, 1000), (0, -1, 1, 0, 0, 722)),
        ((-1, 0, 0, 1, 1000, 0), (-1, 0, 0, 1, 722, 0)),  # as in a mirror, from a front camera
        ((1, 0, 0, -1, 0, 998), (1, 0, 0, -1, 0, 720)),
        ((0, 1, 1, 0, 0, 0), (0, 1, 1, 0, 0, 0)),
    ],
    ids=["quarter", "half", "three quarters", "mirrored", "upside down in a mirror", "mirrored on its side"],
)
def test_a_turned_or_mirrored_video_stays_so_at_its_new_size(smaller, which, turn, becomes):
    # 1000 x 998 becomes 722 x 720: the width is even, and nearest to the same shape.
    data = videos.turned(videos.video("1000x998", more=QUARTERS), which, *turn)
    made = smaller(data, "720p")
    assert videos.dimensions(made) == (722, 720)
    assert videos.turn(made, which) == becomes
    looks_the_same(data, made)


ODD = ("-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv444p")


@pytest.mark.parametrize("which", [1, None], ids=["pictures", "movie"])
@pytest.mark.parametrize(
    ("make", "shape"),
    [
        (lambda: videos.video(more=("-vf", QUARTERS[1] + ",setsar=4/3")), 240 * 3 / (320 * 4)),
        (lambda: videos.video("321x241", encoder=ODD, more=QUARTERS), 240 / 320),
    ],
    ids=["pixels not square", "odd size"],
)
def test_a_turned_video_keeps_its_shape(smaller, which, make, shape):
    data = videos.turned(make(), which, 0, 1, -1, 0, 240, 0)
    made = smaller(data)
    assert videos.shape(data) == pytest.approx(shape, abs=0.002)
    assert videos.shape(made) == pytest.approx(shape, abs=0.0001)
    looks_the_same(data, made)


def test_a_cover_picture_is_not_taken_for_the_video(smaller):
    # ffmpeg lists the tracks as it finds them, and this one is found first.
    cover = videos.ffmpeg(
        *("-f", "lavfi", "-i", "color=red:size=64x64", "-frames:v", "1", "-f", "image2pipe", "-c:v", "png"),
        *("-loglevel", "quiet", "-"),
    )
    picture = videos.box(b"covr", videos.box(b"data", struct.pack(">II", 14, 0) + cover))
    handler = videos.box(b"hdlr", bytes(8) + b"mdirappl" + bytes(9))
    said = videos.box(b"meta", bytes(4) + handler + videos.box(b"ilst", picture))
    data = videos.video(kind="mp4")
    inside = data.index(b"moov") + 4
    made = smaller(data[: inside - 8] + videos.box(b"moov", videos.box(b"udta", said) + data[inside:]))
    [now] = mp4.read(made).of("vide")
    assert (now.width, now.height, now.samples) == (320, 240, 10)
    assert said in made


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


def _with_colors(data: bytes, said: bytes, codec: bytes = b"avc1", before: bytes = b"avcC") -> bytes:
    """Put a box in the description of the pictures or the sound, making every box around it larger."""
    at = data.index(before, data.index(b"moov")) - 4
    grown = bytearray(data[:at] + said + data[at:])
    for kind in (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd", codec):
        size_at = data.rindex(kind, 0, at) - 4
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


def studio_sound() -> bytes:
    """With so many samples a second that only the longest form of description has room for the number."""
    return videos.video(seconds=1, sound=("-c:a", "pcm_s16le", "-ar", "96000", "-ac", "2"))


@pytest.mark.parametrize(
    ("make", "channels"),
    [(cameras_sound, 2), (old_cameras_sound, 1), (old_phones_sound, 1), (studio_sound, 2)],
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


def two_languages() -> bytes:
    """A second of sound in English, not compressed, and in French, small already."""
    return videos.changed(
        cameras_sound(),
        *("-map", "0:v", "-map", "0:a", "-map", "0:a", "-c", "copy", "-c:a:1", "aac", "-b:a:1", "64k"),
        *("-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=fra"),
    )


def test_each_sound_is_compressed_on_its_own_and_keeps_its_language(smaller):
    data = two_languages()
    made = smaller(data)
    first, second = mp4.read(made).of("soun")
    assert (first.codec, second.codec) == ("mp4a", "mp4a")
    assert first.rate < 150_000
    assert (second.size, second.samples) == [(t.size, t.samples) for t in mp4.read(data).of("soun")][1]
    assert videos.languages(made)[1:] == [0, 1]  # Apple's numbers for English and French


def test_a_longer_name_of_a_language_is_kept(smaller):
    said = videos.box(b"elng", bytes(4) + b"fr-CA\0")
    made = smaller(videos.with_box(videos.video(), (b"moov", b"trak", b"mdia"), said))
    assert made.count(said) == 1


@pytest.mark.parametrize("codec", [b"apac", b"ac-4"], ids=["iphone's spatial sound", "unknown to the app"])
def test_sound_that_the_app_does_not_know_is_copied_and_the_other_compressed(smaller, codec):
    # It has more channels, so ffmpeg would choose it if it weren't told which tracks to play at the end.
    data = videos.with_track(cameras_sound(), b"soun", codec)
    made = smaller(data)
    assert [track.codec for track in mp4.read(made).tracks] == ["avc1", "mp4a", codec.decode()]
    assert videos.carried(made) == videos.carried(data)


def sound_that_changes() -> bytes:
    """Its second half is of another kind, which ffmpeg would turn into noise."""
    return with_number(videos.with_track(videos.video(), b"soun", b"sowt"), b"stsd", 4, 2)


@pytest.mark.parametrize(
    "make", [lambda: videos.with_track(videos.video(), b"soun", b"ac-4"), sound_that_changes]
)
def test_a_video_whose_only_sound_the_app_does_not_know_still_gets_smaller(smaller, make):
    data = make()
    assert videos.carried(smaller(data)) == videos.carried(data)


def test_the_name_of_a_sound_is_kept(smaller):
    data = cameras_sound().replace(b"\x0cSoundHandler", b"\x0cEnglish talk")
    assert smaller(data).count(b"\x0cEnglish talk") == 1


# Its other tracks


@pytest.mark.parametrize(
    "how",
    [
        {},
        {"codec": b"mebx"},
        {"handler": b"wxyz", "codec": b"wxyz"},
        {"wide": True},
        {"samples": [b"12", b"34", b"56", b"78", b"90"]},
        {"spare": 5},
    ],
    ids=["gopro", "iphone", "unknown", "positions of 64 bits", "samples of one size", "room to spare"],
)
def test_a_track_that_is_not_pictures_or_sound_is_copied_byte_for_byte(smaller, how):
    data = videos.with_track(cameras_sound(), **how)
    samples = how.get("samples", videos.SAMPLES)
    said, pieces = videos.carried(data, samples=samples)
    assert b"".join(pieces) == b"".join(samples)
    made = smaller(data)
    assert videos.carried(made, samples=samples) == (said, pieces)
    assert videos.kinds(made).count(b"mdat") == 1  # GoPro's own reader finds nothing if there are two


def test_a_clock_is_kept(smaller):
    made = smaller(videos.video(more=("-timecode", "01:00:00:00")))
    assert [track.kind for track in mp4.read(made).tracks] == ["vide", "tmcd"]


def test_tracks_keep_their_order_numbers_links_and_flags(smaller):
    def link(kind: bytes, number: int) -> bytes:
        return videos.box(kind, struct.pack(">I", number))

    data = videos.with_box(cameras_sound(), (b"moov", b"trak"), videos.box(b"tref", link(b"cdsc", 7)))
    data = videos.with_header(data, 2, 8, ">I", 14)  # off, as a second language is
    data = videos.with_header(data, 2, 40, ">hhH", 0, 5, 100)  # its group, and how loud
    data = videos.with_track(data, first=True)
    data = videos.with_track(data, b"soun", b"apac", number=9, flags=14, links=link(b"fall", 2))
    assert videos.identities(smaller(data)) == [
        (7, 15, 0, 0, []),
        (1, 3, 0, 0, [videos.box(b"tref", link(b"cdsc", 7))]),
        (2, 14, 5, 100, []),
        (9, 14, 0, 0, [videos.box(b"tref", link(b"fall", 2))]),
    ]


COPY = ("-c", "copy", "-movie_timescale", "1000")


def starts_late() -> bytes:
    late = videos.changed(videos.video(sound=PCM), *COPY, "-copyts", before=("-itsoffset", "0.5"))
    return videos.with_track(late, edits=[(500, -1), (400, 0)])


def trimmed() -> bytes:
    """As a phone does it: all of it is there, but the first half second isn't played."""
    return videos.with_track(
        videos.changed(cameras_sound(), *COPY, before=("-ss", "0.52")), edits=[(480, 520)]
    )


@pytest.mark.parametrize(
    ("make", "times"),
    [(starts_late, [0.5 + n / 25 for n in range(10)]), (trimmed, [n / 25 for n in range(12)])],
)
def test_pictures_stay_in_step_with_the_tracks_that_are_copied(smaller, make, times):
    data = make()
    made = smaller(data)
    assert videos.times(data) == pytest.approx(times, abs=0.001)
    assert videos.times(made) == pytest.approx(times, abs=0.001)
    assert videos.carried(made) == videos.carried(data)


def test_a_trim_that_would_put_the_pictures_out_of_step_leaves_the_video_alone(smaller):
    # Two pictures a second, cut 1.3 seconds in. The one from 1.0 should show for 0.2 seconds more, but ffmpeg
    # would start with the one from 1.5, and every picture would come 0.2 seconds before its sound.
    slow = videos.video(seconds=4, more=("-r", "2"))
    assert left_alone(smaller, videos.changed(slow, *COPY, before=("-ss", "1.3"))) == "damaged"


def test_a_record_that_outlasts_the_video_does_not_make_it_longer(smaller):
    # As from a GoPro Karma, whose record of a 12-second video lasts 13.
    data = videos.with_header(videos.with_track(videos.video()), 7, 28, ">I", 2000)
    assert videos.clock(smaller(data)) == (1000, 400)


def test_a_movie_keeps_its_clock(smaller):
    # Its tracks say in these units when they start.
    assert videos.clock(smaller(videos.video(more=("-movie_timescale", "600")))) == (600, 240)


def with_number(data: bytes, box: bytes, at: int, *values: int) -> bytes:
    """A video with numbers changed in the last box of a kind, which is the added track's."""
    changed = bytearray(data)
    struct.pack_into(f">{len(values)}I", changed, data.rindex(box) + 4 + at, *values)
    return bytes(changed)


def tracks_that_share_their_data() -> bytes:
    # Each is smaller than the file, but together they are larger than it, and many could fill the memory.
    data = videos.video()
    for number in (7, 8):
        data = videos.with_track(data, number=number, samples=[b"12", b"34", b"56", b"78", b"90"])
        data = with_number(with_number(data, b"stco", 8, 0, 0, 0), b"stsz", 4, len(data) // 8)
    return data


def track(**how) -> bytes:
    return videos.with_track(videos.video(), **how)


def holding(*path: bytes) -> bytes:
    """A video with one more box, at this path. The path's first track is the pictures'."""
    return videos.with_box(videos.video(), path[:-1], videos.box(path[-1], b"something"))


MEDIA = (b"moov", b"trak", b"mdia")
WHAT = videos.box(b"what", b"something")
MAY_LOSE = {
    # Of a track to copy
    "data in another file": lambda: track().replace(b"url \0\0\0\1", b"url \0\0\0\0"),
    "data past the end": lambda: with_number(track(), b"stco", 8, 10**6),
    "samples left over": lambda: with_number(track(), b"stsz", 8, 4),
    "sizes in a rare form": lambda: track().replace(
        b"stsz\0\0\0\0\0\0\0\0\0\0\0\5", b"stz2" + bytes(7) + b"\x10\0\0\0\5"
    ),
    "more places": lambda: track(more=videos.box(b"saio", bytes(8))),
    "tracks that share their data": tracks_that_share_their_data,
    "two tracks of one number": lambda: track(number=1),
    # Of the pictures
    "places in its information": lambda: videos.with_box(
        videos.video(), (b"moov", b"trak"), videos.box(b"meta", videos.box(b"iloc", b""))
    ),
    "places in its user data": lambda: videos.with_box(
        videos.video(), (b"moov",), videos.box(b"udta", videos.box(b"meta", videos.box(b"iloc", b"")))
    ),
    "something in the pictures' description": lambda: _with_colors(videos.video(), WHAT),
    "something in a sound's description": lambda: _with_colors(cameras_sound(), WHAT, b"sowt", b"chan"),
    "played at twice the speed": lambda: with_number(videos.video(), b"elst", 16, 2 << 16),
    "something in its track": lambda: holding(b"moov", b"trak", b"what"),
    "something in its media": lambda: holding(*MEDIA, b"udta"),
    "something beside its table": lambda: holding(*MEDIA, b"minf", b"what"),
    "something in its table": lambda: holding(*MEDIA, b"minf", b"stbl", b"what"),
    # Of the whole video
    "something unknown": lambda: holding(b"moov", b"what"),
    "a shape cut out of it": lambda: holding(b"moov", b"clip"),
    "a dashboard camera's places": lambda: videos.video() + videos.box(b"mdat", bytes(4) + b"freeGPS "),
}


@pytest.mark.parametrize("make", MAY_LOSE.values(), ids=MAY_LOSE)
def test_a_video_that_may_lose_something_is_left_alone(smaller, make):
    assert left_alone(smaller, make()) == "information"


PLACE = videos.box(b"udta", videos.box(b"\xa9xyz", b"\x00\x12\x15\xc7+27.5916+086.5640/"))


@pytest.mark.parametrize(
    "what",
    [b"five!", b"stts\0\0\0\0\0\0\0\5\0\0\0\1\0\0\0d", b"+27.5916"],
    ids=["a track's data", "a track's times", "where it was filmed"],
)
def test_anything_copied_that_came_out_different_is_noticed(smaller, monkeypatch, what):
    real = mp4.with_everything

    def with_mistake(*arguments) -> bytes:
        made = real(*arguments)
        assert made.count(what) == 1
        return made.replace(what, what[:-1] + b"?")

    monkeypatch.setattr(mp4, "with_everything", with_mistake)
    assert left_alone(smaller, videos.with_box(track(), (b"moov",), PLACE)) == "information"


def test_a_new_video_that_does_not_play_to_the_end_is_refused(smaller, monkeypatch):
    # Only playing it shows this: it's as long as it should be, and begins well.
    real = mp4.with_everything

    def damaged(*arguments) -> bytes:
        made = real(*arguments)
        at = made.index(b"moov") * 7 // 8
        return made[:at] + bytes(2000) + made[at + 2000 :]

    monkeypatch.setattr(mp4, "with_everything", damaged)
    assert left_alone(smaller, videos.video(seconds=4)) == "damaged"


def test_data_that_was_cut_short_is_noticed(smaller, monkeypatch):
    # The check at the end mustn't go by what decided how much to copy, or it would be wrong in the same way.
    real = mp4._chunks
    monkeypatch.setattr(mp4, "_chunks", lambda *of: [(start, length - 1) for start, length in real(*of)])
    assert left_alone(smaller, videos.with_track(videos.video())) == "information"


# What it says about itself


def test_everything_the_video_says_about_itself_is_kept(smaller):
    lens = videos.box(b"meta", videos.box(b"hdlr", bytes(24)) + b"\x00\x00\x00\x0clens24mm")
    told = [
        ((b"moov",), PLACE),
        ((b"moov",), videos.box(b"free", b"the name of a program")),
        ((b"moov", b"trak"), lens),
        ((), videos.box(b"uuid", b"a camera's own notes, in its own way")),
        ((), videos.box(b"skip", b"the name of another")),
        ((), videos.box(b"wide", b"and of a third")),
        ((), videos.box(b"PICT", b"a preview")),
    ]
    data = videos.video(more=("-metadata", "creation_time=2019-07-24T08:25:40Z"))
    for path, said in told:
        data = videos.with_box(data, path, said)
    made = smaller(data)
    assert [made.count(said) for _, said in told] == [1] * len(told)
    assert "2019-07-24T08:25:40" in videos.described(made)


def test_empty_room_is_not_kept(smaller):
    # A phone leaves up to 400 KB of it.
    assert b"free" not in videos.kinds(smaller(videos.video() + videos.box(b"free", bytes(400_000))))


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


# What can't be made smaller for certain


def test_two_videos_in_one_file_are_left_alone(smaller):
    two = videos.changed(videos.video(), "-map", "0:v", "-map", "0:v", "-c", "copy")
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


def loses_a_second_sound(command, start):
    changed = [word if word != "copy" else "aac" for word in command[:-1]]
    return start([*changed, "-filter:a:1", "atrim=0:0.2", command[-1]])


def starts_at_once(command, start):
    return start([word for word in command if word != "-copyts"])


def is_killed(command, start):
    process = start(command)
    process.kill()
    return process


@pytest.mark.parametrize(
    ("trouble", "make"),
    [
        (stops_partway, cameras_sound),
        (loses_sound, cameras_sound),
        (loses_a_second_sound, two_languages),
        (
            starts_at_once,
            lambda: videos.changed(videos.video(), *COPY, "-copyts", before=("-itsoffset", "0.2")),
        ),
        (is_killed, cameras_sound),
    ],
)
def test_a_video_that_did_not_come_out_whole_or_in_step_is_refused(smaller, monkeypatch, trouble, make):
    data = make()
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

    data, rng = bytearray(videos.with_track(videos.video(sound=PCM))), random.Random(seed)
    moov = data.index(b"moov")
    for _ in range(40):
        broken = bytearray(data)
        for _ in range(4):
            broken[rng.randrange(moov + 4, len(data))] = rng.randrange(256)
        try:
            mp4.information(bytes(broken))
            mp4.read(bytes(broken))
            mp4.check_tracks(bytes(broken), [1, 2])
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
    data = videos.video()
    monkeypatch.setattr(imageio_ffmpeg, "get_ffmpeg_exe", lambda: "no-such-ffmpeg")
    assert left_alone(smaller, data) == "unchecked"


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


def test_time_that_the_computer_sleeps_does_not_count_as_too_long(smaller, monkeypatch):
    """On Windows, this clock goes on while the computer sleeps."""
    real, slept = time.monotonic, []
    monkeypatch.setattr(time, "monotonic", lambda: real() + sum(slept))
    monkeypatch.setattr(ffmpeg, "LOOK_EVERY", 0.001)
    assert smaller(videos.video("1280x960"), check=lambda: slept.append(8 * 3600))
    assert slept
