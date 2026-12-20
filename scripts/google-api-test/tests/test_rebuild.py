import io
from email import message_from_bytes

import pytest
from PIL import Image

from rebuild import CannotRebuild, downsize_images, remove_attachments


def crlf(text):
    return text.replace("\n", "\r\n").encode("latin-1")


# Odd spacing, a folded line and an encoded word, to show that headers survive byte for byte.
HEADERS = """Received: by 10.0.0.1 with SMTP id abc;
        Sat, 14 Jul 2012 09:30:00 -0700 (PDT)
From:  Pat Example <pat@example.com>
To: me@example.com
Subject: =?UTF-8?Q?Caf=C3=A9?= photos from a very long
 weekend
Message-ID: <one@example.com>
MIME-Version: 1.0
"""

MIXED = crlf(HEADERS + """Content-Type: multipart/mixed; boundary="B"

--B
Content-Type: text/plain; charset=iso-8859-1
Content-Transfer-Encoding: 8bit

Caf\xe9 at noon.
--B
Content-Type: application/pdf; name="menu.pdf"
Content-Disposition: attachment; filename="menu.pdf"
Content-Transfer-Encoding: base64

QUJDRA==
--B--
""")

INLINE = crlf(HEADERS + """Content-Type: multipart/alternative; boundary="A"

--A
Content-Type: text/plain; charset=utf-8

Look
--A
Content-Type: multipart/related; boundary="R"

--R
Content-Type: text/html; charset=utf-8

<html><body><p>Look</p><img width=5 src="cid:pic1"><img src="https://example.com/x.png"></body></html>
--R
Content-Type: image/png; name="pic.png"
Content-ID: <pic1>
Content-Transfer-Encoding: base64

QUJDRA==
--R--
--A--
""")


def texts(raw, content_type):
    return [p.get_payload(decode=True).decode(p.get_content_charset())
            for p in message_from_bytes(raw).walk() if p.get_content_type() == content_type]


def with_image(data, content_type, name):
    import base64
    return crlf(HEADERS + f"""Content-Type: multipart/mixed; boundary="B"

--B
Content-Type: text/plain; charset=utf-8

Hi
--B
Content-Type: {content_type}; name="{name}"
Content-Disposition: attachment; filename="{name}"
Content-Transfer-Encoding: base64

{base64.encodebytes(data).decode()}--B--
""")


def picture(image_format, size=(2400, 1200), **options):
    out = io.BytesIO()
    Image.effect_noise(size, 80).convert("RGB").save(out, image_format, **options)
    return out.getvalue()


def only_image(raw):
    [part] = [p for p in message_from_bytes(raw).walk() if p.get_content_maintype() == "image"]
    return part


def test_headers_other_than_content_type_are_kept_byte_for_byte():
    built, _ = remove_attachments(MIXED)
    assert built.startswith(crlf(HEADERS))


def test_removing_drops_the_file_and_reports_its_decoded_size():
    built, changes = remove_attachments(MIXED)
    assert b"QUJDRA" not in built
    assert [(c.name, c.before) for c in changes] == [("menu.pdf", 4)]


def test_removing_keeps_accented_text_and_adds_the_note():
    [text] = texts(remove_attachments(MIXED)[0], "text/plain")
    assert text.startswith("Café at noon.")
    assert "menu.pdf (1 KB)" in text


def test_note_is_added_to_both_the_plain_and_html_versions():
    built, _ = remove_attachments(INLINE)
    assert "pic.png" in texts(built, "text/plain")[0]
    assert "Attachments removed:" in texts(built, "text/html")[0]


def test_removed_inline_picture_is_replaced_but_web_picture_stays():
    [markup] = texts(remove_attachments(INLINE)[0], "text/html")
    assert "cid:pic1" not in markup
    assert "<p>Look</p>[Picture removed: pic.png]<img src=\"https://example.com/x.png\">" in markup


def test_message_that_is_only_an_attachment_becomes_a_note():
    raw = crlf(HEADERS + 'Content-Type: application/pdf; name="a.pdf"\nContent-Transfer-Encoding: base64\n\nQUJDRA==\n')
    built, _ = remove_attachments(raw)
    assert "a.pdf" in texts(built, "text/plain")[0]
    assert b"application/pdf" not in built


def test_message_without_attachments_is_unchanged():
    raw = crlf(HEADERS + "Content-Type: text/plain\n\nHello\n")
    assert remove_attachments(raw) == (raw, [])


def test_signed_message_is_refused():
    raw = crlf(HEADERS + 'Content-Type: multipart/signed; boundary="S"\n\n--S\nContent-Type: text/plain\n\nHi\n--S--\n')
    with pytest.raises(CannotRebuild):
        remove_attachments(raw)


def test_large_photo_is_resized_to_the_limit_with_its_shape_kept():
    built, _ = downsize_images(with_image(picture("JPEG", quality=95), "image/jpeg", "a.jpg"))
    image = Image.open(io.BytesIO(only_image(built).get_payload(decode=True)))
    assert image.size == (1600, 800)


def test_sideways_photo_is_stored_upright():
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees to view
    built, _ = downsize_images(with_image(picture("JPEG", quality=95, exif=exif), "image/jpeg", "a.jpg"))
    image = Image.open(io.BytesIO(only_image(built).get_payload(decode=True)))
    assert image.size == (800, 1600)
    assert image.getexif().get(0x0112, 1) == 1


def test_heic_photo_becomes_a_jpeg_with_a_matching_name():
    built, _ = downsize_images(with_image(picture("HEIF", quality=95), "image/heic", "IMG_1.HEIC"))
    part = only_image(built)
    assert (part.get_content_type(), part.get_filename()) == ("image/jpeg", "IMG_1.jpg")


def test_iphone_photo_with_a_hidden_second_image_is_downsized():
    out = io.BytesIO()
    main, hidden = Image.effect_noise((2400, 1200), 80).convert("RGB"), Image.new("RGB", (600, 300))
    main.save(out, "MPO", save_all=True, append_images=[hidden], quality=95)
    built, _ = downsize_images(with_image(out.getvalue(), "image/jpeg", "IMG_1.jpeg"))
    image = Image.open(io.BytesIO(only_image(built).get_payload(decode=True)))
    assert (image.format, image.size) == ("JPEG", (1600, 800))


def test_animated_gif_is_left_alone():
    out = io.BytesIO()
    frames = [Image.effect_noise((2400, 1200), 80).convert("P") for _ in range(2)]
    frames[0].save(out, "GIF", save_all=True, append_images=frames[1:])
    raw = with_image(out.getvalue(), "image/gif", "a.gif")
    assert downsize_images(raw) == (raw, [])


def test_picture_that_would_not_shrink_is_left_alone():
    raw = with_image(picture("JPEG", size=(40, 20), quality=10, optimize=True), "image/jpeg", "small.jpg")
    assert downsize_images(raw) == (raw, [])
