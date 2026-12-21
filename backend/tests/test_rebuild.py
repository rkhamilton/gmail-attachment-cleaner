from base64 import b64encode
from email import message_from_bytes

import pytest

from gmail_attachment_cleaner.imap import Section
from gmail_attachment_cleaner.rebuild import CannotRebuild, sections, without_attachments

from .emails import HEADERS, INLINE, MIXED, PDF, as_imap, crlf


def clean(raw: bytes):
    outline, parts = as_imap(raw)
    wanted = {section: parts[section] for section in sections(outline) if section in parts}
    return without_attachments(outline, wanted, "abc")


def texts(raw: bytes, content_type: str) -> list[str]:
    return [
        p.get_payload(decode=True).decode(p.get_content_charset("ascii"))
        for p in message_from_bytes(raw).walk()
        if p.get_content_type() == content_type
    ]


def shape(raw: bytes) -> list[str]:
    return [p.get_content_type() for p in message_from_bytes(raw).walk()]


def in_mixed(text_part: str, files: str = PDF) -> bytes:
    top = 'Content-Type: multipart/mixed; boundary="B"\n\n'
    return crlf(HEADERS + f"{top}--B\n{text_part}\n--B\n{files}--B--\n")


def test_only_what_is_kept_is_asked_for():
    outline, _ = as_imap(INLINE)
    assert [s.part for s in sections(outline)] == ["HEADER", "2.MIME", "1.MIME", "1", "2.1.MIME", "2.1"]
    assert [a.part for a in outline.attachments] == ["2.2"]


def test_the_header_is_kept_byte_for_byte_and_marked():
    built = clean(MIXED).raw
    header = MIXED.partition(b"\r\n\r\n")[0]
    assert built.startswith(header + b"\r\nX-Gmail-Attachment-Cleaner: abc\r\n\r\n--B\r\n")


def test_the_file_is_dropped_and_the_note_names_it():
    built = clean(MIXED)
    assert shape(built.raw) == ["multipart/mixed", "text/plain"]
    [text] = texts(built.raw, "text/plain")
    assert text.startswith("Café at noon.")
    assert "[Attachments removed:\r\nmenu.pdf (1 KB)]" in text
    assert [r.name for r in built.removed] == ["menu.pdf"]
    assert built.text == "Café at noon.\n\n[Attachments removed:\nmenu.pdf (1 KB)]"


def test_the_note_goes_in_every_version_of_the_text():
    built = clean(INLINE).raw
    assert shape(built) == ["multipart/alternative", "text/plain", "multipart/related", "text/html"]
    assert "pic.png" in texts(built, "text/plain")[0]
    [markup] = texts(built, "text/html")
    assert markup.count("Attachments removed:") == 1
    assert markup.endswith("</div></body></html>")


def test_a_removed_picture_leaves_its_name_but_a_web_picture_stays():
    [markup] = texts(clean(INLINE).raw, "text/html")
    assert '<p>Look</p>[Picture removed: pic.png]<img src="https://example.com/x.png">' in markup


def test_the_note_goes_once_in_each_version_when_files_sit_between_the_text():
    # As Apple Mail does: the rich version is text, a file, then more text.
    raw = crlf(
        HEADERS
        + f"""Content-Type: multipart/alternative; boundary="A"

--A
Content-Type: text/plain; charset=utf-8

One, two
--A
Content-Type: multipart/mixed; boundary="M"

--M
Content-Type: text/html; charset=utf-8

<p>One</p>
--M
{PDF}--M
Content-Type: text/html; charset=utf-8

<p>Two</p>
--M--

--A--
"""
    )
    built = clean(raw).raw
    first, second = texts(built, "text/html")
    assert first == "<p>One</p>"
    assert "Attachments removed" in second
    assert "Attachments removed" in texts(built, "text/plain")[0]


def test_parts_the_note_does_not_touch_stay_byte_for_byte():
    footer = "Content-Type: text/plain; charset=utf-8\n\nSent from a list\n"
    about = 'Content-Type: text/plain;\n\tcharset="Windows-1252"\nX-Odd:   yes\n'
    odd = about + "Content-Transfer-Encoding: quoted-printable\n\nCaf=E9 =\nsoft"
    built = clean(in_mixed(odd, f"{PDF}--B\n{footer}")).raw
    assert crlf(f"--B\n{odd}\n--B\n") in built


@pytest.mark.parametrize(
    ("charset", "body"),
    [
        ("no-such-charset", b"Caf\xe9"),
        ("utf-8", b"Caf\xe9 isn't valid here"),
        ("", b"\x80\x81 raw bytes"),
    ],
)
def test_text_in_a_wrong_character_set_keeps_its_bytes(charset, body):
    about = f"Content-Type: text/plain{f'; charset={charset}' if charset else ''}"
    raw = in_mixed(about + "\nContent-Transfer-Encoding: 8bit\n\n@@").replace(b"@@", body)
    [part] = [p for p in message_from_bytes(clean(raw).raw).walk() if not p.is_multipart()]
    assert part.get_payload(decode=True).startswith(body + b"\r\n\r\n[Attachments removed:")
    assert (part.get_param("charset") or "") == charset


def test_a_name_the_text_cannot_spell_changes_its_character_set():
    raw = in_mixed("Content-Type: text/plain; charset=us-ascii\n\nHi")
    outline, parts = as_imap(raw)
    outline.attachments[0].name = "日本.pdf"
    [text] = texts(without_attachments(outline, parts, "abc").raw, "text/plain")
    assert "日本.pdf" in text and text.startswith("Hi")


def test_html_in_an_old_character_set_can_name_any_file():
    raw = in_mixed("Content-Type: text/html; charset=iso-8859-1\n\n<p>Caf\xe9</p>")
    outline, parts = as_imap(raw)
    outline.attachments[0].name = "<日本>.pdf"
    [markup] = texts(without_attachments(outline, parts, "abc").raw, "text/html")
    assert markup.startswith("<p>Café</p>")
    assert "&lt;&#26085;&#26412;&gt;.pdf" in markup


def test_an_email_that_is_only_a_file_becomes_the_note():
    raw = crlf(HEADERS + PDF)
    built = clean(raw)
    assert shape(built.raw) == ["text/plain"]
    assert built.text == "[Attachments removed:\nmenu.pdf (1 KB)]"
    assert built.raw.startswith(crlf(HEADERS))
    assert message_from_bytes(built.raw).get_filename() is None


def test_an_email_of_files_without_text_becomes_the_note():
    raw = crlf(HEADERS + f'Content-Type: multipart/mixed; boundary="B"\n\n--B\n{PDF}--B\n{PDF}--B--\n')
    assert shape(clean(raw).raw) == ["text/plain"]


def test_a_calendar_invitation_is_kept_and_the_note_added_beside_it():
    raw = in_mixed("Content-Type: text/calendar; charset=utf-8; method=REQUEST\n\nBEGIN:VCALENDAR")
    built = clean(raw).raw
    assert shape(built) == ["multipart/mixed", "text/calendar", "text/plain"]
    assert b"BEGIN:VCALENDAR\r\n--B\r\n" in built


def test_a_forwarded_email_is_removed_whole():
    forwarded = "Content-Type: message/rfc822\n\nSubject: Inner\n\nInner text\n"
    raw = in_mixed("Content-Type: text/plain\n\nSee below", forwarded)
    built = clean(raw).raw
    assert shape(built) == ["multipart/mixed", "text/plain"]
    assert b"Inner text" not in built


@pytest.mark.parametrize("group", ["signed", "encrypted"])
def test_signed_and_encrypted_emails_are_refused(group):
    raw = MIXED.replace(b"multipart/mixed", f"multipart/{group}".encode())
    with pytest.raises(CannotRebuild) as refused:
        clean(raw)
    assert refused.value.reason == "signed"


def test_an_email_with_a_signature_file_is_refused():
    with pytest.raises(CannotRebuild):
        clean(MIXED.replace(b"application/pdf", b"application/pkcs7-signature"))


def test_nothing_is_built_from_missing_parts():
    outline, parts = as_imap(MIXED)
    del parts[Section("1")]
    with pytest.raises(CannotRebuild) as refused:
        without_attachments(outline, parts, "abc")
    assert refused.value.reason == "unreadable"


def test_the_same_email_always_gives_the_same_copy():
    assert clean(INLINE) == clean(INLINE)


ONE, TWO = b64encode(b"Dear Pat,\r\nhello").decode(), b64encode(b"See you on Sunday.").decode()


@pytest.mark.parametrize(
    ("encoding", "stored", "whole"),
    [
        ("base64", ONE, True),
        ("base64", f"{ONE}\n{TWO}", False),  # two encoded pieces, each with its own ending
        ("base64", f"{ONE}\n-- \nA mailing list's footer", False),
        ("base64", ONE.rstrip("="), False),
        ("x-uuencode", "begin 644 x\n#2&5L\n`\nend", False),
        ("quoted-printable", "Dear Pat,=20\nCaf=E9 =ZZ=\n soft", True),
        ("8bit", "Dear Pat, caf\xe9", True),
        ("", "Dear Pat", True),
    ],
)
def test_the_text_is_never_lost_however_it_is_encoded(encoding, stored, whole):
    """The original's text, as Python's own parser reads it, is all in the copy."""
    about = f"Content-Transfer-Encoding: {encoding}\n" if encoding else ""
    text = f"Content-Type: text/plain; charset=iso-8859-1\n{about}\n{stored}\n"
    raw = crlf(HEADERS + f'Content-Type: multipart/mixed; boundary="B"\n\n--B\n{text}--B\n{PDF}--B--\n')
    built = without_attachments(*as_imap(raw), "m")
    before = message_from_bytes(raw).get_payload()[0]
    after = message_from_bytes(built.raw).get_payload()
    if whole:  # the note is added to it
        assert len(after) == 1
        assert after[0].get_payload(decode=True).startswith(before.get_payload(decode=True).rstrip(b"\r\n"))
    else:  # it stays byte for byte, and the note goes after it
        assert after[0].get_payload() == before.get_payload()
        assert after[0].items() == before.items()
        assert b"menu.pdf" in after[1].get_payload(decode=True)
    assert built.text.endswith("menu.pdf (1 KB)]")


def test_unreadable_versions_of_the_text_are_refused_rather_than_hidden():
    """A note of its own beside two versions of the text would be shown in their place."""
    unclean = f"Content-Transfer-Encoding: base64\n\n{ONE}\n{TWO}\n"
    raw = crlf(
        HEADERS + 'Content-Type: multipart/alternative; boundary="B"\n\n'
        f"--B\nContent-Type: text/plain\n{unclean}--B\nContent-Type: text/html\n{unclean}--B\n{PDF}--B--\n"
    )
    with pytest.raises(CannotRebuild) as refused:
        without_attachments(*as_imap(raw), "m")
    assert refused.value.reason == "unreadable"
