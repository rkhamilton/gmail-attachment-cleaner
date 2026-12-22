"""Where the app keeps its files, and the app-wide settings."""

import contextlib
import json
import logging
import os
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from platformdirs import user_data_dir

from . import APP_NAME

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

log = logging.getLogger(__name__)


def default_data_dir() -> Path:
    """The app-data folder. GAC_DATA_DIR overrides it, for development and tests."""
    override = os.environ.get("GAC_DATA_DIR")
    return Path(override) if override else Path(user_data_dir(APP_NAME, appauthor=False))


def write_private(path: Path, data: bytes) -> None:
    """Write a file that only this user can read, replacing it in one step.

    Windows ignores the mode, but the app-data folder is in the user's profile, which only they can read.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())  # so a power cut leaves the old file or the new one, never an empty one
        _when_free(lambda: os.replace(temporary, path))
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _when_free(change: Callable[[], None]) -> None:
    """Replace or delete a file. Windows refuses while something has it open, such as a virus scanner."""
    for _ in range(10):
        with contextlib.suppress(PermissionError):
            return change()
        time.sleep(0.05)
    change()


def hold(path: Path) -> IO | None:
    """Lock a file until it is closed or the app ends, however it ends. None if another copy holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    file = open(path, "a+b")  # noqa: SIM115
    try:
        if sys.platform == "win32":
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        file.close()
        return None
    return file


@dataclass
class Settings:
    current_account: str | None = None
    accounts: list[str] = field(default_factory=list)  # every one added, signed in or not, oldest first


class Storage:
    def __init__(self, root: Path):
        self.root = root

    @property
    def pending_key_file(self) -> Path:
        """The key chosen for an account being added, until it has signed in with it."""
        return self.root / "pending-key.json"

    @property
    def lock_file(self) -> Path:
        return self.root / "app.lock"

    @property
    def running_file(self) -> Path:
        return self.root / "running.json"

    @property
    def log_dir(self) -> Path:
        return self.root / "logs"

    def account_dir(self, address: str) -> Path:
        return self.root / "accounts" / address.lower()

    def key_file(self, address: str) -> Path:
        return self.account_dir(address) / "key.json"

    def database_file(self, address: str) -> Path:
        return self.account_dir(address) / "index.sqlite3"

    # The saved sign-in: Google's refresh token, in a file only this user can read, as tools such as
    # gcloud keep theirs. The system keychain would ask for a password whenever the Python program changes.

    def _sign_in_file(self, address: str) -> Path:
        return self.account_dir(address) / "sign-in.json"

    def refresh_token(self, address: str) -> str | None:
        """The saved sign-in, or None if there is none or it can't be read, so the person signs in again."""
        try:
            return json.loads(self._sign_in_file(address).read_text())["refresh_token"]
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as error:
            log.warning("A saved sign-in couldn't be read: %s", type(error).__name__)
            return None

    def save_refresh_token(self, address: str, refresh_token: str) -> None:
        write_private(self._sign_in_file(address), json.dumps({"refresh_token": refresh_token}).encode())

    def delete_refresh_token(self, address: str) -> None:
        file = self._sign_in_file(address)
        try:
            _when_free(lambda: file.unlink(missing_ok=True))
        except PermissionError:
            file.write_bytes(b"")  # Windows may allow this while something else is reading it

    def load_settings(self) -> Settings:
        """The settings, with every account that has data here, even if the settings were lost or are from
        when the app had only one account and didn't list it."""
        current, listed = None, []
        try:
            saved = json.loads((self.root / "settings.json").read_text())
            current, listed = saved.get("current_account"), list(saved.get("accounts", []))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError, TypeError) as error:
            log.warning("The settings couldn't be read: %r", error)
        with_data = [file.parent.name for file in sorted(self.root.glob("accounts/*/key.json"))]
        accounts: dict[str, str] = {}  # one for each folder, whose name is in lower case
        for address in (*listed, current, *with_data):
            if address and isinstance(address, str):
                accounts.setdefault(address.lower(), address)
        first = next(iter(accounts.values()), None)
        shown = accounts.get(current.lower(), first) if isinstance(current, str) else first
        return Settings(shown, list(accounts.values()))

    def clear_unfinished(self) -> None:
        """Delete what is left of files being written when the app was cut off. Some hold sign-ins."""
        for pattern in ("*.tmp", "accounts/*/*.tmp"):
            for path in self.root.glob(pattern):
                with contextlib.suppress(OSError):
                    path.unlink()

    def save_settings(self, settings: Settings) -> None:
        write_private(self.root / "settings.json", json.dumps(settings.__dict__, indent=2).encode())
