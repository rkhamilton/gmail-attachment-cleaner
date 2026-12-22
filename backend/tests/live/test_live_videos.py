"""Making videos smaller, for real, on the test account. Then undoing two.

    uv run pytest -m live tests/live/test_live_videos.py -s

Needs the app closed, but signed in to the test account, a photo in scratch/test-mailbox/photos and real
videos in scratch/test-mailbox/videos (see VIDEOS). It adds 4 emails, cleans them one at a time, and compares
every copy with what was sent. It stops at the first difference. Originals only go to Trash. It stops before
going over 60 MB up or 150 MB down.

What isn't undone is left cleaned, to look at in Gmail. `python -m tests.live.mailbox clear` removes it all.
"""

from datetime import UTC, datetime, timedelta
from email import message_from_bytes

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from gmail_attachment_cleaner import mp4
from gmail_attachment_cleaner.database import Cleaned, open_database
from gmail_attachment_cleaner.gmail import as_sent
from gmail_attachment_cleaner.marks import Marks
from gmail_attachment_cleaner.options import SMALLER_BY, DownsizeSettings, Options
from gmail_attachment_cleaner.runner import Runner
from gmail_attachment_cleaner.scan import Turns

from . import mailbox
from .test_live_downsizing import FOLDER, Sent, add, connect, files, problems_with, smaller, the_test_account
from .test_live_run import finish
from .test_live_scan import run_scan

pytestmark = [pytest.mark.live, pytest.mark.timeout(560)]

VIDEOS = mailbox.PRIVATE / "videos"
EMAILS = {  # subject: what it is, the video, its name in the email, its type, and the size to make it
    "Video 1": ("an upright phone video", "upright.mp4", "VID_20190101.mp4", "video/mp4", "1080p"),
    "Video 2": ("a video, a photo and a PDF", "camera.mp4", "MVI_0306.MP4", "video/mp4", "1080p"),
    "Video 3": ("an ordinary video", "ordinary.mp4", "holiday.mp4", "video/mp4", "720p"),
    "Video 4": ("HDR from an iPhone", "iphone-hdr.mov", "IMG_2042.MOV", "video/quicktime", "720p"),
}
UNDO = ["Video 1", "Video 3"]
MOST_UP, MOST_DOWN, MOST_UNITS = 60_000_000, 150_000_000, 3000


def emails(address: str) -> Sent:
    missing = [name for _, name, *_ in EMAILS.values() if not (VIDEOS / name).exists()]
    if missing:
        pytest.skip(f"put real videos in {VIDEOS}: {', '.join(missing)}")
    maker = mailbox.Maker(6, address)
    made: Sent = {}
    for subject, (about, file, name, kind, _) in EMAILS.items():
        attached = [(name, kind, (VIDEOS / file).read_bytes())]
        if subject == "Video 2":
            photo = "DSC_0001.jpg", "image/jpeg", (FOLDER / "canon.jpg").read_bytes()
            attached += [photo, maker.pdf("Contract.pdf")]
        raw, _ = maker.message(
            subject=f"{subject}: {about}",
            sender=("Ana García", "ana.garcia@family.example.net"),
            date=datetime.now(UTC).replace(microsecond=0) - timedelta(days=3, hours=len(made)),
            files=attached,
        )
        made[subject] = raw, ["INBOX", *(["UNREAD", "STARRED"] if subject == "Video 1" else [])]
    return made


def compare(original: bytes, copy: bytes, short_side: int) -> list[str]:
    """What is wrong with a copy. Its videos can't be made again to compare, so what they are is checked."""
    new = {name: data for name, _, _, data in files(message_from_bytes(copy))}
    problems = []

    def become(file):
        name, kind, cid, data = file
        if not kind.startswith("video/"):
            return smaller(file)
        video = new.get(name, b"")
        if len(video) > len(data) * (1 - SMALLER_BY):
            problems.append(f"{name} went from {len(data)} to {len(video)} bytes")
        if mp4.information(video) != mp4.information(data):
            problems.append(f"{name} says something else about itself")
        [was], [now] = (mp4.read(v).of("vide") for v in (data, video))
        if min(now.width, now.height) > short_side or now.codec != was.codec:
            problems.append(f"{name} is {now}, and was {was}")
        if abs(now.samples - was.samples) > 2:
            problems.append(f"{name} has {now.samples} pictures, and had {was.samples}")
        print(f"  {name}: {len(data) / 1e6:.1f} to {len(video) / 1e6:.1f} MB, {now.width} x {now.height}")
        return name, kind, cid, video

    return problems_with(original, copy, "downsize", become) + problems


def test_make_videos_smaller_and_undo(tmp_path):
    with the_test_account() as tool:
        make_smaller_and_undo(tool, tmp_path)


def make_smaller_and_undo(tool: mailbox.Gmail, tmp_path) -> None:
    sent = emails(tool.address)
    size = sum(len(raw) for raw, _ in sent.values())
    assert size < MOST_UP * 2 // 3, f"{size / 1e6:.0f} MB is too much to add"
    gmail, reader = connect(tool, MOST_DOWN, MOST_UP)

    def moved() -> tuple[int, int]:
        return sum(n for _, n in gmail.usage.downloads), sum(n for _, n in gmail.usage.uploads)

    down_before, up_before = moved()
    was = add(tool, gmail, sent)
    ids = {subject: added["id"] for subject, added in was.items()}
    print(f"\nAdded {len(ids)} emails, {size / 1e6:.1f} MB")

    database = tmp_path / "index.sqlite3"
    run_scan(database, tool)
    engine = open_database(database)
    marks = Marks(engine)
    marks.options.set(Options(save=False))
    runner = Runner(engine, reader, gmail, marks, Turns())
    rows: dict[str, Cleaned] = {}
    try:
        for subject, (raw, _) in sent.items():
            down, up = moved()
            # The most it can be: all of it, then its copy for the app and again for this, as large.
            assert up - up_before + len(raw) < MOST_UP, "too much to upload"
            assert down - down_before + 3 * as_sent(len(raw)) < MOST_DOWN, "too much to download"
            assert gmail.usage.total < MOST_UNITS, "too many units"
            wanted = EMAILS[subject][-1]
            marked = marks.mark([ids[subject]], "downsize", DownsizeSettings(video_size=wanted))
            assert marked.marked == 1, marked
            runner.run()
            print(f"{subject}: {finish(runner)}")
            with Session(engine) as session:
                row = session.scalars(select(Cleaned).where(Cleaned.message_id == ids[subject])).one()
                session.expunge(row)
            rows[subject] = row
            assert row.state == "cleaned", f"{subject}: {row.state} ({row.reason})"
            info, copy = gmail.raw(row.copy_id, row.copy_size)
            before = was[subject]
            assert info.labels == set(before["labelIds"]) and info.thread_id == before["threadId"], subject
            assert not (problems := compare(raw, copy, int(wanted[:-1]))), "\n".join(problems)

        for subject in UNDO:
            runner.undo(cleaned_id=rows[subject].id)
            assert finish(runner).failed == 0, subject
            assert gmail.info(ids[subject]).labels == set(was[subject]["labelIds"]), subject
        trash = gmail.trashed()
        for subject, row in rows.items():
            assert (row.copy_id in trash, ids[subject] in trash) == (subject in UNDO, subject not in UNDO)
        print(f"Undone: {', '.join(UNDO)}. The rest are left cleaned, to look at.")
    finally:
        down, up = (now - before for now, before in zip(moved(), (down_before, up_before), strict=True))
        print(f"Used {gmail.usage.total} units, {down / 1e6:.0f} MB down and {up / 1e6:.0f} MB up")
        runner.close()
        reader.close()
        engine.dispose()
