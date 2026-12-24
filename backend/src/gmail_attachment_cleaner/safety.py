"""When an email must be left alone, because a copy could lose something that the person can't get back.

Add new reasons here, so that they are all in one place. rebuild.py checks them before it builds anything,
and compare.py checks the copy afterwards. Two reasons can only be found while building, so they are in
rebuild.py.

What Gmail's own servers say, such as that an email is snoozed or was deleted, is up to cleaner.py.
"""

import re
from collections.abc import Callable
from typing import Literal

from .content import message_text
from .email_parts import Email, boundary, is_encoded, kept, line_name, lines, parsed, sections
from .imap import Section

# Attachments that show a message is signed or encrypted. Any change would break that.
SIGNATURES = {
    *("application/pkcs7-signature", "application/x-pkcs7-signature"),
    *("application/pkcs7-mime", "application/x-pkcs7-mime"),
    *("application/pgp-signature", "application/pgp-encrypted"),
}
SIGNATURE_NAMES = (".p7m", ".p7s", "encrypted.asc")  # how the names of such files end, whatever their type
UNEXPLAINED = 100  # bytes that may be in none of an email's parts, such as a line that a program added
# What mail programs write a message in. A PDF beside the versions of a message is an ordinary file, as in
# many automatic invoices.
_VERSIONS = {
    *("text/plain", "text/html", "text/enriched", "text/richtext"),
    *("text/rtf", "application/rtf"),
}
_NAMED_BY_EXCHANGE = re.compile(r"ATT\d{5,}\.+(txt|html?)", re.I)

type Reason = Literal["signed", "nothing", "only_text", "unreadable", "damaged"]
type Rule = tuple[Callable[[Email], bool], Reason]


class CannotRebuild(Exception):
    def __init__(self, reason: Reason):
        super().__init__(reason)
        self.reason: Reason = reason


def check_removing(email: Email) -> None:
    """Raise CannotRebuild if the email's files can't safely be removed."""
    _check(email, REMOVING)


def check_downsizing(email: Email) -> None:
    """Raise CannotRebuild if the email's files can't safely be replaced. Needs the whole email."""
    _check(email, DOWNSIZING)


def _check(email: Email, rules: tuple[Rule, ...]) -> None:
    for applies, reason in rules:
        if applies(email):
            raise CannotRebuild(reason)


# The rules


def _has_no_files(email: Email) -> bool:
    return not email.outline.attachments


def is_signature(content_type: str, name: str) -> bool:
    """Whether a file shows that its email is signed or encrypted. marks.py has the same in SQL."""
    return content_type in SIGNATURES or name.lower().endswith(SIGNATURE_NAMES)


def _is_signed(email: Email) -> bool:
    groups = email.outline.groups.values()
    return bool({"signed", "encrypted"} & set(groups)) or any(
        is_signature(a.content_type, a.name) for a in email.outline.attachments
    )


def _has_half_a_line_ending(email: Email) -> bool:
    """Programs disagree about where such a line of a header ends, so the copy could lose it."""
    return any(re.search(rb"\r(?!\n)", header) for header in email.headers())


def _has_two_types(email: Email) -> bool:
    """Programs disagree about which of two Content-Type lines counts."""
    return any(
        [line_name(line) for line in lines(header)].count(b"content-type") > 1 for header in email.headers()
    )


def _has_other_text_than_gmail_says(email: Email) -> bool:
    for text in email.outline.text_parts:
        if text.size and email.parts.get(Section(text.part)) == b"":
            return True
        header = email.parts.get(Section(f"{text.part}.MIME"))
        if header is not None and parsed(header).get_content_type() != f"text/{text.subtype}":
            return True
    return False


def _lacks_a_part(email: Email) -> bool:
    return any(section not in email.parts for section in sections(email.outline))


def _has_a_header_that_gmail_changed(email: Email) -> bool:
    """If the header of a part has a letter such as ü that isn't encoded as it should be, Gmail replaces the
    letter with U+FFFD over IMAP, or encodes the whole line.

    The email's own header is read in a way that avoids this: see ImapMailbox.parts. That way isn't possible
    for a part, which may come after a large file.
    """
    headers = [email.parts[s] for s in kept(email.outline) if s.part.endswith(".MIME")]
    return any("\ufffd".encode() in header or any(map(is_encoded, lines(header))) for header in headers)


def _has_another_divider_than_gmail_says(email: Email) -> bool:
    """Or one that the app can't read."""
    ours = {group: boundary(email.header(group)) for group in email.outline.groups}
    return None in ours.values() or ours != {**ours, **email.outline.boundaries}


def _would_lose_its_only_text(email: Email) -> bool:
    """Some old programs gave the message itself a file name, so it looks like an attached file."""

    def says_something(text) -> bool:
        if text.subtype not in ("plain", "html"):  # such as an invitation
            return True
        return bool(message_text(email.body(text.part), text.subtype, text.charset, text.encoding))

    return any(a.content_type in ("text/plain", "text/html") for a in email.outline.attachments) and not any(
        map(says_something, email.outline.text_parts)
    )


def _has_text_made_into_a_file(email: Email) -> bool:
    """Exchange servers make a file of any text that comes after a photo, and give it a name such as
    ATT00001.htm. It may be blank or a mailing list's footer, but it may be half of what the person wrote."""
    return any(
        a.content_type in ("text/plain", "text/html") and _NAMED_BY_EXCHANGE.fullmatch(a.name)
        for a in email.outline.attachments
    )


def _has_a_file_that_may_hold_the_message(email: Email) -> bool:
    """Outlook's winmail.dat, or one piece of an email that was sent in several."""
    return any(
        a.content_type in ("application/ms-tnef", "message/partial") or a.name.lower() == "winmail.dat"
        for a in email.outline.attachments
    )


def _has_a_version_of_the_message_as_a_file(email: Email) -> bool:
    """Every part of an "alternative" group says the same, and a program shows one of them."""
    return any(
        email.outline.groups.get(a.part.rpartition(".")[0]) == "alternative" and a.content_type in _VERSIONS
        for a in email.outline.attachments
    )


def _has_a_file_that_calls_itself_text(email: Email) -> bool:
    """Its own header says that it is text, or a group of parts, though Gmail says otherwise."""
    for a in email.outline.attachments:
        header = parsed(email.parts.get(Section(f"{a.part}.MIME"), email.header()))
        # Only if it says so itself. An email in a digest has no such line, and Python calls that text.
        kind = str(header.get("Content-Type", "")).partition("/")[0].strip().lower()
        if kind in ("text", "multipart") and not a.content_type.startswith("text/"):
            return True
    return False


def _has_more_in_it_than_gmail_says(email: Email) -> bool:
    """Gmail may have left out a part, and then the copy would lack it without anyone noticing."""
    return email.size is not None and email.unexplained() > UNEXPLAINED


def _is_not_as_gmail_describes(email: Email) -> bool:
    """Or it isn't in several parts, so there is nowhere for the note."""
    return "" not in email.outline.groups or not email.agrees()


# In this order: the first that applies is the reason the person sees, and later ones rely on earlier ones.
_ALWAYS: tuple[Rule, ...] = (
    (_has_no_files, "nothing"),
    (_is_signed, "signed"),
    (_has_half_a_line_ending, "damaged"),
    (_has_two_types, "damaged"),
    (_has_other_text_than_gmail_says, "unreadable"),
)
REMOVING: tuple[Rule, ...] = (
    *_ALWAYS,
    (_lacks_a_part, "unreadable"),
    (_has_a_header_that_gmail_changed, "damaged"),
    (_has_another_divider_than_gmail_says, "damaged"),
    (_would_lose_its_only_text, "only_text"),
    (_has_text_made_into_a_file, "only_text"),
    (_has_a_file_that_may_hold_the_message, "only_text"),
    (_has_a_version_of_the_message_as_a_file, "only_text"),
    (_has_a_file_that_calls_itself_text, "damaged"),
    (_has_more_in_it_than_gmail_says, "damaged"),
)
DOWNSIZING: tuple[Rule, ...] = (
    *_ALWAYS,
    (_is_not_as_gmail_describes, "unreadable"),
    (_has_another_divider_than_gmail_says, "damaged"),
)
