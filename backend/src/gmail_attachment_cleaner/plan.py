"""What cleaning the queued emails takes: what is downloaded and uploaded, how long, and in which order."""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, Engine, and_, case, func, select
from sqlalchemy.orm import Session

from .database import Attachment, Decision, Message, among
from .gmail import DOWNLOADS_PER_DAY, DOWNLOADS_PER_HOUR, HOUR, UPLOADS_PER_DAY, as_sent
from .options import SMALLER_BY, DownsizeSettings, Options

SECONDS_EACH = 1.8  # an email takes at least 1.5 at the pace Google allows
FAST = 5_000_000  # bytes a second: about what a home connection gets from Gmail


@dataclass(frozen=True)
class Work:
    """What cleaning one email takes, about. The sizes are bytes as the API sends them."""

    id: str
    action: str  # "remove" or "downsize"
    size: int
    download: int  # its copy, read back, and all of it before that if `whole`
    upload: int
    frees: int
    whole: bool  # it is downloaded, files included
    settings: str | None  # JSON: for "downsize", its DownsizeSettings

    @property
    def seconds(self) -> float:
        return SECONDS_EACH + self.download / FAST


def shrinking_frees(settings: DownsizeSettings) -> ColumnElement[int]:
    """The space that Downsize frees in Gmail for one attachment, in SQL."""
    made = settings.photo_size()
    shrinks = and_(Attachment.shrinkable, Attachment.size * (1 - SMALLER_BY) >= made)
    return case((shrinks, (Attachment.size - made) * 78 // 57), else_=0)


def _frees(session: Session) -> ColumnElement[int]:
    """The space that cleaning frees in Gmail for one attachment of an email decided on, in SQL."""
    downsize = Decision.status == "downsize"
    used = session.scalars(select(Decision.settings).where(downsize).distinct())  # few, however many emails
    return case(
        (Decision.status == "remove", Attachment.stored),
        *(
            (
                and_(downsize, Decision.settings == settings),
                shrinking_frees(DownsizeSettings.model_validate_json(settings)),
            )
            for settings in used
        ),
        else_=0,
    )


def queued(
    engine: Engine,
    options: Options,
    confirmed_at: datetime | None = None,
    without: Iterable[str] = (),
) -> list[Work]:
    """The queued emails in the order to clean them, or only those decided on by a certain time.

    Those that download nothing come first, biggest first, so they never wait for a day's allowance. Then
    come those that free the most space for what they download.
    """
    chosen = [Decision.status.in_(("remove", "downsize")), ~among(Decision.message_id, without)]
    if confirmed_at:
        chosen.append(Decision.marked_at <= confirmed_at)
    with Session(engine) as session:
        found = session.execute(
            select(
                Message.id,
                Decision.status,
                Message.size,
                func.sum(Attachment.stored),
                func.sum(_frees(session)),
                Decision.settings,
            )
            .join(Decision, Decision.message_id == Message.id)
            .join(Attachment, Attachment.message_id == Message.id)
            .where(*chosen)
            .group_by(Message.id)
        ).all()
    work = [_work(options, *row) for row in found]
    return sorted(work, key=lambda w: (w.whole, -w.frees / w.download if w.whole else -w.size, w.id))


def _work(
    options: Options, message_id: str, action: str, size: int, stored: int, freed: float, settings: str | None
) -> Work:
    upload = max(0, size - (stored if action == "remove" else round(freed)))  # the copy
    whole = action == "downsize" or options.save
    download = as_sent(upload) + (as_sent(size) if whole else 0)  # the copy is read back to check it
    return Work(message_id, action, size, download, upload, round(freed), whole, settings)


def seconds(work: list[Work]) -> int:
    """About how long it takes, if it's done within a day."""
    over = max(0, sum(w.download for w in work) - DOWNLOADS_PER_HOUR)
    return round(max(over / DOWNLOADS_PER_HOUR * HOUR, sum(w.seconds for w in work)))


def days(work: list[Work]) -> int:
    """On how many days, at the most the app downloads and uploads in one."""
    most = max(
        sum(w.download for w in work) / DOWNLOADS_PER_DAY, sum(w.upload for w in work) / UPLOADS_PER_DAY
    )
    return max(1, math.ceil(most))
