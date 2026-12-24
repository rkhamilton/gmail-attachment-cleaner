from base64 import b64encode
from email import message_from_bytes

import pytest

from gmail_attachment_cleaner.compare import lost
from gmail_attachment_cleaner.email_parts import MARKER, Email, sections, split
from gmail_attachment_cleaner.imap import Section
from gmail_attachment_cleaner.rebuild import Smaller, with_smaller, without_attachments
from gmail_attachment_cleaner.safety import CannotRebuild

from .emails import HEADERS, INLINE, MIXED, PDF, as_imap, crlf, whole


def clean(raw: bytes):
    all_of_it = as_imap(raw)
    wanted = {s: all_of_it.parts[s] for s in sections(all_of_it.outline) if s in all_of_it.parts}
    email = Email(all_of_it.outline, wanted)
    built = without_attachments(email, "abc")
    assert lost(email, built) is None
    return built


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
    outline = as_imap(INLINE).outline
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
    assert [f.name for f in built.files] == ["menu.pdf"]
    assert built.text == "Café at noon.\n\n[Attachments removed:\nmenu.pdf (1 KB)]"


def test_a_file_without_a_name_is_named_in_plain_words():
    nameless = PDF.replace('; name="menu.pdf"', "").replace('; filename="menu.pdf"', "")
    built = clean(in_mixed("Content-Type: text/plain\n\nHello", nameless))
    assert built.text == "Hello\n\n[Attachments removed:\nfile.pdf (1 KB)]"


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


def test_a_name_the_text_cannot_spell_changes_the_character_set_of_plain_english():
    raw = in_mixed("Content-Type: text/plain; charset=us-ascii\n\nHi")
    email = as_imap(raw)
    email.outline.attachments[0].name = "日本.pdf"
    [text] = texts(without_attachments(email, "abc").raw, "text/plain")
    assert "日本.pdf" in text and text.startswith("Hi")


@pytest.mark.parametrize(
    ("charset", "body"),
    [
        (
            "iso-8859-1",
            b"It\x92s \x8050 \x96 see \x93menu\x94",
        ),  # really Windows' own, which readers allow for
        ("shift_jis", "日本 http://example.com/~pat".encode("cp932")),
    ],
)
def test_a_name_the_text_cannot_spell_never_changes_what_it_says(charset, body):
    about = f"Content-Type: text/plain; charset={charset}\nContent-Transfer-Encoding: 8bit\n\n@@"
    email = as_imap(in_mixed(about).replace(b"@@", body))
    email.outline.attachments[0].name = "Re\u0301sume\u0301 3.00\u202fPM \u20bf.pdf"  # as a Mac may name it
    built = without_attachments(email, "abc")
    [part] = [p for p in message_from_bytes(built.raw).walk() if not p.is_multipart()]
    note = b"\r\n\r\n[Attachments removed:\r\nResume 3.00 PM ?.pdf (1 KB)]\r\n"
    assert part.get_payload(decode=True) == body + note
    assert part.get_param("charset") == charset
    assert lost(email, built) is None


def test_the_note_goes_inside_html_with_letters_that_grow_in_lower_case():
    raw = in_mixed("Content-Type: text/html; charset=utf-8\n\n<body><p>@@</p></body>")
    [markup] = texts(clean(raw.replace(b"@@", "İİİ".encode())).raw, "text/html")
    assert markup.startswith("<body><p>İİİ</p><div ") and markup.endswith("</div></body>")


@pytest.mark.parametrize(
    ("part", "stored", "reason"),
    [
        ("1", b"", "unreadable"),  # Gmail said how long it is
        ("1.MIME", b"\r\n", "unreadable"),  # and that it is HTML
        ("1.MIME", b"Content-Type: text/html\r\r\n\r\n", "damaged"),
        ("HEADER", b"Subject: Lunch\r\r\nMIME-Version: 1.0\r\n\r\n", "damaged"),
    ],
)
def test_an_email_that_did_not_come_whole_is_refused(part, stored, reason):
    email = as_imap(in_mixed("Content-Type: text/html; charset=utf-8\n\n<p>Hi</p>"))
    email.parts[Section(part)] = stored
    with pytest.raises(CannotRebuild) as refused:
        without_attachments(email, "abc")
    assert refused.value.reason == reason


@pytest.mark.parametrize(
    "about",
    [
        "Content-Type: text/plain\r\nContent-Description: Gr\ufffdsse",
        "Content-Type: text/plain\r\nContent-Disposition: =?UTF-8?Q?inline;_x=3D=C3=BC?=",
    ],
)
def test_a_part_whose_header_gmail_changed_is_refused(about):
    """As Gmail sends it over IMAP if it has letters that aren't encoded."""
    email = as_imap(in_mixed("Content-Type: text/plain\n\nHi"))
    email.parts[Section("1.MIME")] = f"{about}\r\n\r\n".encode()
    with pytest.raises(CannotRebuild) as refused:
        without_attachments(email, "abc")
    assert refused.value.reason == "damaged"


@pytest.mark.parametrize("encoding", ["latin-1", "utf-8"])
def test_letters_in_the_header_that_are_not_encoded_are_kept(encoding):
    lines = 'Subject: Frösche\r\nTo: "Zoë, Dr." <zoe@example.com>, Pat <pat@example.com>\r\n'.encode(encoding)
    email = as_imap(in_mixed("Content-Type: text/plain\n\nHi"))
    email.parts[Section("HEADER")] = lines + email.header()
    built = without_attachments(email, "abc")
    assert built.raw.startswith(lines)
    assert lost(email, built) is None


def test_text_that_gmail_and_its_own_header_describe_differently_is_left_alone():
    email = as_imap(in_mixed(f"Content-Type: text/plain\n\n{b64encode(b'Dear Pat').decode()}"))
    email.parts[Section("1.MIME")] = b"Content-Type: text/plain\r\nContent-Transfer-Encoding: base64\r\n\r\n"
    built = without_attachments(email, "abc")
    first, note = message_from_bytes(built.raw).get_payload()
    assert first.get_payload(decode=True) == b"Dear Pat"
    assert b"menu.pdf" in note.get_payload(decode=True)


def test_html_in_an_old_character_set_can_name_any_file():
    raw = in_mixed("Content-Type: text/html; charset=iso-8859-1\n\n<p>Caf\xe9</p>")
    email = as_imap(raw)
    email.outline.attachments[0].name = "<日本>.pdf"
    [markup] = texts(without_attachments(email, "abc").raw, "text/html")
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


NAMED_TEXT = 'Content-Type: text/plain; name="msg.txt"\n\nDear Pat\n'


@pytest.mark.parametrize(
    "raw",
    [
        crlf(HEADERS + NAMED_TEXT),
        in_mixed(NAMED_TEXT),
        in_mixed("Content-Type: text/plain\n\n \n", NAMED_TEXT),
        in_mixed("Content-Type: text/html\n\n<p>&nbsp;</p>", NAMED_TEXT),
    ],
    ids=["whole", "with-a-file", "beside-blank-text", "beside-blank-html"],
)
def test_the_only_text_in_an_email_is_never_removed_as_a_file(raw):
    """Some old programs gave the message itself a file name."""
    with pytest.raises(CannotRebuild) as refused:
        clean(raw)
    assert refused.value.reason == "only_text"


@pytest.mark.parametrize("name", ["ATT00001.htm", "ATT00002.txt", "ATT00001..txt", "att12345.html"])
def test_words_that_a_mail_server_made_a_file_of_are_never_removed(name):
    """Exchange does this to what was typed after a photo."""
    kind = "plain" if name.endswith("txt") else "html"
    later = f'Content-Type: text/{kind}; name="{name}"\nContent-Disposition: attachment\n\nWe got married!\n'
    with pytest.raises(CannotRebuild) as refused:
        clean(in_mixed("Content-Type: text/plain\n\nThe first photo:", later))
    assert refused.value.reason == "only_text"


def test_a_text_file_beside_a_message_is_removed():
    assert clean(in_mixed("Content-Type: text/plain\n\nSee the file", NAMED_TEXT)).text.startswith("See the")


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
    email = as_imap(MIXED)
    del email.parts[Section("1")]
    with pytest.raises(CannotRebuild) as refused:
        without_attachments(email, "abc")
    assert refused.value.reason == "unreadable"


def test_the_same_email_always_gives_the_same_copy():
    assert clean(INLINE) == clean(INLINE)


# Whole emails


@pytest.mark.parametrize(
    "raw", [MIXED, INLINE, crlf(HEADERS + PDF), in_mixed("\nNo header at all"), MIXED.replace(b"\r\n", b"\n")]
)
def test_an_email_splits_into_the_parts_gmail_describes(raw):
    described = as_imap(raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    email = Email.from_raw(described.outline, raw)
    assert email.agrees()
    unix = {section: data.replace(b"\r\n", b"\n") for section, data in email.parts.items()}
    assert all(unix[s] == data.replace(b"\r\n", b"\n") for s, data in described.parts.items())


def test_a_part_that_mentions_the_boundary_is_not_cut_there():
    raw = in_mixed("Content-Type: text/plain\n\nIt said --B\n--Bigger things\nand --B-- too")
    assert split(raw)[Section("1")] == b"It said --B\r\n--Bigger things\r\nand --B-- too"


def test_a_forwarded_email_is_one_part():
    inner = (
        f'Content-Type: message/rfc822\n\nContent-Type: multipart/mixed; boundary="C"\n\n--C\n{PDF}--C--\n'
    )
    raw = in_mixed("Content-Type: text/plain\n\nSee below", inner)
    assert {s.part for s in split(raw)} == {"HEADER", "1.MIME", "1", "2.MIME", "2"}


def test_an_email_unlike_what_gmail_describes_is_refused():
    raw = in_mixed("Content-Type: text/plain\n\nHi", f"{PDF}--B\n{PDF}")
    email = Email.from_raw(as_imap(MIXED).outline, raw)
    assert not email.agrees()
    with pytest.raises(CannotRebuild):
        with_smaller(email, {"2": Smaller(b"new", 9000)}, "abc")


def test_a_whole_email_with_a_part_of_another_size_is_refused():
    email = whole(MIXED)
    assert email.agrees()
    email.outline.sizes["2"] += 1
    assert not email.agrees()


# Smaller pictures

NEW = Smaller(b"\xff\xd8 a smaller picture", 2_400_000)


def shrunk(raw: bytes, *pictures: str) -> bytes:
    built = with_smaller(whole(raw), dict.fromkeys(pictures, NEW), "abc")
    assert lost(whole(raw), built) is None
    return built.raw


def picture(name: str, kind="image/jpeg", more="") -> str:
    return f"""Content-Type: {kind}; name="{name}"
Content-Disposition: attachment; filename="{name}"; size=2400000
X-Attachment-Id: f_1{more}
Content-Transfer-Encoding: base64

QUJDRA==
"""


TEXT = "Content-Type: text/plain; charset=utf-8\n\nLook"


def test_only_the_picture_and_the_note_change():
    raw = in_mixed(TEXT, f"{picture('dog.jpg')}--B\n{PDF}")
    built = shrunk(raw, "2")
    _, dog, pdf = message_from_bytes(built).get_payload()
    assert dog.get_payload(decode=True) == NEW.data
    assert (dog.get_filename(), dog.get_param("size", header="Content-Disposition")) == ("dog.jpg", "20")
    assert dog["X-Attachment-Id"] == "f_1"
    assert pdf.as_bytes().strip() == PDF.encode().strip()
    assert built.endswith(b"--B\r\n" + crlf(PDF) + b"--B--\r\n")
    [text] = texts(built, "text/plain")
    assert text == "Look\r\n\r\n[Pictures made smaller:\r\ndog.jpg (2.4 MB to 1 KB)]\r\n"


def test_a_video_stays_the_kind_of_file_it_was():
    raw = in_mixed(TEXT, f"{picture('IMG_1.MOV', 'video/quicktime')}--B\n{picture('dog.jpg')}")
    film = Smaller(b"a smaller video", 9_000_000, video=True)
    built = with_smaller(whole(raw), {"2": film}, "abc").raw
    _, video, _ = message_from_bytes(built).get_payload()
    assert (video.get_content_type(), video.get_filename()) == ("video/quicktime", "IMG_1.MOV")
    assert video.get_payload(decode=True) == film.data
    assert "[Videos made smaller:\r\nIMG_1.MOV (9.0 MB to 1 KB)]" in texts(built, "text/plain")[0]
    both = with_smaller(whole(raw), {"2": film, "3": NEW}, "abc")
    assert "[Pictures and videos made smaller:\nIMG_1.MOV" in both.text


def test_a_heic_photo_is_renamed_because_it_is_now_a_jpeg():
    built = shrunk(in_mixed(TEXT, picture("IMG_1.HEIC", "image/heic")), "2")
    _, photo = message_from_bytes(built).get_payload()
    assert (photo.get_content_type(), photo.get_filename()) == ("image/jpeg", "IMG_1.jpg")
    assert photo.get_param("name") == "IMG_1.jpg"
    assert "IMG_1.jpg (2.4 MB" in texts(built, "text/plain")[0]


def test_a_renamed_photo_keeps_a_name_in_any_language():
    raw = in_mixed(
        TEXT,
        "Content-Type: image/heic\nContent-Disposition: attachment;\n filename*=UTF-8''%E6%97%A5.heic\n"
        "Content-Transfer-Encoding: base64\n\nQUJDRA==\n",
    )
    _, photo = message_from_bytes(shrunk(raw, "2")).get_payload()
    assert photo.get_filename() == "日.jpg"


def test_a_picture_in_the_text_is_still_shown_there():
    raw = INLINE.replace(b"image/png", b"image/jpeg")
    built = shrunk(raw, "2.2")
    assert shape(built) == shape(raw)
    [markup] = texts(built, "text/html")
    assert '<img width=5 src="cid:pic1">' in markup
    [inline] = [p for p in message_from_bytes(built).walk() if p["Content-ID"]]
    assert (inline["Content-ID"], inline.get_payload(decode=True)) == ("<pic1>", NEW.data)


def test_a_checksum_of_the_old_picture_is_dropped():
    raw = in_mixed(TEXT, picture("dog.jpg", more="\nContent-MD5: Q2hlY2sgSW50ZWdyaXR5IQ=="))
    assert b"Content-MD5" not in shrunk(raw, "2")


def test_a_second_change_replaces_the_apps_mark():
    raw = shrunk(in_mixed(TEXT, picture("dog.jpg")), "2")
    marks = [value for name, value in message_from_bytes(clean(raw).raw).items() if name == MARKER]
    assert marks == ["abc"]


ONE, TWO = b64encode(b"Dear Pat,\r\nhello").decode(), b64encode(b"See you on Sunday.").decode()


@pytest.mark.parametrize(
    ("encoding", "stored", "certain"),
    [
        ("base64", ONE, True),
        ("base64", f"{ONE}\n{TWO}", False),  # two encoded pieces, each with its own ending
        ("base64", f"{ONE}\n-- \nA mailing list's footer", False),
        ("base64", ONE.rstrip("="), False),
        ("x-uuencode", "begin 644 x\n#2&5L\n`\nend", False),
        ("quoted-printable", "Dear Pat,=20\nCaf=E9 =\n soft", True),
        ("quoted-printable", "Dear Pat,=20\nCaf=E9 =ZZ=\n soft", False),
        ("quoted-printable", "Dear Pat\n========\nsee a==b", False),  # never encoded, whatever it says
        ("quoted-printable", "Dear Pat,=\rsee you\non Sunday", False),  # Python drops the middle of this
        ("8bit", "Dear Pat, caf\xe9", True),
        ("", "Dear Pat", True),
    ],
)
def test_the_text_is_never_lost_however_it_is_encoded(encoding, stored, certain):
    """The original's text, as Python's own parser reads it, is all in the copy."""
    about = f"Content-Transfer-Encoding: {encoding}\n" if encoding else ""
    text = f"Content-Type: text/plain; charset=iso-8859-1\n{about}\n{stored}\n"
    raw = crlf(HEADERS + f'Content-Type: multipart/mixed; boundary="B"\n\n--B\n{text}--B\n{PDF}--B--\n')
    built = without_attachments(as_imap(raw), "m")
    before = message_from_bytes(raw).get_payload()[0]
    after = message_from_bytes(built.raw).get_payload()
    if certain:  # the note is added to it
        assert len(after) == 1
        assert after[0].get_payload(decode=True).startswith(before.get_payload(decode=True).rstrip(b"\r\n"))
    else:  # it stays byte for byte, and the note goes after it
        assert after[0].get_payload() == before.get_payload()
        assert after[0].items() == before.items()
        assert b"menu.pdf" in after[1].get_payload(decode=True)
    assert built.text.endswith("menu.pdf (1 KB)]")
    assert lost(as_imap(raw), built) is None


def test_unreadable_versions_of_the_text_are_refused_rather_than_hidden():
    """A note of its own beside two versions of the text would be shown in their place."""
    unclean = f"Content-Transfer-Encoding: base64\n\n{ONE}\n{TWO}\n"
    raw = crlf(
        HEADERS + 'Content-Type: multipart/alternative; boundary="B"\n\n'
        f"--B\nContent-Type: text/plain\n{unclean}--B\nContent-Type: text/html\n{unclean}--B\n{PDF}--B--\n"
    )
    with pytest.raises(CannotRebuild) as refused:
        without_attachments(as_imap(raw), "m")
    assert refused.value.reason == "damaged"
