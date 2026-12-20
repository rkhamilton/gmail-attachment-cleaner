"""Read message and attachment details over IMAP, without downloading attachments."""

import re
from dataclasses import dataclass, field
from datetime import datetime
from email.header import decode_header, make_header
from urllib.parse import unquote

FIELDS = "(UID X-GM-MSGID X-GM-THRID X-GM-LABELS FLAGS INTERNALDATE RFC822.SIZE ENVELOPE BODYSTRUCTURE)"
CHUNK = 500

_TOKEN = re.compile(rb'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|\{(\d+)\}\r\n|([^\s()"]+))', re.S)


@dataclass
class Attachment:
    section: str  # the IMAP part number, used to download it
    name: str
    content_type: str
    size: int  # decoded size, estimated from the encoded size


@dataclass
class IndexedMessage:
    uid: str
    id: str  # the Gmail API message ID
    thread_id: str
    date: datetime
    sender: str
    subject: str
    size: int
    labels: list
    read: bool
    attachments: list = field(default_factory=list)


def index(imap, query):
    """Details of every message matching a Gmail search, and the bytes received."""
    quoted = query.replace("\\", "\\\\").replace('"', '\\"')
    _, data = imap.uid("SEARCH", "X-GM-RAW", f'"{quoted}"')
    uids = data[0].decode().split() if data and data[0] else []
    messages, received = [], 0
    for start in range(0, len(uids), CHUNK):
        _, data = imap.uid("FETCH", ",".join(uids[start:start + CHUNK]), FIELDS)
        for response in _responses(data):
            received += len(response)
            messages.append(parse_message(response))
    return messages, received


def _responses(data):
    """imaplib splits a response wherever it contains a literal. Join the pieces again."""
    current = b""
    for piece in data:
        if piece is None:
            continue
        if re.match(rb"\d+ \(", piece[0] if isinstance(piece, tuple) else piece) and current:
            yield current
            current = b""
        current += piece[0] + b"\r\n" + piece[1] if isinstance(piece, tuple) else piece
    if current:
        yield current


def parse(text):
    """Parse an IMAP response into nested lists of bytes, with None for NIL."""
    stack, position = [[]], 0
    while match := _TOKEN.match(text, position):
        position = match.end()
        opened, closed, quoted, literal, atom = match.groups()
        if opened:
            stack.append([])
        elif closed:
            done = stack.pop()
            stack[-1].append(done)
        elif quoted is not None:
            stack[-1].append(re.sub(rb"\\(.)", rb"\1", quoted))
        elif literal:
            end = position + int(literal)
            stack[-1].append(text[position:end])
            position = end
        else:
            stack[-1].append(None if atom.upper() == b"NIL" else atom)
    if len(stack) != 1 or text[position:].strip():
        raise ValueError(f"could not parse the IMAP response near {text[position:position + 80]!r}")
    return stack[0]


def parse_message(response):
    _, pairs = parse(response)
    values = {pairs[i].upper(): pairs[i + 1] for i in range(0, len(pairs), 2)}
    envelope = values[b"ENVELOPE"]
    sender = envelope[2][0] if envelope[2] else [None] * 4
    return IndexedMessage(
        uid=values[b"UID"].decode(),
        id=f"{int(values[b'X-GM-MSGID']):x}",
        thread_id=f"{int(values[b'X-GM-THRID']):x}",
        date=datetime.strptime(values[b"INTERNALDATE"].decode().strip(), "%d-%b-%Y %H:%M:%S %z"),
        sender=f"{_text(sender[2])}@{_text(sender[3])}",
        subject=_text(envelope[1]),
        size=int(values[b"RFC822.SIZE"]),
        labels=[_text(label) for label in values[b"X-GM-LABELS"]],
        read=rb"\Seen" in values[b"FLAGS"],
        attachments=list(_attachments(values[b"BODYSTRUCTURE"], "")),
    )


def _attachments(body, section):
    if isinstance(body[0], list):
        children = [part for part in body if isinstance(part, list)]
        # Parts come first, then the subtype and other details about the group.
        children = children[: next(i for i, part in enumerate(body) if not isinstance(part, list))]
        for number, child in enumerate(children, 1):
            yield from _attachments(child, f"{section}.{number}" if section else str(number))
        return
    kind, subtype = body[0].decode().lower(), body[1].decode().lower()
    encoding, size = (body[5] or b"").lower(), int(body[6] or 0)
    disposition = next((item for item in body[7:] if isinstance(item, list) and item
                        and isinstance(item[0], bytes) and item[0].lower() in (b"attachment", b"inline")), None)
    parameters = _parameters(disposition[1] if disposition and len(disposition) > 1 else None)
    name = parameters.get("filename") or _parameters(body[2]).get("name")
    is_file = kind != "text" or name or (disposition and disposition[0].lower() == b"attachment")
    if is_file:
        yield Attachment(section or "1", name or "", f"{kind}/{subtype}", _decoded_size(size, encoding))


def _decoded_size(size, encoding):
    # Base64 turns 57 bytes into a 78-byte line, counting the line ending.
    return round(size * 57 / 78) if encoding == b"base64" else size


def _parameters(pairs):
    """Parameter names to values, including the extended and split forms of RFC 2231."""
    pieces = {}
    for i in range(0, len(pairs or []), 2):
        key, _, rest = pairs[i].decode().lower().partition("*")
        pieces.setdefault(key, []).append((int(rest.rstrip("*") or 0), rest.endswith("*") or (not rest and pairs[i].endswith(b"*")), pairs[i + 1] or b""))
    result = {}
    for key, parts in pieces.items():
        parts.sort(key=lambda part: part[0])
        value = b"".join(part[2] for part in parts)
        if any(part[1] for part in parts) and value.count(b"'") >= 2:
            charset, _, encoded = value.decode("ascii", "replace").split("'", 2)
            result[key] = unquote(encoded, encoding=charset or "utf-8", errors="replace")
        else:
            result[key] = _text(value)
    return result


def _text(value):
    if not value:
        return ""
    text = value.decode("utf-8", "replace")
    try:
        return str(make_header(decode_header(text)))
    except (LookupError, UnicodeError, ValueError):
        return text
