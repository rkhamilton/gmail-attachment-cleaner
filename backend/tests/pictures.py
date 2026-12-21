"""Test pictures, made the way phone cameras make them: a JPEG with a small preview in its EXIF data."""

import io
import struct

from PIL import Image


def jpeg(width: int, height: int, color=(200, 80, 40), quality: int = 90, grainy: bool = False) -> bytes:
    """A plain JPEG. `grainy` adds noise, so it is as big as a real photo of that size."""
    picture = Image.new("RGB", (width, height), color)
    if grainy:
        picture = Image.merge("RGB", [Image.effect_noise((width, height), 60)] * 3)
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=quality)
    return out.getvalue()


def exif_with_preview(preview: bytes, orientation: int = 1) -> bytes:
    """An APP1 EXIF segment holding the orientation and a preview, laid out as cameras do (little-endian)."""
    ifd0 = 8
    ifd0_size = 2 + 1 * 12 + 4
    ifd1 = ifd0 + ifd0_size
    ifd1_size = 2 + 2 * 12 + 4
    data_at = ifd1 + ifd1_size
    tiff = b"II*\x00" + struct.pack("<I", ifd0)
    tiff += (
        struct.pack("<H", 1) + struct.pack("<HHIHH", 0x0112, 3, 1, orientation, 0) + struct.pack("<I", ifd1)
    )
    tiff += struct.pack("<H", 2)
    tiff += struct.pack("<HHII", 0x0201, 4, 1, data_at) + struct.pack("<HHII", 0x0202, 4, 1, len(preview))
    tiff += struct.pack("<I", 0) + preview
    segment = b"Exif\x00\x00" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(segment) + 2) + segment


def photo(
    width: int = 4032, height: int = 3024, orientation: int = 1, preview: bool = True, grainy: bool = False
) -> bytes:
    """A camera photo: a big JPEG, with a 160×120 preview in its EXIF data unless `preview` is False."""
    picture = jpeg(width, height, grainy=grainy)
    if not preview:
        return picture
    small = jpeg(160, 120, color=(40, 120, 200))
    return picture[:2] + exif_with_preview(small, orientation) + picture[2:]
