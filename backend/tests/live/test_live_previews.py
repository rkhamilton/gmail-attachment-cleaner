"""The start of the text and thumbnails for the test account's first screen, and what they cost.

    uv run pytest -m live tests/live/test_live_previews.py -s

Needs the app signed in to the test account, the test mailbox tool's messages (with camera previews in
its photos: `fill` after the change that added them), and the account not throttled. It reads one
screen's worth from Gmail: a scan's few requests, then a request or two per batch of 10 messages.
"""

import time

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from gmail_attachment_cleaner.browse import Index, ListRequest
from gmail_attachment_cleaner.database import Attachment, Message, open_database
from gmail_attachment_cleaner.previews import Previews, Window
from gmail_attachment_cleaner.reader import GmailReader, Priority

from . import mailbox
from .test_live_scan import pause_file, run_scan

pytestmark = [pytest.mark.live, pytest.mark.timeout(180)]

SCREEN = 10  # rows


@pytest.fixture(scope="module")
def gmail():
    if not mailbox.load_manifest():
        pytest.skip("the test account has no test messages yet: run `python -m tests.live.mailbox fill`")
    return mailbox.Gmail()


def test_first_screen_gets_its_text_and_thumbnails(gmail, tmp_path):
    database = tmp_path / "index.sqlite3"
    run_scan(database, gmail)
    engine = open_database(database)
    reader = GmailReader(gmail.open_imap, pause_file(gmail))
    previews = Previews(engine, reader, tmp_path / "thumbnails", lambda p: None)
    listed = Index(engine, gmail.address).list(ListRequest()).ids
    previews.show(Window(screen=listed[:SCREEN], ahead=listed[SCREEN : 3 * SCREEN]))

    began, requests = time.monotonic(), 0
    while (work := previews._next()) and work[0] == Priority.WINDOW:
        if reader.paused_until:
            pytest.fail("Gmail throttled the test account: stop, and raise it with the owner")
        previews._fetch(*work)
        requests += 1
    reader.close()

    print(
        f"\nWindow of {SCREEN} rows and the next two screens: {requests} batches, "
        f"{previews.received / 1e6:.2f} MB in {time.monotonic() - began:.1f} s"
    )
    ids = listed[:SCREEN]
    with Session(engine) as session:
        messages = session.scalars(select(Message).where(Message.id.in_(ids))).all()
        assert all(m.text_start is not None for m in messages)
        pictures = session.scalars(
            select(Attachment).where(Attachment.message_id.in_(ids), Attachment.kind == "picture")
        ).all()
        missing = [a.name for a in pictures if a.thumbnail != "ready" and a.size <= 1_000_000]
        assert missing == []
    engine.dispose()
