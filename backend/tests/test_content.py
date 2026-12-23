import base64
import io
import struct

import pytest
from PIL import Image

from gmail_attachment_cleaner import content
from gmail_attachment_cleaner.content import (
    PICTURE_START,
    decode,
    decode_exactly,
    embedded_preview,
    encoded_length,
    html_to_text,
    message_text,
    text_start,
    thumbnail,
)

from .pictures import jpeg, photo


def wrapped_base64(data: bytes) -> bytes:
    """Base64 as email stores it: lines of 76 characters."""
    encoded = base64.b64encode(data)
    return b"\r\n".join(encoded[i : i + 76] for i in range(0, len(encoded), 76)) + b"\r\n"


def test_start_of_base64_decodes_to_at_least_the_bytes_asked_for():
    data = bytes(range(256)) * 1000
    stored = wrapped_base64(data)
    start = stored[: encoded_length(PICTURE_START, "base64")]
    decoded = decode(start, "base64", complete=False)
    assert len(decoded) >= PICTURE_START
    assert data.startswith(decoded)


def test_base64_with_a_stray_last_character_still_decodes():
    assert decode(base64.b64encode(b"hello world") + b"Q", "base64") == b"hello world"


def test_base64_in_several_pieces_is_all_read():
    assert decode(b"SGVsbG8=\r\nUGF0Lg==\r\n", "base64") == b"HelloPat."
    # Two endings of "==" are the ones Python itself decodes wrongly without an error.
    assert decode(b"YQ==\r\nYg==\r\n", "base64") == b"ab"
    assert decode(b"SGVsbG8=\r\nUGF0Lg==\r\nSGVsb", "base64", complete=False) == b"HelloPat.Hel"


@pytest.mark.parametrize(
    ("stored", "encoding", "contents"),
    [
        (b"SGVs\r\nbG8=\r\n", "base64", b"Hello"),
        (b"SGVsbG8", "base64", b"Hello"),  # without its ending
        (b"YQ==\r\nYg==\r\nSGVs\r\nbG8h", "BASE64 ", b"abHello!"),  # in three pieces
        (b"", "base64", b""),
        (b"a=3Db =\r\nc= \t\r\nd=", "quoted-printable", b"a=b cd"),
        (b"begin 644 x", "8bit", b"begin 644 x"),
    ],
)
def test_what_is_stored_as_it_should_be_is_decoded_exactly(stored, encoding, contents):
    assert decode_exactly(stored, encoding) == contents


@pytest.mark.parametrize(
    ("stored", "encoding"),
    [
        (b"See attached:\r\n\r\nSGVsbG8=", "base64"),
        (b"SGVsbG8=\r\n____\r\nTo leave the list, write to Pat", "base64"),
        (b"SGVs\r\njunk mails\r\nbG8=", "base64"),  # without the space, it would be base64
        (b"SGVsSGVs\r\njunk\r\nbG8=", "base64"),
        (b"SGVs\r\njunkmail\r\nbG8=", "base64"),
        (b"SGVsbG8=\r\nRegards", "base64"),
        (b"SGVsbG8=Q", "base64"),
        (b"SGVsbG8==", "base64"),
        (b"SGVsbG=SGVs", "base64"),
        (b"SG-_", "base64"),
        (b"first =\rsecond\r\nthird", "quoted-printable"),
        (b"a==3Db", "quoted-printable"),
        (b"==\r\n41", "quoted-printable"),
        (b"begin 644 x\r\n#0V%T\r\n`\r\nend", "x-uuencode"),
    ],
)
def test_what_could_be_read_wrongly_is_not_decoded_exactly(stored, encoding):
    assert decode_exactly(stored, encoding) is None


def test_quoted_printable_cut_in_the_middle_of_a_code_is_decoded():
    assert decode(b"caf=C3=A9 au l=", "quoted-printable", complete=False) == "café au l".encode()
    assert decode(b"caf=C3=A", "quoted-printable", complete=False) == b"caf\xc3"


@pytest.mark.parametrize(
    ("data", "subtype", "charset", "encoding", "expected"),
    [
        (b"Hello  there,\r\n\r\nSee the photos.", "plain", "utf-8", "7bit", "Hello there, See the photos."),
        ("Grüße".encode("iso-8859-1"), "plain", "iso-8859-1", "8bit", "Grüße"),
        (b"R=C3=A9sum=C3=A9 attached", "plain", "utf-8", "quoted-printable", "Résumé attached"),
        (base64.b64encode("日本語のテキスト".encode()), "plain", "utf-8", "base64", "日本語のテキスト"),
        (b"Text", "plain", "x-unknown-charset", "7bit", "Text"),
        (
            b"<html><head><style>p{color:red}</style><title>T</title></head>"
            b"<body><p>Hi&nbsp;Pat,</p><script>alert(1)</script><div>Photos &amp; more</div></body></html>",
            "html",
            "utf-8",
            "7bit",
            "Hi Pat, Photos & more",
        ),
    ],
)
def test_start_of_the_text_is_plain_words_on_one_line(data, subtype, charset, encoding, expected):
    assert text_start(data, subtype, charset, encoding, complete=True) == expected


def test_start_of_the_text_is_cut_to_200_characters_without_a_broken_last_character():
    data = ("é" * 1500).encode()[:2047]  # the download ends half way through a character
    start = text_start(data, "plain", "utf-8", "8bit", complete=False)
    assert start == "é" * 200


def test_html_keeps_its_paragraphs_for_the_whole_message():
    assert html_to_text("<p>One</p><p>Two<br>Three</p>") == "One\n\nTwo\nThree"


def test_camera_preview_is_found_in_the_start_of_a_photo():
    picture = photo(orientation=6)
    found = embedded_preview(picture[:PICTURE_START])
    assert found is not None
    preview, orientation = found
    assert orientation == 6
    assert Image.open(io.BytesIO(preview)).size == (160, 120)


def test_photo_without_a_preview_has_none():
    assert embedded_preview(photo(preview=False)[:PICTURE_START]) is None
    assert embedded_preview(b"not a jpeg") is None


def test_thumbnail_of_a_preview_is_turned_the_right_way_up():
    preview, orientation = embedded_preview(photo(orientation=6))
    small = Image.open(io.BytesIO(thumbnail(preview, orientation)))
    assert small.size == (120, 160)  # turned a quarter


def test_thumbnail_of_a_whole_picture_fits_the_large_tile():
    small = Image.open(io.BytesIO(thumbnail(jpeg(1000, 500))))
    assert small.size == (384, 192)
    assert small.format == "JPEG"


def test_thumbnail_of_a_transparent_png_has_a_white_background():
    out = io.BytesIO()
    Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(out, "PNG")
    small = Image.open(io.BytesIO(thumbnail(out.getvalue())))
    assert small.getpixel((5, 5)) == (255, 255, 255)


def test_data_that_is_not_a_picture_has_no_thumbnail():
    assert thumbnail(b"%PDF-1.4") is None


@pytest.mark.parametrize(
    ("data", "charset", "text"),
    [
        (b"D\xe9j\xe0 vu", "us-ascii", "Déjà vu"),  # really Windows' character set
        (b"D\xe9j\xe0 vu", "", "Déjà vu"),
        ("Déjà vu 👋".encode(), "us-ascii", "Déjà vu 👋"),  # really UTF-8
        (
            "写真".encode() + b"\xff" + "です".encode(),
            "utf-8",
            "写真\ufffdです",
        ),  # one bad byte spoils no other
        ("Déjà".encode()[:-1], "utf-8", "Déj"),  # only the start was downloaded
    ],
)
def test_text_in_a_wrong_character_set_is_still_readable(data, charset, text):
    assert message_text(data, "plain", charset, "8bit") == text


def block(marker: int, contents: bytes) -> bytes:
    return b"\xff" + bytes([marker]) + struct.pack(">H", len(contents) + 2) + contents


XMP = b"http://ns.adobe.com/xap/1.0/\x00"


@pytest.mark.parametrize(
    ("blocks", "holds"),
    [
        (b"", set()),
        (block(0xE2, b"MPF\x00MM"), {"pictures"}),
        (block(0xE2, b"ICC_PROFILE\x00") + block(0xED, b"Photoshop 3.0\x00"), {"icc", "iptc"}),
        (block(0xE1, XMP + b'<x GCamera:MotionPhoto="1" GCamera:MotionPhotoVersion="1"/>'), {"xmp", "video"}),
        (block(0xE1, XMP + b'<x GCamera:MotionPhoto="0"/>'), {"xmp"}),
        (block(0xFE, b"hello"), {"comment"}),
    ],
)
def test_the_start_of_a_jpeg_says_what_it_is(blocks, holds):
    whole = jpeg(1600, 1200, grainy=True)
    found = content.look((whole[:2] + blocks + whole[2:])[:2000])
    assert (found.format, found.width, found.height, found.mode) == ("JPEG", 1600, 1200, "RGB")
    assert found.holds == holds


def test_a_jpeg_cut_off_before_its_size_is_still_a_jpeg():
    found = content.look(photo(800, 600)[:300])
    assert (found.format, found.width) == ("JPEG", None)


@pytest.mark.parametrize("format", ["PNG", "HEIF", "GIF"])
def test_other_pictures_are_what_they_contain(format):
    out = io.BytesIO()
    Image.new("RGB", (40, 30), "blue").save(out, format)
    found = content.look(out.getvalue())
    assert (found.format, found.width, found.height) == (format, 40, 30)


def test_something_that_is_no_picture_is_unknown():
    assert content.look(b"%PDF-1.4").format == "unknown"
