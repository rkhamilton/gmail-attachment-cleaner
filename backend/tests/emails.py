"""Raw emails for tests, and Gmail's view of them over IMAP: their outline and parts."""

from email import message_from_bytes

from gmail_attachment_cleaner.email_parts import Email
from gmail_attachment_cleaner.imap import (
    HEADER,
    START,
    Attachment,
    Outline,
    Section,
    TextPart,
    is_invitation,
)


def crlf(text: str) -> bytes:
    return text.replace("\n", "\r\n").encode("latin-1")


# Odd spacing, a folded line and an encoded word, to show that headers survive byte for byte.
HEADERS = """Received: by 10.0.0.1 with SMTP id abc;
        Sat, 14 Jul 2012 09:30:00 -0700 (PDT)
From:  Pat Example <pat@example.com>
To: me@example.com
Subject: =?UTF-8?Q?Caf=C3=A9?= photos from a very long
 weekend
Date: Sat, 14 Jul 2012 09:29:58 -0700
Message-ID: <one@example.com>
MIME-Version: 1.0
"""

PDF = """Content-Type: application/pdf; name="menu.pdf"
Content-Disposition: attachment; filename="menu.pdf"
Content-Transfer-Encoding: base64

QUJDRA==
"""

MIXED = crlf(
    HEADERS
    + f"""Content-Type: multipart/mixed; boundary="B"

This is a message in several parts.
--B
Content-Type: text/plain; charset=iso-8859-1
Content-Transfer-Encoding: 8bit

Caf\xe9 at noon.
--B
{PDF}--B--
"""
)

INLINE = crlf(
    HEADERS
    + """Content-Type: multipart/alternative; boundary="A"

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
"""
)


def whole(raw: bytes) -> Email:
    """This email as the app has it after downloading all of it."""
    return Email.from_raw(as_imap(raw).outline, raw)


def as_imap(raw: bytes) -> Email:
    """What Gmail would say about this email over IMAP. Attachments' contents are left out of the parts."""
    header, _, body = raw.partition(b"\r\n\r\n")
    outline = Outline("10", [], [], {}, {}, {}, {})
    parts = {HEADER: header + b"\r\n\r\n", START: raw[: START.length]}

    def look(header: bytes, body: bytes, number: str) -> None:
        about = message_from_bytes(header + b"\r\n\r\n")
        kind = about.get_content_type()
        if number:
            parts[Section(f"{number}.MIME")] = header + b"\r\n\r\n" if header else b"\r\n"
        if about.get_content_maintype() == "multipart":
            outline.groups[number] = about.get_content_subtype()
            outline.boundaries[number] = about.get_boundary().encode()
            edge = b"\r\n--" + outline.boundaries[number]
            pieces = (b"\r\n" + body).split(edge)[1:]
            for n, piece in enumerate(pieces, 1):
                if piece.startswith(b"--"):
                    break
                inner = piece.removeprefix(b"\r\n")
                top, _, rest = (
                    (b"", b"", inner.removeprefix(b"\r\n"))
                    if inner.startswith(b"\r\n")
                    else inner.partition(b"\r\n\r\n")
                )
                look(top, rest, f"{number}.{n}" if number else str(n))
            return
        part = number or "1"
        outline.sizes[part] = len(body)
        encoding = (about["Content-Transfer-Encoding"] or "7bit").lower()
        if about["Content-ID"]:
            outline.content_ids[part] = about["Content-ID"].strip("<>")
        name = about.get_filename() or ""
        if is_invitation(kind, name):
            outline.untouched.append(part)
            parts[Section(part)] = body
        elif kind.startswith("text/") and not name and about.get_content_disposition() != "attachment":
            charset = (about.get_param("charset") or "").lower()
            outline.text_parts.append(
                TextPart(part, about.get_content_subtype(), charset, encoding, len(body))
            )
            parts[Section(part)] = body
        else:
            outline.attachments.append(Attachment(part, name, kind, len(body) * 3 // 4, False, encoding))

    look(header, body, "")
    return Email(outline, parts, len(raw))
