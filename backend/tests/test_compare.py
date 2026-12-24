"""A copy that lost something is noticed, whatever mistake made it so."""

from base64 import b64encode
from dataclasses import replace

import pytest

from gmail_attachment_cleaner.compare import lost
from gmail_attachment_cleaner.imap import Section
from gmail_attachment_cleaner.rebuild import Smaller, with_smaller, without_attachments

from .emails import HEADERS, INLINE, MIXED, PDF, as_imap, crlf, whole


def changed(built, old: bytes, new: bytes):
    assert old in built.raw
    return replace(built, raw=built.raw.replace(old, new, 1))


@pytest.mark.parametrize(
    ("old", "new", "what"),
    [
        (b"From:  Pat", b"From: Pat", "header"),
        (b"Message-ID: <one@example.com>\r\n", b"", "header"),
        (b"charset=iso-8859-1", b"charset=utf-8", "text"),
        (b"text/plain", b"text/html", "text"),
        (b"--B--", b"--B\r\n\r\n\r\n--B\r\n\r\n\r\n--B--", "parts"),
    ],
)
def test_a_change_to_the_email_around_the_text_is_noticed(old, new, what):
    email = as_imap(MIXED)
    built = without_attachments(email, "abc")
    assert lost(email, built) is None
    assert lost(email, changed(built, old, new)) == what


@pytest.mark.parametrize(
    "words",
    [
        b"Caf\xe9 at noon",  # the end is missing
        b"Caf\xc3\xa9 at noon.\r\n\r\n[Attachments removed:\r\nmenu.pdf (1 KB)]\r\n",
        b"[Attachments removed:\r\nmenu.pdf (1 KB)]\r\n",
        b"Caf\xe9 at noon. Bring money.",
    ],
)
def test_text_that_says_something_else_is_noticed(words):
    email = as_imap(MIXED)
    built = without_attachments(email, "abc")
    header, _, _ = built.raw.partition(b"base64\r\n\r\n")
    wrong = header + b"base64\r\n\r\n" + b64encode(words) + b"\r\n--B--\r\n"
    assert lost(email, replace(built, raw=wrong)) == "text"


@pytest.mark.parametrize("gone", [b"; format=flowed", b"X-Odd: 1\r\n"])
def test_a_line_or_detail_missing_from_the_header_of_the_text_is_noticed(gone):
    text = b"Content-Type: text/plain; format=flowed; charset=iso-8859-1\r\nX-Odd: 1"
    email = as_imap(MIXED.replace(b"Content-Type: text/plain; charset=iso-8859-1", text))
    built = without_attachments(email, "abc")
    assert lost(email, built) is None
    assert lost(email, changed(built, gone, b"")) == "text"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"Content-ID: <dog@x>\r\n", b""),
        (b'; x-unix-mode="0644"', b""),
        (b"Content-Disposition: inline", b"Content-Disposition: attachment"),
    ],
)
def test_a_line_or_detail_missing_from_the_header_of_a_smaller_photo_is_noticed(old, new):
    photo = """Content-Type: image/heic; name="dog.heic"; x-unix-mode=0644
Content-ID: <dog@x>
Content-Disposition: inline; filename="dog.heic"
Content-Transfer-Encoding: base64

QUJDRA==
"""
    email = whole(MIXED.replace(crlf(PDF), crlf(photo)))
    built = with_smaller(email, {"2": Smaller(b"a smaller dog", 9000)}, "abc")
    assert lost(email, built) is None
    assert lost(email, changed(built, old, new)) == "file"


def test_missing_words_in_html_are_noticed():
    email = as_imap(INLINE)
    built = without_attachments(email, "abc")
    assert lost(email, built) is None
    # As if the original had said more than the copy was made from.
    more = email.body("2.1").replace(b"<p>Look</p>", b"<p>Look</p><p>Both ways</p>")
    email.parts[Section("2.1")] = more
    assert lost(email, built) == "text"


def test_a_file_that_was_to_stay_or_became_another_size_is_noticed():
    photo = PDF.replace("application/pdf", "image/jpeg").replace("menu.pdf", "dog.jpg")
    top = 'Content-Type: multipart/mixed; boundary="B"\n\n'
    raw = crlf(HEADERS + f"{top}--B\nContent-Type: text/plain\n\nHi\n--B\n{photo}--B\n{PDF}--B--\n")
    email = whole(raw)
    built = with_smaller(email, {"2": Smaller(b"a smaller dog", 9000)}, "abc")
    assert lost(email, built) is None
    assert lost(email, changed(built, b"QUJDRA==", b"QUJDRQ==")) == "file"
    assert lost(email, changed(built, b64encode(b"a smaller dog"), b64encode(b"a dog"))) == "file"
