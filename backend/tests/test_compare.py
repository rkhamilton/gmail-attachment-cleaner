"""A copy that lost something is noticed, whatever mistake made it so."""

from base64 import b64encode
from dataclasses import replace

import pytest

from gmail_attachment_cleaner.compare import lost
from gmail_attachment_cleaner.rebuild import Smaller, split, with_smaller, without_attachments

from .emails import HEADERS, INLINE, MIXED, PDF, as_imap, crlf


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
    outline, parts = as_imap(MIXED)
    built = without_attachments(outline, parts, "abc")
    assert lost(outline, parts, built) is None
    assert lost(outline, parts, changed(built, old, new)) == what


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
    outline, parts = as_imap(MIXED)
    built = without_attachments(outline, parts, "abc")
    header, _, _ = built.raw.partition(b"base64\r\n\r\n")
    wrong = header + b"base64\r\n\r\n" + b64encode(words) + b"\r\n--B--\r\n"
    assert lost(outline, parts, replace(built, raw=wrong)) == "text"


def test_missing_words_in_html_are_noticed():
    outline, parts = as_imap(INLINE)
    built = without_attachments(outline, parts, "abc")
    assert lost(outline, parts, built) is None
    # As if the original had said more than the copy was made from.
    [text] = [section for section in parts if section.part == "2.1"]
    parts[text] = parts[text].replace(b"<p>Look</p>", b"<p>Look</p><p>Both ways</p>")
    assert lost(outline, parts, built) == "text"


def test_a_file_that_was_to_stay_or_became_another_size_is_noticed():
    photo = PDF.replace("application/pdf", "image/jpeg").replace("menu.pdf", "dog.jpg")
    top = 'Content-Type: multipart/mixed; boundary="B"\n\n'
    raw = crlf(HEADERS + f"{top}--B\nContent-Type: text/plain\n\nHi\n--B\n{photo}--B\n{PDF}--B--\n")
    outline, parts = as_imap(raw)[0], split(raw)
    built = with_smaller(outline, parts, {"2": Smaller(b"a smaller dog", 9000)}, "abc")
    assert lost(outline, parts, built) is None
    assert lost(outline, parts, changed(built, b"QUJDRA==", b"QUJDRQ==")) == "file"
    assert lost(outline, parts, changed(built, b64encode(b"a smaller dog"), b64encode(b"a dog"))) == "file"
