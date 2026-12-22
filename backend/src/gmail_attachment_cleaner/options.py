"""The choices for cleaning: how small pictures become, and whether files are saved to the computer first."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from .database import Remembered

KEY = "cleaning"
SMALLER_BY = 0.2  # a picture is replaced only by one at least this much smaller

# The size of a photo by megapixels, at quality 80, and how quality changes that. Measured on photos from
# phones; it varies a lot with what is in the picture, so it's only ever "about".
_PHOTO = {1: 190_000, 2: 310_000, 4: 530_000}
_QUALITY = [(50, 0.55), (60, 0.64), (70, 0.77), (80, 1.0), (85, 1.2), (90, 1.6), (95, 2.4)]


class Options(BaseModel, frozen=True):
    megapixels: Literal[1, 2, 4] = 2
    quality: int = Field(80, ge=50, le=95)
    save: bool = False  # save files to the computer before they are removed
    folder: str | None = None  # where; None for the usual folder

    def photo_size(self) -> int:
        """About how many bytes a photo made smaller has."""
        for (low, less), (high, more) in zip(_QUALITY, _QUALITY[1:], strict=False):
            if low <= self.quality <= high:
                factor = less + (more - less) * (self.quality - low) / (high - low)
        return round(_PHOTO[self.megapixels] * factor)

    def smaller(self, size: int) -> int:
        """About how many bytes a photo of this size has afterwards: as many, if it would be left alone."""
        made = self.photo_size()
        return made if made <= size * (1 - SMALLER_BY) else size

    def save_folder(self) -> Path:
        return Path(self.folder) if self.folder else Path.home() / "Gmail Attachments"


class SavedOptions:
    """One account's choices, remembered."""

    def __init__(self, engine: Engine):
        self.engine = engine
        self._options: Options | None = None

    def get(self) -> Options:
        if self._options is None:
            with Session(self.engine) as session:
                saved = session.get(Remembered, KEY)
            try:
                self._options = Options.model_validate_json(saved.value) if saved else Options()
            except ValidationError:
                self._options = Options()
        return self._options

    def set(self, options: Options) -> None:
        with Session(self.engine) as session:
            session.merge(Remembered(key=KEY, value=options.model_dump_json()))
            session.commit()
        self._options = options
