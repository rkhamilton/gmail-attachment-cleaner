"""The report a person can save and attach to a GitHub issue: what the app was doing, and its latest log.

It becomes public, so nothing in it may say whose email this is or what is in it. The app's own log messages
hold no such thing, but errors from Python and its libraries can quote a file, a folder or a part of an email.
"""

import logging
import platform
import re
import subprocess
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from . import APP_NAME
from .core import AppState
from .report import all_accounts
from .storage import Storage

log = logging.getLogger(__name__)

LINES = 400  # the most of the log to include

_ADDRESS = re.compile(r"""[^\s<>()'"=:,;]+@[^\s<>()'"=:,;]+""")
# Text in quotes, or from a quote to the end if it was cut short. Not the apostrophe in "couldn't".
_QUOTED = re.compile(r"""(?<![A-Za-z0-9])b?(['"])((?:\\.|(?!\1).)*)(?:\1|$)""")
_PATH = re.compile(r"(?<![\w.])(?:[A-Za-z]:\\|~?/)\S.*")  # to the end of the line: folders can hold spaces
_CODE_FILE = re.compile(r'^(\s*File )"([^"]*)"(, line \d+.*)$')
_TYPES = {"NoneType", "bytes", "dict", "float", "int", "list", "object", "set", "str", "tuple"}


def problem_report(storage: Storage, state: AppState) -> str:
    return "\n".join(
        [
            f"{APP_NAME}: problem report",
            f"Saved {datetime.now(UTC):%Y-%m-%d %H:%M} UTC",
            "",
            f"Version: {version('gmail-attachment-cleaner')}, {_commit()}",
            f"System: {platform.system()} {platform.release()}, {platform.machine()}",
            f"Python: {platform.python_version()}",
            *_doing(state),
            "",
            "--- Latest log ---",
            *without_private(_latest_log(storage.log_dir)),
            "",
            "--- Counts and sizes ---",
            _counts(storage),
        ]
    )


def _commit() -> str:
    """Which code this is: people run the app from a clone, so its version number says little."""
    try:
        ran = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).parent,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        return f"commit {ran.stdout.strip()}"
    except OSError, subprocess.SubprocessError:
        return "commit unknown"


def _doing(state: AppState) -> list[str]:
    said = {
        "Page": state.view,
        "Accounts": len(state.accounts),
        "Sign-in problem": state.sign_in_problem,
        "Checking Gmail": state.scan and state.scan.phase,
        "Cleaning": state.run and f"{state.run.kind}, {state.run.phase}",
        "Last cleaning ended": state.run_ended and state.run_ended.ended,
        "Paused by Gmail until": state.paused_until,
    }
    return [f"{name}: {value}" for name, value in said.items() if value is not None]


def _latest_log(folder: Path) -> list[str]:
    lines: list[str] = []
    for name in ("app.log.1", "app.log"):  # the log starts a new file when it gets long
        try:
            lines += (folder / name).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
    return lines[-LINES:]


def _counts(storage: Storage) -> str:
    try:
        return all_accounts(storage.root)
    except Exception as error:  # the log matters more, and an account's data may be what is wrong
        log.exception("The counts couldn't be added to a problem report")
        return f"Not available: {type(error).__name__}"


def without_private(lines: list[str]) -> list[str]:
    """Log lines without email addresses, paths, or anything in quotes, apart from the app's own code."""
    cleaned, code = [], False
    for line in lines:
        if file := _CODE_FILE.match(line):
            code = True
            cleaned.append(f'{file[1]}"{_code_file(file[2])}"{file[3]}')
        elif code and line.startswith("    "):
            cleaned.append(line)  # the line of code that a traceback shows
        else:
            code = False
            line = _QUOTED.sub(lambda m: m[0] if m[2] in _TYPES else "(removed)", line)
            cleaned.append(_PATH.sub("(path)", _ADDRESS.sub("(address)", line)))
    return cleaned


def _code_file(path: str) -> str:
    """Where some code is, without the folders above it, which can hold the person's name."""
    parts = re.split(r"[\\/]", path)
    for root in ("site-packages", "src"):
        if root in parts:
            return "/".join(parts[len(parts) - parts[::-1].index(root) :])
    return parts[-1]
