"""What cleaning the queued emails takes: what is downloaded and uploaded, how long, and in which order."""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, Engine, and_, case, func, select
from sqlalchemy.orm import Session

from .database import Attachment, Decision, Message, among
from .gmail import DOWNLOADS_PER_HOUR, HOUR, as_sent
from .options import SMALLER_BY, DownsizeSettings, Limits, Options

SECONDS_EACH = 1.8  # an email takes at least 1.5 at the pace Google allows
FAST = 5_000_000  # bytes a second: about what a home connection gets from Gmail
ENCODING = 1_500_000  # bytes of video a second that a fast computer makes smaller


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
    videos: int = 0  # bytes of video to make smaller

    @property
    def seconds(self) -> float:
        return SECONDS_EACH + self.download / FAST + self.videos / ENCODING


def shrinking_frees(settings: DownsizeSettings) -> ColumnElement[float]:
    """The space that Downsize frees in Gmail for one attachment, in SQL."""
    made = settings.photo_size()
    shrinks = and_(Attachment.photo, Attachment.size * (1 - SMALLER_BY) >= made)
    return case(
        (shrinks, (Attachment.size - made) * 78 // 57),
        (Attachment.video, Attachment.size * (1 - settings.video_share()) * 78 / 57),
        else_=0,
    )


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
    encodes = and_(Decision.status == "downsize", Attachment.video)
    with Session(engine) as session:
        frees = _frees(session)
        found = session.execute(
            select(
                Message.id,
                Decision.status,
                Message.size,
                func.sum(frees),
                func.sum(case((encodes, 0), else_=frees)),
                Decision.settings,
                func.sum(case((encodes, Attachment.size), else_=0)),
            )
            .join(Decision, Decision.message_id == Message.id)
            .join(Attachment, Attachment.message_id == Message.id)
            .where(*chosen)
            .group_by(Message.id)
        ).all()
    work = [_work(options, *row) for row in found]
    return sorted(work, key=lambda w: (w.whole, -w.frees / w.download if w.whole else -w.size, w.id))


def downsizing(
    engine: Engine, ids: Iterable[str], settings: DownsizeSettings, options: Options
) -> list[Work]:
    """What downsizing these emails would take, whatever has been decided about them."""
    frees = shrinking_frees(settings)
    with Session(engine) as session:
        found = session.execute(
            select(
                Message.id,
                Message.size,
                func.sum(frees),
                func.sum(case((Attachment.video, 0), else_=frees)),
                func.sum(case((Attachment.video, Attachment.size), else_=0)),
            )
            .join(Attachment, Attachment.message_id == Message.id)
            .where(among(Message.id, ids))
            .group_by(Message.id)
        ).all()
    return [
        _work(options, message_id, "downsize", size, freed, without_videos, None, videos)
        for message_id, size, freed, without_videos, videos in found
    ]


def _work(
    options: Options,
    message_id: str,
    action: str,
    size: int,
    frees: float,
    without_videos: float,
    settings: str | None,
    videos: int,
) -> Work:
    # The copy, as if its videos stayed as large: a wrong guess mustn't go over what the app allows itself.
    upload = max(0, size - round(without_videos))
    whole = action == "downsize" or options.save
    download = as_sent(upload) + (as_sent(size) if whole else 0)  # the copy is read back to check it
    return Work(message_id, action, size, download, upload, round(frees), whole, settings, videos)


def seconds(work: list[Work], working: float | None = None, last_hour: float = 0) -> int:
    """About how long it takes, if it's done within a day: the work itself, or the waiting for each hour's
    downloads if that is longer. `working` is the seconds of work, if known better than from the sizes, and
    `last_hour` the bytes downloaded in it."""
    over = max(0, last_hour + sum(w.download for w in work) - DOWNLOADS_PER_HOUR) if work else 0
    working = sum(w.seconds for w in work) if working is None else working
    return round(max(over / DOWNLOADS_PER_HOUR * HOUR, working))


def days(work: list[Work], limits: Limits) -> int:
    """On how many days, at the most the app downloads and uploads in one."""
    download, upload = sum(w.download for w in work), sum(w.upload for w in work)
    return max(1, math.ceil(max(download / limits.downloads, upload / limits.uploads)))
