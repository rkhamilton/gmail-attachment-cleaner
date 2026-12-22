"""Where the app keeps its files, and the app-wide settings."""

import json
import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import IO

from platformdirs import user_data_dir

from . import APP_NAME

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


def default_data_dir() -> Path:
    """The app-data folder. GAC_DATA_DIR overrides it, for development and tests."""
    override = os.environ.get("GAC_DATA_DIR")
    return Path(override) if override else Path(user_data_dir(APP_NAME, appauthor=False))


def write_private(path: Path, data: bytes) -> None:
    """Write a file that only this user can read, replacing it in one step.

    Windows ignores the mode, but the app-data folder is in the user's profile, which only they can read.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())  # so a power cut leaves the old file or the new one, never an empty one
    os.replace(temporary, path)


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
        path = self._sign_in_file(address)
        return json.loads(path.read_text())["refresh_token"] if path.exists() else None

    def save_refresh_token(self, address: str, refresh_token: str) -> None:
        write_private(self._sign_in_file(address), json.dumps({"refresh_token": refresh_token}).encode())

    def delete_refresh_token(self, address: str) -> None:
        self._sign_in_file(address).unlink(missing_ok=True)

    def load_settings(self) -> Settings:
        path = self.root / "settings.json"
        if not path.exists():
            return Settings()
        saved, known = json.loads(path.read_text()), {field.name for field in fields(Settings)}
        settings = Settings(**{name: value for name, value in saved.items() if name in known})
        # Settings from when the app had only one account don't list it.
        if settings.current_account and settings.current_account not in settings.accounts:
            settings.accounts.append(settings.current_account)
        return settings

    def save_settings(self, settings: Settings) -> None:
        write_private(self.root / "settings.json", json.dumps(settings.__dict__, indent=2).encode())
