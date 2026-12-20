import pytest

from imap_index import _responses, parse, parse_message

ENVELOPE = (b'("Sat, 14 Jul 2012 16:30:00 +0000" "=?UTF-8?Q?Caf=C3=A9?=" (("Pat" NIL "pat" "example.com")) '
            b'NIL NIL ((NIL NIL "me" "example.com")) NIL NIL NIL "<one@example.com>")')
TEXT = b'("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 10 1 NIL NIL NIL)'
HTML = b'("TEXT" "HTML" ("CHARSET" "UTF-8") NIL NIL "7BIT" 20 1 NIL NIL NIL)'
PHOTO = b'("IMAGE" "JPEG" ("NAME" "a (1).jpg") NIL NIL "BASE64" 7800 NIL ("ATTACHMENT" ("FILENAME" "a (1).jpg")) NIL)'


def response(structure, flags=b""):
    return (b"1 (UID 7 X-GM-MSGID 1278455344230334865 X-GM-THRID 255 X-GM-LABELS (\"\\\\Inbox\" Family) "
            b"FLAGS (" + flags + b') INTERNALDATE "14-Jul-2012 16:30:00 +0000" RFC822.SIZE 9000 '
            b"ENVELOPE " + ENVELOPE + b" BODYSTRUCTURE " + structure + b")")


def attachments(structure):
    return parse_message(response(structure)).attachments


def test_message_ids_are_converted_to_the_form_the_api_uses():
    # 1278455344230334865 is the example in Google's IMAP documentation.
    message = parse_message(response(TEXT))
    assert (message.id, message.thread_id) == (f"{1278455344230334865:x}", "ff")


def test_labels_and_encoded_subject_are_readable():
    message = parse_message(response(TEXT))
    assert (message.labels, message.subject) == (["\\Inbox", "Family"], "Café")


def test_read_state_comes_from_the_seen_flag():
    assert parse_message(response(TEXT, rb"\Seen")).read
    assert not parse_message(response(TEXT)).read


def test_nested_attachment_gets_its_imap_part_number():
    alternative = b"(" + TEXT + HTML + b' "ALTERNATIVE" ("BOUNDARY" "A") NIL NIL)'
    [photo] = attachments(b"(" + alternative + PHOTO + b' "MIXED" ("BOUNDARY" "B") NIL NIL)')
    assert (photo.section, photo.name) == ("2", "a (1).jpg")


def test_base64_size_is_converted_to_the_real_size():
    # 7,800 encoded bytes are 100 lines of 78, each holding 57 bytes.
    [photo] = attachments(b"(" + TEXT + PHOTO + b' "MIXED" NIL NIL NIL)')
    assert photo.size == 5700


def test_message_that_is_only_a_photo_uses_part_one():
    assert attachments(PHOTO)[0].section == "1"


def test_plain_text_is_not_an_attachment():
    assert attachments(TEXT) == []


@pytest.mark.parametrize("parameters", [
    b"(\"FILENAME*\" \"UTF-8''R%C3%A9sum%C3%A9.pdf\")",
    b"(\"FILENAME*0*\" \"UTF-8''R%C3%A9\" \"FILENAME*1*\" \"sum%C3%A9.pdf\")",
    b'("FILENAME" "=?UTF-8?Q?R=C3=A9sum=C3=A9=2Epdf?=")',
])
def test_accented_file_names_are_decoded(parameters):
    document = b'("APPLICATION" "PDF" NIL NIL NIL "BASE64" 78 NIL ("ATTACHMENT" ' + parameters + b") NIL)"
    assert attachments(document)[0].name == "Résumé.pdf"


def test_literal_containing_brackets_and_quotes_is_read_whole():
    # imaplib returns a literal as a separate piece, which _responses joins again.
    pieces = [(b"1 (UID 7 SUBJECT {6}", b'a) "b('), b" SIZE 5)", b"2 (UID 8)"]
    assert [parse(r) for r in _responses(pieces)] == [
        [b"1", [b"UID", b"7", b"SUBJECT", b'a) "b(', b"SIZE", b"5"]], [b"2", [b"UID", b"8"]],
    ]
