"""The report command, for developers: `uv run --project backend report`, from the repo folder.

Prints what the app has recorded about each account's files and its use of Google's limits. Counts and sizes
only: no names, addresses, subjects or file names, so it can be shared without showing anyone's email.
"""

import json
import mimetypes
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePath
from urllib.parse import quote

from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

from .database import Attachment, Cleaned, FileFacts, Message, PushBack, Run, Transfer
from .options import DownsizeSettings
from .storage import Storage, default_data_dir

CLEANED = ("cleaned", "freed")  # the emails whose files are gone from the mailbox
# A label is whatever the sender's program wrote, so only well-known ones are printed.
_TYPES = mimetypes.MimeTypes()
_KNOWN = {*_TYPES.types_map[True].values(), "image/heic", "image/heif", "image/webp"} - {
    "application/octet-stream"
}
_EXTENSIONS = {".heic": "image/heic", ".heif": "image/heif", ".webp": "image/webp"}


def main() -> None:
    print(all_accounts(Storage(default_data_dir()).root))


def all_accounts(root: Path) -> str:
    said = []
    for number, path in enumerate(sorted((root / "accounts").glob("*/index.sqlite3")), 1):
        said.append(f"Account {number}\n")
        engine = _read_only(path)
        try:
            with Session(engine) as session:
                said.append(report(session))
        except DatabaseError:
            said.append("Its data is from an older version, or damaged. Open the account in the app first.\n")
        finally:
            engine.dispose()
    return "\n".join(said or ["No account has signed in yet."])


def _read_only(path: Path) -> Engine:
    """The database as it is: the app may be using it, and changing its structure is up to the app.

    Not opened with mode=ro, which can't read one that the app has closed: SQLite must first make the files
    it shares between programs.
    """
    engine = create_engine(f"sqlite:///file:{quote(path.as_posix())}?mode=rw&uri=true", hide_parameters=True)
    event.listen(engine, "connect", lambda connection, _: connection.execute("PRAGMA query_only=ON"))
    return engine


@dataclass(frozen=True)
class _File:
    message_id: str
    thread_id: str
    date: datetime
    name: str
    size: int
    stored: int
    label: str
    cleaned: bool
    kind: str


def report(session: Session) -> str:
    files = _files(session)
    return "\n".join(
        [
            *_by_type(files),
            *_pictures(session, {f.message_id for f in files}),
            *_downsized(session),
            *_repeats(files),
            *_transfers(session),
            *_push_backs(session),
            *_runs(session),
        ]
    )


def _files(session: Session) -> list[_File]:
    """Every file in the mailbox, and every file removed from it."""
    a, m, f, c = Attachment, Message, FileFacts, Cleaned
    there = session.execute(
        select(m.id, m.thread_id, m.date, a.name, a.size, a.stored, a.content_type, a.kind).join(a.message)
    ).all()
    gone = session.execute(
        select(c.message_id, c.thread_id, c.date, f.name, f.size, f.stored, f.content_type, f.kind)
        .join(f, f.message_id == c.message_id)
        .where(c.state.in_(CLEANED), c.message_id.not_in(select(m.id)))
        .distinct()
    ).all()
    return [
        _File(*row[:6], _label(row.content_type, row.name), cleaned, row.kind)
        for rows, cleaned in ((there, False), (gone, True))
        for row in rows
    ]


def _label(content_type: str, name: str) -> str:
    if content_type in _KNOWN:
        return content_type
    extension = PurePath(name).suffix.lower()
    guessed = _EXTENSIONS.get(extension) or _TYPES.types_map[True].get(extension)
    return guessed if guessed in _KNOWN else "other"


def _by_type(files: list[_File]) -> list[str]:
    rows = []
    for title, chosen in (("In the mailbox", False), ("Cleaned", True)):
        groups = _grouped((f for f in files if f.cleaned == chosen), lambda f: f"{f.kind}, {f.label}")
        rows.append(_section(f"{title}: files by labelled type", ["type", "files", "in Gmail"], groups))
    return rows


def _grouped[T](items: Iterable[T], key: Callable[[T], str]) -> list[list[str]]:
    count, stored = Counter(), Counter()
    for item in items:
        count[key(item)] += 1
        stored[key(item)] += item.stored
    return [[name, f"{count[name]:,}", _mb(n)] for name, n in stored.most_common()]


def _pictures(session: Session, message_ids: set[str]) -> list[str]:
    read = [
        p
        for p in session.scalars(
            select(FileFacts).where(FileFacts.format.is_not(None), FileFacts.video_size.is_(None))
        )
        if p.message_id in message_ids
    ]

    def megapixels(p: FileFacts) -> str:
        if not p.width or not p.height:
            return "size not known"
        size = p.width * p.height / 1e6
        return next((f"up to {top} MP" for top in (1, 2, 4, 8, 16) if size <= top), "over 16 MP")

    holds = Counter((p.format, kind) for p in read for kind in json.loads(p.holds or "[]"))
    return [
        _section("Pictures read: what they really are", ["format", "files", "in Gmail"],
                 _grouped(read, lambda p: f"{p.format} {p.mode or ''}, {megapixels(p)}")),
        _section("Pictures read: what they hold", ["format", "holds", "files"],
                 [[format, kind, f"{n:,}"] for (format, kind), n in holds.most_common()]),
    ]  # fmt: skip


def _downsized(session: Session) -> list[str]:
    """How making photos and videos smaller went, against what the app told the person to expect."""

    def photo(p: FileFacts) -> tuple[str, int]:
        settings = DownsizeSettings(megapixels=p.megapixels, quality=p.quality)
        return f"{p.megapixels} MP, {p.quality}%", settings.smaller_photo(p.size)

    def video(p: FileFacts) -> tuple[str, int]:
        settings = DownsizeSettings(video_size=p.video_size, video_quality=p.video_quality)
        shape = f"{p.format} {min(p.width, p.height)}" if p.format else "unknown"
        return f"{p.video_size}, {p.video_quality}, from {shape}", round(p.size * settings.video_share())

    sections = []
    for title, column, expected in (
        ("Pictures", FileFacts.megapixels, photo),
        ("Videos", FileFacts.video_size, video),
    ):
        tried = session.scalars(select(FileFacts).where(column.is_not(None))).all()
        by_settings = defaultdict(list)
        for p in tried:
            by_settings[expected(p)[0]].append(p)
        rows = []
        for settings, files in sorted(by_settings.items()):
            made = [p for p in files if p.new_size]
            rows.append(
                [
                    settings,
                    f"{len(made):,} of {len(files):,}",
                    _mb(sum(p.size for p in made)),
                    _mb(sum(p.new_size for p in made)),
                    _mb(sum(expected(p)[1] for p in made)),
                    f"{sum(p.seconds for p in files) / len(files):.2f} s",
                ]
            )
        why = Counter((p.why, p.format or "unknown") for p in tried if p.why)
        sections += [
            _section(f"{title} made smaller",
                     ["settings", "worked", "were", "are", "expected", "each took"], rows),
            _section(f"{title} left alone", ["why", "format", "files"],
                     [[reason, format, f"{n:,}"] for (reason, format), n in why.most_common()]),
        ]  # fmt: skip
    return sections


def _repeats(files: list[_File]) -> list[str]:
    """Files that an earlier email has too, by name and size."""
    rows = []
    total = sum(f.stored for f in files)
    for where, group in (("the same conversation", lambda f: f.thread_id), ("any email", lambda f: "")):
        first: dict[tuple, str] = {}
        repeats, by_email = [], defaultdict(list)
        for f in sorted(files, key=lambda f: (f.date, f.message_id)):
            by_email[f.message_id].append(f)
            if first.setdefault((group(f), f.name, f.size), f.message_id) != f.message_id:
                repeats.append(f)
        count = Counter(f.message_id for f in repeats)
        whole = [f for f in repeats if count[f.message_id] == len(by_email[f.message_id])]
        for what, found in (("all", repeats), ("in emails with nothing else", whole)):
            size = sum(f.stored for f in found)
            share = f"{size / total:.1%}" if total else "-"
            rows.append([where, what, f"{len(found):,}", _mb(size), share])
    return [
        _section("Repeats of a file in an earlier email", ["in", "which", "files", "in Gmail", "share"], rows)
    ]


def _transfers(session: Session) -> list[str]:
    days, hours = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    for t in session.scalars(select(Transfer)):
        for totals, key in (
            (days, (f"{t.began:%Y-%m-%d}", t.way, t.purpose)),
            (hours, (t.began.replace(minute=0), t.way)),
        ):
            totals[key][0] += t.received
            totals[key][1] += t.sent
    busiest: dict[tuple, list] = {}
    for (hour, way), (received, sent) in hours.items():
        row = [f"{hour:%Y-%m-%d %H:00}", way, _mb(received), _mb(sent)]
        busiest[way] = max(busiest.get(way, [0]), [received + sent, row])
    return [
        _section("Downloaded and uploaded, by day (UTC)", ["day", "way", "for", "down", "up"],
                 [[*key, _mb(down), _mb(up)] for key, (down, up) in sorted(days.items())]),
        _section("The busiest hour (UTC)", ["hour", "way", "down", "up"],
                 [row for _, row in busiest.values()]),
    ]  # fmt: skip


def _push_backs(session: Session) -> list[str]:
    rows = []
    for p in session.scalars(select(PushBack).order_by(PushBack.at)):
        used = json.loads(p.used)
        said = [
            f"{way} {_mb(down)} down, {_mb(up)} up in the {period}"
            for period in ("hour", "day")
            for way, (down, up) in used[period].items()
        ]
        if p.units is not None:
            said.append(f"{p.units:,} units in the minute")
        answer = re.sub(r"\S+@\S+", "(address)", p.answer)
        hours = (p.until - p.at).total_seconds() / 3600
        rows.append([f"{p.at:%Y-%m-%d %H:%M}", p.way, answer, f"{hours:.1f} h", "; ".join(said)])
    return [_section("Times Google asked the app to slow down (UTC)",
                     ["when", "way", "answer", "pause", "used before"], rows)]  # fmt: skip


def _runs(session: Session) -> list[str]:
    rows = []
    for run in session.scalars(select(Run).order_by(Run.id)):
        states = Counter(session.scalars(select(Cleaned.state).where(Cleaned.run_id == run.id)))
        took = (
            f"{(run.finished_at - run.started_at).total_seconds() / 60:.1f} min" if run.finished_at else "-"
        )
        done = ", ".join(f"{n:,} {state}" for state, n in states.most_common())
        rows.append(
            [f"{run.started_at:%Y-%m-%d %H:%M}", f"{run.total:,}", done, took or "-", run.ended or "-"]
        )
    return [_section("Runs (UTC)", ["started", "emails", "now", "took", "ended"], rows)]


def _mb(size: int) -> str:
    return f"{size / 1e6:,.1f} MB"


def _section(title: str, columns: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return f"{title}\n  none\n"
    widths = [max(map(len, column)) for column in zip(columns, *rows, strict=True)]
    lines = [
        "  ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)).rstrip() for row in (columns, *rows)
    ]
    return "\n  ".join([title, *lines]) + "\n"
