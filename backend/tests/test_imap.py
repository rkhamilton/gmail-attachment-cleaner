import imaplib
from datetime import UTC, datetime

import pytest

from gmail_attachment_cleaner import imap as imap_module
from gmail_attachment_cleaner.google import Intercepted
from gmail_attachment_cleaner.imap import (
    HEADER,
    LABELS,
    START,
    ImapMailbox,
    Section,
    _Imap,
    _responses,
    _values,
    batches,
    decode_label,
    is_whole,
    parse,
    parse_details,
    parse_outline,
    readable_details,
    uid_set,
)

ENVELOPE = (
    b'("Sat, 14 Jul 2012 16:30:00 +0000" "=?UTF-8?Q?Caf=C3=A9?=" (("Pat Doe" NIL "pat" "example.com")) '
    b'NIL NIL ((NIL NIL "me" "example.com")) NIL NIL NIL "<one@example.com>")'
)
TEXT = b'("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 10 1 NIL NIL NIL)'
HTML = b'("TEXT" "HTML" ("CHARSET" "UTF-8") NIL NIL "7BIT" 20 1 NIL NIL NIL)'
PHOTO = b'("IMAGE" "JPEG" ("NAME" "a (1).jpg") NIL NIL "BASE64" 7800 NIL ("ATTACHMENT" ("FILENAME" "a (1).jpg")) NIL)'
INLINE_PHOTO = b'("IMAGE" "PNG" ("NAME" "logo.png") "<logo@x>" NIL "BASE64" 780 NIL ("INLINE" ("FILENAME" "logo.png")) NIL)'


def response(structure, flags=b"", labels=b'"\\\\Inbox" Family'):
    return (
        b"1 (UID 7 X-GM-MSGID 1278455344230334865 X-GM-THRID 255 X-GM-LABELS (" + labels + b") "
        b"FLAGS (" + flags + b') INTERNALDATE "14-Jul-2012 18:30:00 +0200" RFC822.SIZE 9000 '
        b"ENVELOPE " + ENVELOPE + b" BODYSTRUCTURE " + structure + b")"
    )


def attachments(structure):
    return parse_details(response(structure)).attachments


def mixed(*parts):
    return b"(" + b"".join(parts) + b' "MIXED" ("BOUNDARY" "B") NIL NIL)'


def test_message_details_are_read_in_the_form_the_app_uses():
    message = parse_details(response(TEXT))
    # 1278455344230334865 is the example in Google's IMAP documentation.
    assert message.id == f"{1278455344230334865:x}"
    assert message.thread_id == "ff"
    assert message.uid == 7
    assert message.date == datetime(2012, 7, 14, 16, 30, tzinfo=UTC)
    assert (message.sender_name, message.sender_address) == ("Pat Doe", "pat@example.com")
    assert message.subject == "Café"
    assert message.size == 9000
    assert message.labels == ["\\Inbox", "Family"]


def test_recipients_are_kept_from_the_envelope():
    envelope = (
        b'("date" "s" (("Me" NIL "me" "example.com")) NIL NIL '
        b'(("Pat Doe" NIL "pat" "example.com") (NIL NIL "team" NIL) (NIL NIL "sam" "example.org") (NIL NIL NIL NIL)) '
        b'(("=?UTF-8?Q?Ren=C3=A9?=" NIL "rene" "example.fr")) ((NIL NIL "boss" "example.com")) NIL NIL)'
    )
    message = parse_details(response(TEXT).replace(ENVELOPE, envelope))
    assert [(r.field, r.name, r.address) for r in message.recipients] == [
        ("to", "Pat Doe", "pat@example.com"),
        ("to", "", "sam@example.org"),  # the group "team" around it is left out
        ("cc", "René", "rene@example.fr"),
        ("bcc", "", "boss@example.com"),
    ]


def test_read_state_comes_from_the_seen_flag():
    assert parse_details(response(TEXT, rb"\Seen")).read
    assert not parse_details(response(TEXT)).read


def test_label_names_outside_ascii_are_decoded():
    # Gmail sends these in modified UTF-7.
    assert decode_label(b"Fam&AOk-lie") == "Famélie"
    assert decode_label(b"&ZeVnLIqe-") == "日本語"
    assert decode_label(b"Tom &- Jerry") == "Tom & Jerry"


def test_nested_attachment_gets_its_imap_part_number():
    alternative = b"(" + TEXT + HTML + b' "ALTERNATIVE" ("BOUNDARY" "A") NIL NIL)'
    [photo] = attachments(mixed(alternative, PHOTO))
    assert (photo.part, photo.name, photo.content_type) == ("2", "a (1).jpg", "image/jpeg")


def test_base64_size_is_converted_to_the_real_size():
    # 7,800 encoded bytes are 100 lines of 78, each holding 57 bytes.
    [photo] = attachments(mixed(TEXT, PHOTO))
    assert photo.size == 5700


def test_message_that_is_only_a_photo_uses_part_one():
    assert attachments(PHOTO)[0].part == "1"


def test_message_text_is_not_an_attachment():
    assert attachments(TEXT) == []


def test_where_the_message_text_is_kept_for_later():
    alternative = b"(" + TEXT + HTML + b' "ALTERNATIVE" ("BOUNDARY" "A") NIL NIL)'
    message = parse_details(response(mixed(alternative, PHOTO)))
    assert [(t.part, t.subtype, t.charset, t.encoding, t.size) for t in message.text_parts] == [
        ("1.1", "plain", "utf-8", "7bit", 10),
        ("1.2", "html", "utf-8", "7bit", 20),
    ]


def test_attachment_encoding_is_kept_to_unpack_downloads():
    [photo] = attachments(mixed(TEXT, PHOTO))
    assert photo.encoding == "base64"


def test_picture_shown_inside_the_text_counts_as_an_inline_attachment():
    related = b"(" + HTML + INLINE_PHOTO + b' "RELATED" ("BOUNDARY" "R") NIL NIL)'
    logo, photo = attachments(mixed(related, PHOTO))
    assert (logo.part, logo.name, logo.inline) == ("1.2", "logo.png", True)
    assert not photo.inline


def test_named_text_file_is_an_attachment():
    notes = b'("TEXT" "PLAIN" ("CHARSET" "UTF-8" "NAME" "notes.txt") NIL NIL "7BIT" 10 1 NIL NIL NIL)'
    [file] = attachments(mixed(TEXT, notes))
    assert file.name == "notes.txt"


@pytest.mark.parametrize(
    ("kind", "name", "invitation"),
    [
        (b'"TEXT" "CALENDAR"', b"NIL", True),
        (b'"TEXT" "CALENDAR"', b'("NAME" "meeting")', True),
        (b'"APPLICATION" "ICS"', b"NIL", True),
        (b'"APPLICATION" "OCTET-STREAM"', b'("NAME" "Invite.ICS")', True),
        (b'"TEXT" "PLAIN"', b'("NAME" "=?UTF-8?Q?r=C3=A9union=2Eics?=")', True),
        (b'"APPLICATION" "PDF"', b'("NAME" "invite.ics.pdf")', False),
        (b'"APPLICATION" "OCTET-STREAM"', b'("NAME" "basics")', False),
    ],
)
def test_an_invitation_is_neither_a_file_nor_the_messages_text(kind, name, invitation):
    part = b"(" + kind + b" " + name + b' NIL NIL "BASE64" 780 NIL NIL NIL)'
    answer = response(mixed(TEXT, part, PHOTO))
    details, outline = parse_details(answer), parse_outline(_values(answer))
    files = ["3"] if invitation else ["2", "3"]
    assert [a.part for a in details.attachments] == [a.part for a in outline.attachments] == files
    assert [t.part for t in details.text_parts] == [t.part for t in outline.text_parts] == ["1"]
    assert outline.untouched == (["2"] if invitation else [])


def test_forwarded_email_counts_as_one_attachment():
    forwarded = (
        b'("MESSAGE" "RFC822" NIL NIL NIL "7BIT" 5000 ' + ENVELOPE + b" " + mixed(TEXT, PHOTO) + b" 80 NIL "
        b'("ATTACHMENT" ("FILENAME" "Fwd.eml")) NIL)'
    )
    [email] = attachments(mixed(TEXT, forwarded))
    assert (email.part, email.name, email.content_type, email.size) == (
        "2",
        "Fwd.eml",
        "message/rfc822",
        5000,
    )


def test_attachment_without_a_name_is_kept():
    unnamed = b'("APPLICATION" "OCTET-STREAM" NIL NIL NIL "BASE64" 78 NIL NIL NIL)'
    [file] = attachments(mixed(TEXT, unnamed))
    assert (file.name, file.size) == ("", 57)


@pytest.mark.parametrize(
    "parameters",
    [
        b'("FILENAME*" "UTF-8\'\'R%C3%A9sum%C3%A9.pdf")',
        b'("FILENAME*0*" "UTF-8\'\'R%C3%A9" "FILENAME*1*" "sum%C3%A9.pdf")',
        b'("FILENAME" "=?UTF-8?Q?R=C3=A9sum=C3=A9=2Epdf?=")',
        # Many programs send both forms, for readers that know only the first.
        b'("FILENAME" "Resume.pdf" "FILENAME*" "ISO-8859-1\'\'R%E9sum%E9.pdf")',
        b'("FILENAME*" "UTF-8\'\'R%C3%A9sum%C3%A9.pdf" "FILENAME" "Resume.pdf")',
    ],
)
def test_accented_file_names_are_decoded(parameters):
    document = b'("APPLICATION" "PDF" NIL NIL NIL "BASE64" 78 NIL ("ATTACHMENT" ' + parameters + b") NIL)"
    assert attachments(document)[0].name == "Résumé.pdf"


def test_a_name_that_is_encoded_wrongly_is_shown_as_it_is():
    document = b'("APPLICATION" "PDF" ("NAME" "=?utf-8?B?a?=") NIL NIL "BASE64" 78 NIL NIL NIL)'
    assert attachments(document)[0].name == "=?utf-8?B?a?="


def test_uid_sets_use_ranges_for_runs():
    assert uid_set([9, 1, 2, 3, 7, 10]) == "1:3,7,9:10"
    assert uid_set([5]) == "5"


def test_batches_respect_the_size_and_the_command_line_length():
    scattered = list(range(1_000_000, 1_100_000, 2))  # no runs: about 8 characters per UID
    found = list(batches(scattered, size=2000, max_chars=7000))
    assert [uid for batch in found for uid in batch] == scattered
    assert all(len(uid_set(batch)) <= 7000 for batch in found)
    assert all(len(uid_set(batch)) > 7000 - 20 for batch in found[:-1])  # full, not cut short

    runs = list(range(1, 5001))
    assert [len(batch) for batch in batches(runs, size=2000)] == [2000, 2000, 1000]


def test_literal_containing_brackets_and_quotes_is_read_whole():
    # imaplib returns a literal as a separate piece, which _responses joins again.
    pieces = [(b"1 (UID 7 SUBJECT {6}", b'a) "b('), b" SIZE 5)", b"2 (UID 8)"]
    assert [parse(r) for r in _responses(pieces)] == [
        [b"1", [b"UID", b"7", b"SUBJECT", b'a) "b(', b"SIZE", b"5"]],
        [b"2", [b"UID", b"8"]],
    ]


def test_an_outline_names_the_groups_and_the_pictures_in_the_text():
    related = b"(" + HTML + INLINE_PHOTO + b' "RELATED" ("BOUNDARY" "r") NIL NIL)'
    alternative = b"(" + TEXT + related + b' "ALTERNATIVE" ("BOUNDARY" "a") NIL NIL)'
    outline = parse_outline(_values(response(mixed(alternative, PHOTO))))
    assert outline.groups == {"": "mixed", "1": "alternative", "1.2": "related"}
    assert [t.part for t in outline.text_parts] == ["1.1", "1.2.1"]
    assert [a.part for a in outline.attachments] == ["1.2.2", "2"]
    assert outline.content_ids == {"1.2.2": "logo@x"}
    assert outline.boundaries == {"": b"B", "1": b"a", "1.2": b"r"}


EMPTY_GROUP = b'("ALTERNATIVE" ("BOUNDARY" "e") NIL NIL)'


def test_an_empty_group_of_parts_is_skipped_but_still_counted():
    structure = mixed(EMPTY_GROUP, PHOTO)
    assert [a.part for a in attachments(structure)] == ["2"]
    outline = parse_outline(_values(response(structure)))
    assert outline.groups == {"": "mixed", "1": "alternative"}
    assert attachments(EMPTY_GROUP) == []


def test_a_part_after_its_groups_type_is_never_left_out_unnoticed():
    structure = b"(" + PHOTO + b' "MIXED" ' + TEXT + b' ("BOUNDARY" "B") NIL NIL)'
    for read in (parse_details, lambda answer: parse_outline(_values(answer))):
        with pytest.raises(ValueError, match="follows"):
            read(response(structure))


def test_other_details_after_a_groups_type_are_not_taken_for_parts():
    details = b' "MIXED" ("A" "1" "B" "2" "C" "3" "BOUNDARY" "x") ("INLINE" ("A" "1")) ("en" "de") NIL)'
    outline = parse_outline(_values(response(b"(" + TEXT + PHOTO + details)))
    assert ([a.part for a in outline.attachments], outline.boundaries) == (["2"], {"": b"x"})


def test_an_email_that_cant_be_read_doesnt_hide_the_others_or_reach_the_log(caplog):
    odd = response(b'("IMAGE" ' + b'"private.jpg")')
    found = readable_details([odd, response(PHOTO)])
    assert [a.name for d in found for a in d.attachments] == ["a (1).jpg"]
    assert "Left out an email" in caplog.text
    assert "private" not in caplog.text


def test_an_outline_that_cant_be_read_doesnt_hide_the_others_or_reach_the_log(caplog):
    class Imap:
        def uid(self, *command):
            odd = response(b"(" + TEXT + b' "MIXED" ' + PHOTO.replace(b"a (1)", b"private") + b" NIL)")
            return "OK", [odd, response(PHOTO).replace(b"UID 7", b"UID 8")]

    mailbox = ImapMailbox.__new__(ImapMailbox)
    mailbox.imap, mailbox.received = Imap(), 0
    assert list(mailbox.outlines([7, 8])) == [8]
    assert "Couldn't read how an email is built" in caplog.text
    assert "private" not in caplog.text


def test_answers_that_are_all_unreadable_stop_the_scan_instead_of_showing_an_empty_mailbox():
    odd = response(b'("IMAGE")')
    assert readable_details([odd]) == []
    with pytest.raises(IndexError):
        readable_details([odd] * 100)


def test_an_outline_describes_attachments_as_the_index_does():
    for structure in (PHOTO, mixed(TEXT, PHOTO, INLINE_PHOTO)):
        details = parse_details(response(structure))
        outline = parse_outline(_values(response(structure)))
        assert (outline.id, outline.attachments) == (details.id, details.attachments)
        assert outline.groups == ({} if structure is PHOTO else {"": "mixed"})


@pytest.mark.parametrize(
    ("ask", "sent"),
    [
        (lambda m: m.label_states([1, 2, 5]), f"UID FETCH 1:2,5 {LABELS}"),
        (lambda m: m.changed_since(77), f"UID FETCH 1:* {LABELS} (CHANGEDSINCE 77)"),
        (lambda m: m.outlines([3]), "UID FETCH 3 (UID X-GM-MSGID BODYSTRUCTURE)"),
        (
            lambda m: m.parts([3], [Section("HEADER"), Section("2", 100)]),
            "UID FETCH 3 (UID BODY.PEEK[]<0.16384> BODY.PEEK[2]<0.100>)",
        ),
        (lambda m: m.parts([3], [Section("2", 100, 900)]), "UID FETCH 3 (UID BODY.PEEK[2]<900.100>)"),
        (lambda m: m.search("has:attachment"), 'UID SEARCH X-GM-RAW "has:attachment"'),
    ],
)
def test_requests_go_through_pythons_library_as_written(ask, sent):
    """The fake mailbox stands in for all of this, so only this test sees what imaplib makes of a request."""
    commands = []
    imap = _Imap.__new__(_Imap)
    imap.state = "SELECTED"
    imap._simple_command = lambda *args: (commands.append(" ".join(args)), ("OK", [None]))[1]
    # A search always has an answer, though it may be empty.
    imap._untagged_response = lambda status, data, name: (status, [b"" if name == "SEARCH" else None])
    mailbox = ImapMailbox.__new__(ImapMailbox)
    mailbox.imap, mailbox.received = imap, 0
    ask(mailbox)
    assert commands == [sent]


@pytest.mark.parametrize(("name", "trusted"), [("127.0.0.1", False), ("not-google.example", True)])
def test_a_server_that_isnt_gmails_is_refused_before_the_sign_in_is_sent(
    impostor, monkeypatch, tmp_path, name, trusted
):
    server = impostor(name)
    monkeypatch.setattr(imap_module, "HOST", "127.0.0.1")
    monkeypatch.setattr(imap_module, "PORT", server.port)
    if trusted:  # the authority, so that only the name is wrong
        server.authority.cert_pem.write_to_path(tmp_path / "authorities.pem")
        monkeypatch.setattr(imap_module.certifi, "where", lambda: tmp_path / "authorities.pem")
    with pytest.raises(Intercepted):
        ImapMailbox("pat@example.com", "a-made-up-token")
    assert server.heard == []


SHORT = b"Subject: Fr\xf6sche\r\n\r\n"
LONG = b"X: " + b"x" * 200_000 + b"\r\n\r\n"


@pytest.mark.parametrize(
    ("raw", "header", "asked"),
    [
        (SHORT + b"Hi\r\n\r\nPat", SHORT, [16_384]),
        (SHORT.replace(b"\r\n", b"\n") + b"Hi", SHORT.replace(b"\r\n", b"\n"), [16_384]),
        # Its empty line is just cut in half, so half of it mustn't pass for the end:
        (b"X: " + b"x" * 16_378 + b"\r\n\r\nHi", b"X: " + b"x" * 16_378 + b"\r\n\r\n", [16_384, 131_072]),
        (LONG, LONG, [16_384, 131_072, 1_048_576]),
        (b"Subject: cut off", None, [16_384]),
        (b"X: " + b"x" * 2_000_000, None, [16_384, 131_072, 1_048_576]),
    ],
    ids=["short", "bare-line-feeds", "cut-in-its-end", "very-long", "no-end", "endless"],
)
def test_a_header_is_read_from_the_start_of_the_email(raw, header, asked):
    """Gmail changes some headers if it is asked for the header alone."""
    lengths = []

    class Imap:
        def uid(self, command, uids, fields):
            assert "HEADER" not in fields
            lengths.append(int(fields.partition("<0.")[2].partition(">")[0]))
            data = raw[: lengths[-1]]
            return "OK", [(b"1 (UID 3 BODY[]<0> {%d}" % len(data), data), b")"]

    mailbox = ImapMailbox.__new__(ImapMailbox)
    mailbox.imap, mailbox.received = Imap(), 0
    found = {} if header is None else {HEADER: header, START: raw[: asked[-1]]}
    assert mailbox.parts([3], [HEADER]) == {3: found}
    assert lengths == asked


def test_an_answer_with_an_old_uid_makes_the_reader_connect_again():
    """As Gmail does for an email that came back from Trash with a new UID."""

    class Imap:
        def uid(self, command, uids, fields):
            return "OK", [(b"1 (UID 3 BODY[1] {2}", b"Hi"), b")"]

    mailbox = ImapMailbox.__new__(ImapMailbox)
    mailbox.imap, mailbox.received = Imap(), 0
    text = Section("1")
    assert mailbox.parts([8], [text]) == {}  # a new connection: another wouldn't help
    assert mailbox.parts([3], [text]) == {3: {text: b"Hi"}}
    with pytest.raises(imaplib.IMAP4.abort):
        mailbox.parts([8], [text])


@pytest.mark.parametrize("answer", [("NO", [b""]), ("NO", [b"[UNAVAILABLE] Try later"]), ("OK", [None])])
def test_a_search_that_failed_is_not_taken_for_an_empty_mailbox(answer):
    class Imap:
        def uid(self, *command):
            return answer

    mailbox = ImapMailbox.__new__(ImapMailbox)
    mailbox.imap, mailbox.received = Imap(), 0
    with pytest.raises(imaplib.IMAP4.error):
        mailbox.search("has:attachment")
    answer = ("OK", [b""])
    assert mailbox.search("has:attachment") == []


def test_pieces_of_the_same_file_are_told_apart():
    class Imap:
        def uid(self, command, uids, fields):
            return "OK", [(b"1 (UID 3 BODY[2]<0> {2}", b"ab"), (b" BODY[2]<50> {2}", b"yz"), b")"]

    mailbox = ImapMailbox.__new__(ImapMailbox)
    mailbox.imap, mailbox.received = Imap(), 0
    start, end = Section("2", 2), Section("2", 2, 50)
    assert mailbox.parts([3], [start, end]) == {3: {start: b"ab", end: b"yz"}}


def test_an_outline_has_each_parts_exact_size():
    def sizes(structure):
        return parse_outline(_values(response(structure))).sizes

    assert sizes(PHOTO) == {"1": 7800}
    assert sizes(mixed(TEXT, mixed(HTML, INLINE_PHOTO), PHOTO)) == {"1": 10, "2.1": 20, "2.2": 780, "3": 7800}


@pytest.mark.parametrize(
    ("data", "size", "whole"),
    [
        (b"one\r\ntwo\r\n", 10, True),
        (b"one\r\ntwo\r\n", 8, True),  # stored with bare line feeds, which Gmail sends as full line endings
        (b"one\r\ntwo\r", 10, False),
        (b"one\r\ntw", 8, False),
        (b"", 10, False),
        (b"", 0, True),
        (b"one", None, False),
    ],
)
def test_a_part_is_whole_only_if_it_is_as_long_as_gmail_says(data, size, whole):
    assert is_whole(data, size) == whole
