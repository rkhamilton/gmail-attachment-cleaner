"""What the app keeps for its developers: what files were, and what was used of Google's limits.

It stays in the account's database, on this computer. report.py prints counts from it.
"""

import contextlib
import json
import logging
import threading
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import Engine, func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from . import content, mp4
from .database import Attachment, FileFacts, PushBack, Transfer
from .options import DownsizeSettings

log = logging.getLogger(__name__)

type Way = Literal["imap", "api"]
type Purpose = Literal["scanning", "list", "previews", "cleaning"]
SLOT = timedelta(minutes=10)


# Files


def note_files(session: Session, message_id: str) -> None:
    """Keep what is known of an email's files, before it is cleaned and leaves the index."""
    for attachment in session.scalars(select(Attachment).where(Attachment.message_id == message_id)):
        _facts(session, attachment)


def note_picture(session: Session, attachment: Attachment, data: bytes, whole: bool) -> None:
    """Keep what a picture turned out to be. `data` may be only its start."""
    facts = _facts(session, attachment)
    if not data or (facts.format and not whole):
        return
    look = content.look(data)
    facts.format, facts.width, facts.height, facts.mode = look.format, look.width, look.height, look.mode
    facts.holds = json.dumps(sorted(look.holds))


def note_downsized(
    session: Session,
    message_id: str,
    part: str,
    data: bytes,
    settings: DownsizeSettings,
    new_size: int | None,
    why: str | None,
    seconds: float,
) -> None:
    """Keep how making a photo or video smaller went. `why` it was left alone, if it was."""
    attachment = session.scalar(
        select(Attachment).where(Attachment.message_id == message_id, Attachment.part == part)
    )
    if attachment is None:
        return
    if attachment.video:
        facts = _facts(session, attachment)
        facts.video_size, facts.video_quality = settings.video_size, settings.video_quality
        with contextlib.suppress(mp4.Unreadable, mp4.Unknown):
            movie = mp4.read(data)
            facts.length = movie.seconds
            for track in movie.of("vide"):
                facts.format, facts.width, facts.height = track.codec, track.width, track.height
    else:
        note_picture(session, attachment, data, whole=True)
        session.flush()
        facts = _facts(session, attachment)
        facts.megapixels, facts.quality = settings.megapixels, settings.quality
    facts.new_size, facts.why, facts.seconds = new_size, why, seconds


def _facts(session: Session, a: Attachment) -> FileFacts:
    facts = session.get(FileFacts, (a.message_id, a.part))
    if facts is None:
        facts = FileFacts(
            message_id=a.message_id,
            part=a.part,
            name=a.name,
            content_type=a.content_type,
            kind=a.kind,
            size=a.size,
            stored=a.stored,
            inline=a.inline,
        )
        session.add(facts)
    return facts


# Google's limits


class Records:
    """Counts what goes to and from Google. A count that can't be saved now is saved with the next one,
    and never gets in the way of the request it counts."""

    def __init__(self, engine: Engine):
        self.engine = engine
        self._waiting: dict[tuple[datetime, Way, Purpose], tuple[int, int]] = {}
        self._lock = threading.Lock()

    def transferred(self, way: Way, purpose: Purpose, received: int, sent: int = 0) -> None:
        now = datetime.now(UTC)
        began = datetime.fromtimestamp(now.timestamp() // SLOT.total_seconds() * SLOT.total_seconds(), UTC)
        with self._lock:
            before = self._waiting.get((began, way, purpose), (0, 0))
            self._waiting[began, way, purpose] = (before[0] + received, before[1] + sent)
            try:
                with Session(self.engine) as session:
                    self._save(session)
                    session.commit()
                self._waiting.clear()
            except SQLAlchemyError as error:
                log.warning("Couldn't record what was downloaded: %r", error)

    def _save(self, session: Session) -> None:
        for (began, way, purpose), (received, sent) in self._waiting.items():
            new = insert(Transfer).values(began=began, way=way, purpose=purpose, received=received, sent=sent)
            session.execute(
                new.on_conflict_do_update(
                    index_elements=["began", "way", "purpose"],
                    set_={
                        "received": Transfer.received + new.excluded.received,
                        "sent": Transfer.sent + new.excluded.sent,
                    },
                )
            )

    def pushed_back(self, way: Way, answer: str, until: datetime, units: int | None = None) -> None:
        now = datetime.now(UTC)
        try:
            with Session(self.engine) as session:
                used = {
                    "hour": self._used(session, now - timedelta(hours=1)),
                    "day": self._used(session, now - timedelta(days=1)),
                }
                session.add(
                    PushBack(at=now, way=way, answer=answer, until=until, used=json.dumps(used), units=units)
                )
                session.commit()
        except SQLAlchemyError as error:
            log.warning("Couldn't record that Google pushed back: %r", error)

    def last_pushed_back(self, way: Way, since: datetime) -> datetime | None:
        """When Google last asked the app to slow down, if it did after this."""
        with Session(self.engine) as session:
            return session.scalar(
                select(func.max(PushBack.at)).where(PushBack.way == way, PushBack.at > since)
            )

    @staticmethod
    def _used(session: Session, since: datetime) -> dict[str, list[int]]:
        rows = session.execute(
            select(Transfer.way, func.sum(Transfer.received), func.sum(Transfer.sent))
            .where(Transfer.began > since - SLOT)
            .group_by(Transfer.way)
        )
        return {way: [received, sent] for way, received, sent in rows}
