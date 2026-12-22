"""Making photos smaller. Each test looks at the file that comes out, read back by Pillow or by block."""

import io
import struct
import time

import pillow_heif
import pytest
from PIL import Image, ImageCms

from gmail_attachment_cleaner.content import segments
from gmail_attachment_cleaner.shrink import LeftAlone, shrink

from .pictures import jpeg

WIDTH, HEIGHT = 1600, 1200  # made 1155 × 866 at one megapixel
XMP_START, MORE_XMP = b"http://ns.adobe.com/xap/1.0/\x00", b"http://ns.adobe.com/xmp/extension/\x00"
PHOTO = jpeg(WIDTH, HEIGHT, quality=95, grainy=True)
MAKER_NOTE = bytes(range(256)) * 4  # a camera maker's own data, which no library understands


def exif(orientation: int = 6) -> bytes:
    made = Image.Exif()
    made[0x010F] = "Canon"
    made[0x0112] = orientation
    made.get_ifd(0x8769).update(
        {0xA002: WIDTH, 0xA003: HEIGHT, 0x9003: "2019:07:14 10:11:12", 0x927C: MAKER_NOTE}
    )
    made.get_ifd(0x8825).update({1: "N", 2: (51.0, 30.0, 26.5)})
    return made.tobytes()


def xmp(attributes: str = "", inside: str = "") -> bytes:
    return (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:exif="http://ns.adobe.com/exif/1.0/"'
        ' xmlns:GCamera="http://ns.google.com/photos/1.0/camera/"'
        ' xmlns:Container="http://ns.google.com/photos/1.0/container/"'
        f' xmp:Rating="5"{attributes}>{inside}</rdf:Description></rdf:RDF></x:xmpmeta>'
    ).encode()


def with_blocks(picture: bytes, *blocks: tuple[int, bytes]) -> bytes:
    added = b"".join(b"\xff" + bytes([m]) + struct.pack(">H", len(data) + 2) + data for m, data in blocks)
    return picture[:2] + added + picture[2:]


def read(data: bytes) -> Image.Image:
    picture = Image.open(io.BytesIO(data))
    picture.load()
    return picture


def heic(picture: Image.Image | None = None, **saving) -> bytes:
    out = io.BytesIO()
    (picture or read(PHOTO)).save(out, "HEIF", quality=95, **saving)
    return out.getvalue()


def test_a_photo_comes_out_at_the_megapixels_chosen_and_the_same_shape():
    made = read(shrink(PHOTO, 1, 80))
    assert (made.format, made.size) == ("JPEG", (1155, 866))


def test_a_photo_with_fewer_megapixels_than_chosen_keeps_its_size():
    assert read(shrink(PHOTO, 4, 60)).size == (WIDTH, HEIGHT)


def test_a_photo_that_would_hardly_get_smaller_is_left_alone():
    with pytest.raises(LeftAlone) as left:
        shrink(jpeg(1000, 800, quality=80, grainy=True), 2, 80)
    assert left.value.why == "small"


def test_blocks_about_the_photo_are_copied_byte_for_byte():
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    kept = [
        (0xE1, MORE_XMP + b"0" * 32 + struct.pack(">II", 5, 0) + b"<a/>\n"),
        (0xE2, b"ICC_PROFILE\x00\x01\x01" + icc),
        (0xED, b"Photoshop 3.0\x008BIM\x04\x04\x00\x00\x00\x00\x00\x00"),
        (0xEC, b"OLYMPUS OPTICAL CO.,LTD.\x00[picture info]\r\nTimeDate=909698819"),  # from before EXIF
        (0xFE, b"Beach \xff at noon"),
    ]
    about_the_old_file = [(0xEA, b"AROT\x00\x00"), (0xEE, b"Adobe\x00d\x00\x00\x00\x00\x01")]
    made = list(segments(shrink(with_blocks(PHOTO, *kept, *about_the_old_file), 1, 80)))
    assert [block for block in made if block in kept] == kept
    assert not [block for block in made if block in about_the_old_file]


def test_exif_changes_only_in_the_picture_size():
    made = shrink(with_blocks(PHOTO, (0xE1, exif())), 1, 80)
    [block] = [data for marker, data in segments(made) if marker == 0xE1]
    was = exif()
    assert len(block) == len(was)
    changed = Image.Exif()
    changed.load(block)
    camera = changed.get_ifd(0x8769)
    assert (camera[0xA002], camera[0xA003]) == (1155, 866)
    # Two numbers of at most four bytes each.
    assert sum(a != b for a, b in zip(block, was, strict=True)) <= 8
    assert camera[0x927C] == MAKER_NOTE


def test_a_photo_keeps_its_orientation_and_is_not_turned():
    made = read(shrink(with_blocks(PHOTO, (0xE1, exif(orientation=6))), 1, 80))
    assert (made.getexif()[0x0112], made.size) == (6, (1155, 866))


def test_padding_before_a_block_loses_no_information():
    photo = with_blocks(PHOTO, (0xE1, exif(orientation=6)))
    assert read(shrink(photo[:2] + b"\xff\xff" + photo[2:], 1, 80)).getexif()[0x0112] == 6


def test_a_damaged_or_hostile_photo_never_holds_up_the_app():
    # The camera's settings said to be where the first directory is: each would lead to the other forever.
    loop = b"Exif\x00\x00II*\x00" + struct.pack("<IHHHII", 8, 1, 0x8769, 4, 1, 8) + bytes(4)
    spaces = XMP_START + xmp(" " * 60_000)  # took 8 seconds
    began = time.monotonic()
    shrink(with_blocks(PHOTO, (0xE1, loop), (0xE1, spaces)), 1, 80)
    assert time.monotonic() - began < 3


def test_xmp_gives_the_new_size_and_keeps_the_rest():
    was = xmp(' exif:PixelXDimension="1600" exif:PixelYDimension="1200"')
    made = shrink(with_blocks(PHOTO, (0xE1, XMP_START + was)), 1, 80)
    assert (0xE1, XMP_START + xmp(' exif:PixelXDimension="1155" exif:PixelYDimension="866"')) in segments(
        made
    )


def test_a_motion_photo_becomes_a_still_that_no_longer_claims_a_video():
    directory = "<Container:Directory><rdf:Seq><rdf:li>video</rdf:li></rdf:Seq></Container:Directory>"
    was = xmp(' GCamera:MotionPhoto="1" GCamera:MicroVideoOffset="4000"', directory)
    made = shrink(with_blocks(PHOTO, (0xE1, XMP_START + was)) + b"\x00\x00\x00\x18ftypmp42" * 100, 1, 80)
    assert (0xE1, XMP_START + xmp()) in segments(made)
    assert b"ftypmp42" not in made


def two_in_one(kind: bytes) -> bytes:
    out = io.BytesIO()
    second = Image.new("L", (400, 300))
    read(PHOTO).save(out, "MPO", save_all=True, append_images=[second], quality=95)
    data = out.getvalue()
    index = data.index(b"MPF\x00")
    at = data.rindex(struct.pack("<L", 0x030000), index, index + 70)  # what the first picture is
    return data[:at] + kind + data[at + 4 :]


def test_a_hidden_second_picture_is_dropped():
    made = shrink(two_in_one(struct.pack("<L", 0x030000)), 1, 80)
    assert read(made).format == "JPEG"
    assert not [data for _, data in segments(made) if data.startswith(b"MPF\x00")]


def test_a_heic_photo_becomes_a_jpeg_with_its_information():
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    made = shrink(heic(exif=exif(orientation=1), xmp=xmp(), icc_profile=icc), 1, 80)
    picture = read(made)
    assert (picture.format, picture.size, picture.info["icc_profile"]) == ("JPEG", (1155, 866), icc)
    assert picture.getexif()[0x010F] == "Canon"
    assert picture.getexif().get_ifd(0x8769)[0x927C] == MAKER_NOTE
    assert picture.getexif().get_ifd(0x8769)[0xA002] == 1155
    assert (0xE1, XMP_START + xmp()) in segments(made)


def test_a_turned_heic_photo_is_upright_and_says_so():
    made = read(shrink(heic(exif=exif(orientation=6)), 1, 80))  # taller than wide once upright
    assert (made.size, made.getexif()[0x0112]) == ((866, 1155), 1)


def cmyk() -> bytes:
    out = io.BytesIO()
    read(PHOTO).convert("CMYK").save(out, "JPEG", quality=95)
    return out.getvalue()


def several_heic() -> bytes:
    file = pillow_heif.from_pillow(read(PHOTO))
    file.add_from_pillow(read(PHOTO).rotate(180))
    out = io.BytesIO()
    file.save(out)
    return out.getvalue()


def heic_saying_something_else() -> bytes:
    file = pillow_heif.from_pillow(read(PHOTO))
    file.info["metadata"] = [{"type": "iptc", "content_type": "", "data": b"Beach at noon"}]
    out = io.BytesIO()
    file.save(out, quality=95)
    return out.getvalue()


def png() -> bytes:
    out = io.BytesIO()
    read(PHOTO).save(out, "PNG")
    return out.getvalue()


@pytest.mark.parametrize(
    ("make", "why"),
    [
        (cmyk, "colors"),
        (lambda: heic(read(PHOTO).convert("RGBA")), "colors"),
        (several_heic, "several"),
        (lambda: two_in_one(struct.pack("<L", 0x020001)), "several"),  # a panorama
        (png, "format"),
        (lambda: PHOTO[: len(PHOTO) // 2], "damaged"),
        (lambda: heic()[:20_000], "damaged"),
        (lambda: b"\xff\xd8 not really", "damaged"),
        (lambda: b"", "format"),
        (lambda: with_blocks(PHOTO, (0xE1, b"Exif\x00\x00MM\x00*\xff\xff\xff\xff")), "information"),
        (lambda: heic(xmp=xmp(" " * 70_000)), "information"),  # more than a block of a JPEG holds
        (heic_saying_something_else, "information"),
    ],
    ids=[
        *("cmyk", "alpha", "several", "panorama", "png", "cut", "cut-heic", "broken", "empty", "bad-exif"),
        *("long-xmp", "other-information"),
    ],
)
def test_what_cannot_be_shrunk_reliably_is_left_alone(make, why):
    with pytest.raises(LeftAlone) as left:
        shrink(make(), 1, 80)
    assert left.value.why == why
