"""Running the ffmpeg that comes with the app, to check or convert a file from a stranger."""

import logging
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import imageio_ffmpeg

log = logging.getLogger(__name__)

LOOK_EVERY = 0.25  # seconds between checks that the person hasn't pressed Stop or closed the app
THREADS = str(max(1, (os.cpu_count() or 2) // 2))  # so the computer can still be used


class Failed(Exception):
    """It found something wrong with the file, or couldn't do what it was asked."""


class TooSlow(Exception):
    pass


def run(
    file: Path,
    reading: list[str],
    arguments: list[str],
    *,
    seconds: float,
    check: Callable[[], None] = lambda: None,
    say: str = "error",
) -> str:
    """Have ffmpeg read a file, and return what it said.

    `reading` says how to read the file, with its format, so that ffmpeg never goes by what the file looks
    like. Raises Failed or TooSlow. `check` is called often, and what it raises ends the work. An OSError or
    RuntimeError means that ffmpeg couldn't be run at all.
    """
    command = [
        *(imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-nostdin", "-nostats", "-loglevel", say),
        *("-y", "-xerror"),  # stop at the first thing wrong, rather than leave it out
        # The file is from a stranger: it's read only as what the app says, and can't name others to open.
        *("-threads", THREADS, "-protocol_whitelist", "file", *reading, "-i", str(file)),
        *arguments,
    ]
    # Counted in looks, not read from a clock: on Windows, the clock goes on while the computer sleeps, and a
    # good file would seem to take too long.
    waited = 0.0
    with tempfile.TemporaryFile() as said:
        # On Windows, these keep it at a low priority and without a window of its own.
        flags = [getattr(subprocess, name, 0) for name in ("BELOW_NORMAL_PRIORITY_CLASS", "CREATE_NO_WINDOW")]
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=said,
            stderr=said,
            creationflags=sum(flags),
            # Ctrl+C, which stops the app, would otherwise stop ffmpeg too, and the file would seem damaged.
            # On Windows, not having a window prevents that.
            process_group=None if sys.platform == "win32" else 0,
        )
        try:
            if hasattr(os, "setpriority"):
                # Never higher than the app's own, which the system refuses. A short job may be over already.
                with suppress(ProcessLookupError):
                    os.setpriority(os.PRIO_PROCESS, process.pid, max(10, os.getpriority(os.PRIO_PROCESS, 0)))
            while True:
                try:
                    failed = process.wait(LOOK_EVERY)
                    break
                except subprocess.TimeoutExpired:
                    check()
                    waited += LOOK_EVERY
                    if waited > seconds:
                        raise TooSlow() from None
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        said.seek(0)
        words = said.read().decode("utf-8", "replace")
    if failed:
        log.info("ffmpeg stopped with code %d", failed)
        raise Failed()
    return words
