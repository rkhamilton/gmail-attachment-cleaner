"""The choices for cleaning: how small an email's photos and videos become, whether files are saved to the
computer first, and how much is downloaded and uploaded in a day."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from .database import Remembered

SMALLER_BY = 0.2  # a photo or video is replaced only by one at least this much smaller

# The size of a photo by megapixels, at quality 80, and how quality changes that. Measured on photos from
# phones; it varies a lot with what is in the picture, so it's only ever "about".
_PHOTO = {1: 190_000, 2: 310_000, 4: 530_000}
_QUALITY = [(50, 0.55), (60, 0.64), (70, 0.77), (80, 1.0), (85, 1.2), (90, 1.6), (95, 2.4)]

type VideoSize = Literal["same", "1080p", "720p"]  # the length of the short side
type VideoQuality = Literal["best", "balanced", "smaller"]

# How large a video becomes for its size, measured on ten from phones and cameras. It depends most on how
# well it's compressed already, which its size doesn't tell, so this is a rough guess.
_VIDEO: dict[VideoSize, float] = {"same": 0.6, "1080p": 0.5, "720p": 0.33}
_VIDEO_QUALITY: dict[VideoQuality, float] = {"best": 1.4, "balanced": 1.0, "smaller": 0.7}


class DownsizeSettings(BaseModel, frozen=True):
    """How small the files of one email become. Chosen with the mark, and kept with it."""

    megapixels: Literal[1, 2, 4] = 2
    quality: int = Field(80, ge=50, le=95)
    video_size: VideoSize = "1080p"
    video_quality: VideoQuality = "balanced"

    def photo_size(self) -> int:
        """About how many bytes a photo made smaller has."""
        for (low, less), (high, more) in zip(_QUALITY, _QUALITY[1:], strict=False):
            if low <= self.quality <= high:
                factor = less + (more - less) * (self.quality - low) / (high - low)
        return round(_PHOTO[self.megapixels] * factor)

    def smaller_photo(self, size: int) -> int:
        """About how many bytes a photo of this size has afterwards: as many, if it would be left alone."""
        made = self.photo_size()
        return made if made <= size * (1 - SMALLER_BY) else size

    def video_share(self) -> float:
        """About what share of its size a video has afterwards."""
        return min(1 - SMALLER_BY, _VIDEO[self.video_size] * _VIDEO_QUALITY[self.video_quality])


class Options(BaseModel, frozen=True):
    """The choices for a whole run."""

    save: bool = False  # save files to the computer before they are removed
    folder: str | None = None  # where; None for the usual folder
    account: str = ""  # whose usual folder. Runs from when the app had one account don't say, and had no more

    def save_folder(self) -> Path:
        return Path(self.folder) if self.folder else Path.home() / "Gmail Attachments" / self.account


# Bytes a day. Google publishes them for IMAP, and says that the API's limits equal them.
GOOGLES_DOWNLOADS = 2_500_000_000
GOOGLES_UPLOADS = 500_000_000
# The last hundredth is left for small requests, which go on after a limit is reached. The interface works the
# amounts out in the same way, in runs.ts.
MOST_PERCENT = 99

type Percent = Annotated[int, Field(ge=10, le=100)]


class Limits(BaseModel, frozen=True):
    """The most that cleaning downloads and uploads through the Gmail API in 24 hours, in bytes."""

    percent: Percent  # of Google's limits, as the person chose it
    downloads: int
    uploads: int


class Transfers(BaseModel, frozen=True):
    """How much of Google's daily limits the person lets the app use. Applies at once, to any run."""

    percent: Percent = 60
    chosen_at: datetime | None = None  # None until they change it

    def limits(self) -> Limits:
        used = min(self.percent, MOST_PERCENT)
        return Limits(
            percent=self.percent,
            downloads=GOOGLES_DOWNLOADS * used // 100,
            uploads=GOOGLES_UPLOADS * used // 100,
        )


class Saved[Choices: BaseModel]:
    """One account's latest choices of a kind, remembered. At first, the kind's defaults."""

    def __init__(self, engine: Engine, key: str, kind: type[Choices]):
        self.engine = engine
        self.key = key
        self.kind = kind
        self._choices: Choices | None = None

    def get(self) -> Choices:
        if self._choices is None:
            with Session(self.engine) as session:
                saved = session.get(Remembered, self.key)
            try:
                self._choices = self.kind.model_validate_json(saved.value) if saved else self.kind()
            except ValidationError:
                self._choices = self.kind()
        return self._choices

    def set(self, choices: Choices) -> None:
        with Session(self.engine) as session:
            session.merge(Remembered(key=self.key, value=choices.model_dump_json()))
            session.commit()
        self._choices = choices


def saved_options(engine: Engine) -> Saved[Options]:
    return Saved(engine, "cleaning", Options)


def saved_transfers(engine: Engine) -> Saved[Transfers]:
    return Saved(engine, "transfers", Transfers)


def last_downsize(engine: Engine) -> Saved[DownsizeSettings]:
    """The settings Downsize was last used with, which it offers next time."""
    return Saved(engine, "downsize", DownsizeSettings)
