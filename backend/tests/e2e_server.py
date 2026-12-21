"""The app with Google and Gmail replaced by fakes, for the interface's whole-app tests (Playwright).

    uv run python -m tests.e2e_server --port 8799

Google's sign-in page is skipped: "Sign in with Google" comes straight back to the app, signed in.
"""

import argparse
import tempfile
import time
from pathlib import Path

import uvicorn

from gmail_attachment_cleaner.core import Core
from gmail_attachment_cleaner.server import Broadcaster, ServerConfig, create_app
from gmail_attachment_cleaner.storage import Storage

from .fakes import FakeGmail, FakeGoogle, FakeSavedSignIns, message

TOKEN = "e2e-token"
DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


class SignInAtOnce(FakeGoogle):
    def authorization_url(self, key, redirect_uri, state, code_challenge):
        return f"{redirect_uri}?state={state}&code=fake-code"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8799)
    args = parser.parse_args()

    gmail = FakeGmail([message(uid, attachments=1 + uid % 3, size=1_000_000) for uid in range(1, 1501)])
    gmail.on_fetch = lambda: time.sleep(0.3)  # slow enough to see progress
    broadcaster = Broadcaster()
    core = Core(
        Storage(Path(tempfile.mkdtemp(prefix="gac-e2e-"))),
        SignInAtOnce(),
        FakeSavedSignIns(),
        gmail.open,
        notify=broadcaster.notify,
    )
    config = ServerConfig(port=args.port, token=TOKEN, static_dir=DIST)
    uvicorn.run(create_app(core, config, broadcaster), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
