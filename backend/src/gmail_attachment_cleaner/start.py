"""The start command: `uv run --project backend start`, from the repo folder.

Builds the interface if its code changed, starts the server, and opens the browser. If the app is already
running, it only opens the browser.
"""

import argparse
import hashlib
import json
import logging
import logging.handlers
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import IO

import requests
import uvicorn

from . import APP_NAME
from .core import Core
from .gmail import send_to_google
from .google import RealGoogle
from .imap import ImapMailbox
from .server import Broadcaster, ServerConfig, create_app
from .storage import Storage, default_data_dir, hold, write_private

log = logging.getLogger(__name__)

REPO = Path(__file__).resolve().parents[3]
FRONTEND = REPO / "frontend"
DIST = FRONTEND / "dist"
BUILD_HASH = DIST / ".build-hash"
DEFAULT_PORT = 8765
CLOSING_TAKES = 200  # seconds, at most: a request to Gmail may take two minutes to fail
VITE_ORIGINS = ["http://127.0.0.1:5173", "http://localhost:5173"]
README = REPO / "README.md"


def main() -> None:
    parser = argparse.ArgumentParser(prog="start", description=f"Start {APP_NAME}.")
    parser.add_argument(
        "--dev",
        action="store_true",
        help="for developers: don't build the interface; use the Vite dev server (npm run dev)",
    )
    parser.add_argument("--no-browser", action="store_true", help="don't open the browser")
    args = parser.parse_args()

    storage = Storage(default_data_dir())
    _set_up_logging(storage.log_dir)
    app_url = "http://127.0.0.1:5173" if args.dev else None

    lock, running = _only_copy(storage)
    if running:
        port, token = running
        print(f"{APP_NAME} is already running. Opening it in your browser.")
        _open_browser(app_url or f"http://127.0.0.1:{port}", token, args.no_browser)
        return
    if lock is None:
        raise SystemExit(f"{APP_NAME} is still closing. Wait a minute, then start it again.")

    if not args.dev:
        build_interface()

    sock = _bind()
    port = sock.getsockname()[1]
    token = secrets.token_urlsafe(32)
    config = ServerConfig(
        port=port,
        token=token,
        static_dir=None if args.dev else DIST,
        app_url=f"{app_url}/" if app_url else "/",
        extra_origins=VITE_ORIGINS if args.dev else [],
    )
    broadcaster = Broadcaster()
    core = Core(
        storage,
        RealGoogle(),
        ImapMailbox,
        send_to_google,
        notify=broadcaster.notify,
        publish=broadcaster.publish,
    )
    # An open page keeps its event stream open forever, so stopping must not wait for it to close.
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(core, config, broadcaster),
            log_config=None,  # its errors go to the app's log, not only to the window it was started in
            log_level="warning",
            timeout_graceful_shutdown=2,
        )
    )

    write_private(
        storage.running_file, json.dumps({"port": port, "token": token, "pid": os.getpid()}).encode()
    )
    try:

        def open_when_ready():
            while not server.started:
                time.sleep(0.1)
            print(f"{APP_NAME} is running at http://127.0.0.1:{port}")
            print("Keep this window open while you use the app. To stop it, press Ctrl+C.")
            _open_browser(app_url or f"http://127.0.0.1:{port}", token, args.no_browser)

        threading.Thread(target=open_when_ready, daemon=True).start()
        log.info("Starting on port %d", port)
        server.run(sockets=[sock])
    finally:
        storage.running_file.unlink(missing_ok=True)
        log.info("Stopped")
        lock.close()


def _set_up_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        log_dir / "app.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


def _running_instance(storage: Storage) -> tuple[int, str] | None:
    """The port and token of a copy of the app that is already running, if any."""
    try:
        running = json.loads(storage.running_file.read_text())
        response = requests.get(f"http://127.0.0.1:{running['port']}/api/health", timeout=2)
        if response.ok and response.json().get("pid") == running["pid"]:
            return running["port"], running["token"]
    except OSError, ValueError, KeyError, requests.RequestException:
        pass
    return None


def _only_copy(storage: Storage, longest: float = CLOSING_TAKES) -> tuple[IO | None, tuple[int, str] | None]:
    """Make this the only copy of the app that works on the mailbox. Returns the lock that says so, or how to
    reach the copy already running, or neither if one is taking too long to close.

    A copy that was just stopped may still be finishing an email, which another must not touch.
    """
    began = time.monotonic()
    told = False
    while True:
        if running := _running_instance(storage):
            return None, running
        if lock := hold(storage.lock_file):
            return lock, None
        if time.monotonic() - began > longest:
            return None, None
        if not told:
            print(f"Waiting for {APP_NAME} to finish what it was doing. This can take a few minutes.")
            told = True
        time.sleep(0.5)


def _bind() -> socket.socket:
    """A socket on this computer only, on the usual port if it's free."""
    for port in (DEFAULT_PORT, 0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform != "win32":
                # Otherwise the port counts as taken for a while after the app closes. On Windows it doesn't,
                # and this would let two programs share it.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
            return sock
        except OSError:
            sock.close()
    raise SystemExit("Couldn't start: no free port on this computer.")


def _open_browser(base_url: str, token: str, skip: bool) -> None:
    url = f"{base_url}/api/session?token={token}"
    if skip:
        print(f"Open this address in your browser: {url}")
    else:
        webbrowser.open(url)


# Building the interface


def build_interface() -> None:
    """Build the interface if its code or libraries changed since the last build."""
    wanted = _interface_hash()
    if BUILD_HASH.exists() and BUILD_HASH.read_text() == wanted:
        return
    fnm = shutil.which("fnm")
    if not fnm:
        raise SystemExit(
            "The app needs a tool called fnm to prepare its interface, and it isn't installed.\n"
            f"The README explains how to install it: {README}"
        )
    print("Preparing the app's interface. The first time takes a few minutes.")
    version = (FRONTEND / ".node-version").read_text().strip()
    _run([fnm, "install", version])
    npm = "npm.cmd" if sys.platform == "win32" else "npm"
    # The packages run on the computer that holds the Gmail sign-in. So users get only those that the build
    # needs, and none may run code while it is installed. A developer who has the test tools keeps them.
    install = ["ci", "--ignore-scripts", "--no-audit", "--no-fund"]
    if not (FRONTEND / "node_modules" / "vitest").exists():
        install.append("--omit=dev")
    _run([fnm, "exec", f"--using={version}", "--", npm, *install])
    _run([fnm, "exec", f"--using={version}", "--", npm, "run", "bundle"])
    BUILD_HASH.write_text(wanted)


def _interface_hash() -> str:
    digest = hashlib.sha256()
    names = [
        "package.json",
        "package-lock.json",
        ".node-version",
        "index.html",
        "vite.config.ts",
        "tsconfig.json",
        "tsconfig.app.json",
        "tsconfig.node.json",
    ]
    files = [FRONTEND / name for name in names] + sorted(
        path for folder in ("src", "public") for path in (FRONTEND / folder).rglob("*") if path.is_file()
    )
    for path in files:
        if path.exists():
            digest.update(path.relative_to(FRONTEND).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def _run(command: list[str]) -> None:
    result = subprocess.run(command, cwd=FRONTEND)
    if result.returncode != 0:
        raise SystemExit(f"Preparing the interface failed while running: {' '.join(command[1:])}")
