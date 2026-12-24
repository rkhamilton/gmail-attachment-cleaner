"""Saving emails' files to a folder on the person's computer. A run and the preview both use it."""

import contextlib
import errno
import hashlib
import logging
import os
import shutil
import subprocess
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Literal

from .files import mark_as_downloaded, safe_name
from .options import Options

if sys.platform == "darwin":
    import fcntl

log = logging.getLogger(__name__)

SPARE = 1_000_000_000  # bytes a run leaves free on the disk
SENT_BY_ME = "Sent by me"
_FAILED = (errno.ENOSPC, errno.EDQUOT, errno.EIO)  # a drive failed to keep something. Others: it can't
_lock = threading.Lock()  # a run and the preview may choose the same name at the same moment

type Why = Literal["disk_full", "folder_gone", "no_room"]  # the last is about the app's own folder


class DiskProblem(Exception):
    """Nothing can be saved for now, whatever the email."""

    def __init__(self, why: Why):
        super().__init__(why)
        self.why: Why = why


def disk_problem(error: OSError) -> DiskProblem:
    full = error.errno in (errno.ENOSPC, errno.EDQUOT) or getattr(error, "winerror", None) in (39, 112)
    return DiskProblem("disk_full" if full else "folder_gone")


def check_room(options: Options, size: int) -> None:
    """Raise DiskProblem unless the folder is there, with room for this many bytes and some to spare."""
    folder = options.save_folder()
    if options.folder and not folder.is_dir():
        raise DiskProblem("folder_gone")
    there = next((path for path in (folder, *folder.parents) if path.is_dir()), None)
    if there is None:
        raise DiskProblem("folder_gone")
    try:
        if shutil.disk_usage(there).free < size + SPARE:
            raise DiskProblem("disk_full")
    except OSError as error:
        raise disk_problem(error) from error


def save(options: Options, sender: str, sent: bool, date: datetime, name: str, data: bytes) -> Path:
    """Save a file in its sender's folder, and return where it is. Never writes over another file.

    When this returns, the file is on the disk and has been read back. A file with the same contents that is
    in the sender's folder already counts as this one. `sent` if the person sent the email.
    """
    folder = options.save_folder()
    sender = SENT_BY_ME if sent else sender or "Unknown sender"
    try:
        # A folder the person chose may be on a drive that isn't connected: don't make another in its place.
        if options.folder and not folder.is_dir():
            raise DiskProblem("folder_gone")
        folder = folder / safe_name(sender.replace("/", "_").replace("\\", "_"))
        folder.mkdir(parents=True, exist_ok=True)
        with _lock:
            return _same(folder, data) or _write(folder, date, name, data)
    except OSError as error:
        log.warning("Couldn't save a file: %r", error)
        raise disk_problem(error) from error


def _same(folder: Path, data: bytes) -> Path | None:
    for path in sorted(folder.iterdir()):
        if path.suffix != ".part" and is_there(path, len(data)) and path.read_bytes() == data:
            return path
    return None


def _write(folder: Path, date: datetime, name: str, data: bytes) -> Path:
    temporary = folder / f".{uuid.uuid4().hex}.part"
    try:
        with temporary.open("wb") as file:
            file.write(data)
            file.flush()
            _flush(file.fileno())
        if temporary.read_bytes() != data:
            raise OSError("a file read back from the disk was different")
        mark_as_downloaded(temporary)
        with contextlib.suppress(OSError, OverflowError, ValueError):  # a date the disk can't hold
            os.utime(temporary, (date.timestamp(), date.timestamp()))
        path = _claim(folder, f"{date.astimezone():%Y-%m-%d} {safe_name(name)}")
        try:
            temporary.replace(path)
            _keep_names(folder)
            _keep_names(folder.parent)  # the sender's folder may be new
        except OSError:
            path.unlink(missing_ok=True)  # or the next try would take it for saved
            raise
        return path
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)


def _keep_names(folder: Path) -> None:
    """Put the names in a folder on the disk, or a power cut could lose one whose contents are there."""
    if sys.platform == "win32":  # which can't do this for a folder, and records names in its journal
        return
    try:
        descriptor = os.open(folder, os.O_RDONLY)
        try:
            _flush(descriptor)
        finally:
            os.close(descriptor)
    except OSError as error:
        if error.errno in _FAILED:
            raise


def _flush(descriptor: int) -> None:
    """Have the drive itself keep what was written, so that a power cut can't lose it."""
    if sys.platform == "darwin":
        # A Mac's fsync only hands the data to the drive, which may still hold it in its own memory.
        try:
            fcntl.fcntl(descriptor, fcntl.F_FULLFSYNC)
            return
        except OSError as error:
            if error.errno in _FAILED:
                raise
    os.fsync(descriptor)


def _claim(folder: Path, name: str) -> Path:
    """Take a name no other file has, by making an empty file that only one program can make."""
    wanted = Path(name)
    number = 1
    while True:
        path = folder / (name if number == 1 else f"{wanted.stem} ({number}){wanted.suffix}")
        try:
            path.open("x").close()
            return path
        except FileExistsError:
            number += 1


def is_there(path: Path, size: int, sha256: str | None = None) -> bool:
    """Whether a file is there and has this size, and these contents if their SHA-256 is given."""
    try:
        if not path.is_file() or path.stat().st_size != size:
            return False
        if sha256 is None:
            return True
        with path.open("rb") as file:
            return hashlib.file_digest(file, "sha256").hexdigest() == sha256
    except OSError:
        return False


_ASK_MACOS = """tell me to activate
POSIX path of (choose folder with prompt "Choose where to save files from your emails")"""
_ASK_WINDOWS = """
Add-Type -AssemblyName System.Windows.Forms
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$window = New-Object System.Windows.Forms.Form -Property @{TopMost = $true}
$ask = New-Object System.Windows.Forms.FolderBrowserDialog
$ask.Description = 'Choose where to save files from your emails'
if ($ask.ShowDialog($window) -eq 'OK') { $ask.SelectedPath }
"""


def ask_for_folder() -> Path | None:
    """Open the computer's own window for choosing a folder. None if the person cancels."""
    if sys.platform == "win32":
        command = ["powershell", "-NoProfile", "-STA", "-Command", _ASK_WINDOWS]
    else:
        command = ["osascript", "-e", _ASK_MACOS]
    try:
        answer = subprocess.run(command, capture_output=True, encoding="utf-8", timeout=600, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        log.warning("Couldn't ask for a folder: %r", error)
        return None
    chosen = answer.stdout.strip()
    return Path(chosen) if answer.returncode == 0 and chosen else None
