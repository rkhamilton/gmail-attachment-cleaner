"""Where the app keeps its files, and the app-wide settings."""

import json
import os
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_data_dir

from . import APP_NAME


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
    os.replace(temporary, path)


@dataclass
class Settings:
    current_account: str | None = None
    # Set when Google withdrew the sign-in, so the app asks the person to sign in again.
    sign_in_expired: bool = False


class Storage:
    def __init__(self, root: Path):
        self.root = root

    @property
    def pending_key_file(self) -> Path:
        """A key chosen before any account has signed in with it."""
        return self.root / "pending-key.json"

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
        return Settings(**json.loads(path.read_text()))

    def save_settings(self, settings: Settings) -> None:
        write_private(self.root / "settings.json", json.dumps(settings.__dict__, indent=2).encode())
