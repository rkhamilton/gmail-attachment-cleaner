"""The app with Google and Gmail replaced by fakes, for the interface's whole-app tests (Playwright).

    uv run python -m tests.e2e_server --port 8799
    uv run python -m tests.e2e_server --port 8798 --signed-in

Google's sign-in page is skipped: "Sign in with Google" comes straight back to the app, signed in to the
account the key belongs to. There are two.
With --signed-in, the app starts already signed in to a mailbox of a few thousand varied emails,
received and sent, with pictures that carry camera previews.
"""

import argparse
import base64
import json
import os
import random
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import uvicorn

from gmail_attachment_cleaner.core import Core
from gmail_attachment_cleaner.google import PendingSignIn
from gmail_attachment_cleaner.imap import MessageDetails
from gmail_attachment_cleaner.server import Broadcaster, ServerConfig, create_app
from gmail_attachment_cleaner.storage import Settings, Storage

from .fakes import ADDRESS, KEY_FILE, FakeGmail, FakeGoogle, message
from .pictures import jpeg, photo
from .videos import video

TOKEN = "e2e-token"
DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
MB = 1_000_000

PEOPLE = [
    ("Mom", "linda@familymail.com"),
    ("Lakeside Photo Club", "share@lakesidephoto.org"),
    ("Coach Rivera", "coach@westvalleysoccer.org"),
    ("Sarah Chen", "sarah.chen@gmail.com"),
    ("Greenway Realty", "docs@greenwayrealty.com"),
    ("Uncle Jim", "jim.porter@gmail.com"),
    ("Harbor Insurance", "statements@harborins.com"),
    ("", "noreply@school.example.org"),
]
ME = ("Pat Example", ADDRESS)
LABELS = ["Family", "Receipts", "Travel", "Work"]
SUBJECTS = ["Photos from Sunday", "Birthday party", "Scans", "Trip", "Documents", "Video", "Report", "Hello"]


SECOND = "second@example.com"
SECOND_KEY = "second.apps.googleusercontent.com"  # the client ID in the second account's key


class SignInAtOnce(FakeGoogle):
    """A key signs in to the account it belongs to, and that account's address is its access token."""

    def authorization_url(self, key, redirect_uri, state, code_challenge, account):
        return f"{redirect_uri}?state={state}&code=fake-code"

    def exchange_code(self, key, code, redirect_uri, code_verifier):
        return PendingSignIn(key, "refresh-token", self.access_token(key, "refresh-token"))

    def address(self, access_token):
        return access_token

    def access_token(self, key, refresh_token):
        return SECOND if key.client_id == SECOND_KEY else ADDRESS


def stored(data: bytes) -> bytes:
    encoded = base64.b64encode(data)
    return b"\r\n".join(encoded[i : i + 76] for i in range(0, len(encoded), 76))


def mailbox(count: int) -> FakeGmail:
    """A varied mailbox. The same few pictures are shared, so it stays small in memory."""
    rng = random.Random(7)
    pictures = [stored(photo(2400, 1800, preview=True)) for _ in range(3)] + [stored(jpeg(300, 200))]
    film = stored(video("640x480"))
    messages: list[MessageDetails] = []
    contents: dict[int, dict[str, bytes]] = {}
    start = datetime(2012, 1, 1, tzinfo=UTC)
    for uid in range(1, count + 1):
        sent = rng.random() < 0.2
        files = []
        for _ in range(rng.choice([1, 1, 2, 3, 5])):
            kind = rng.choices(["picture", "video", "document", "other"], [6, 1, 2, 1])[0]
            n = len(files)
            if kind == "picture":
                files.append((f"IMG_{uid:04d}_{n}.jpg", "image/jpeg", rng.randint(200_000, 6 * MB)))
            elif kind == "video":
                files.append((f"clip_{uid}.mov", "video/quicktime", rng.randint(5 * MB, 24 * MB)))
            elif kind == "document":
                files.append((f"statement_{uid}.pdf", "application/pdf", rng.randint(50_000, 3 * MB)))
            else:
                files.append((f"archive_{uid}.zip", "application/zip", rng.randint(100_000, 9 * MB)))
        labels = ["\\Sent"] if sent else ["\\Inbox"]
        if rng.random() < 0.3:
            labels.append(rng.choice(LABELS))
        to = [rng.choice(PEOPLE), rng.choice(PEOPLE)][: rng.choice([1, 2])] if sent else [ME]
        details = message(
            uid,
            files=files,
            size=sum(size * 78 // 57 for _, _, size in files) + 20_000,
            labels=labels,
            sender=ME if sent else rng.choice(PEOPLE),
            to=to,
            subject=f"{rng.choice(SUBJECTS)} {uid}",
            date=start + timedelta(hours=uid * 37 + rng.randint(0, 30)),
            thread=uid - 1 if uid % 25 == 0 else uid,  # some replies carry the same files again
        )
        messages.append(details)
        contents[uid] = {
            "1": f"Hi! Here are the files from {details.subject.lower()}. Love, everyone".encode()
        }
        for attachment in details.attachments:
            if attachment.content_type == "image/jpeg":
                contents[uid][attachment.part] = pictures[uid % len(pictures)]
            elif attachment.content_type == "video/quicktime":
                contents[uid][attachment.part] = film
            else:
                contents[uid][attachment.part] = stored(b"%PDF-1.4 a test file")
        if uid % 25 == 0:  # the reply repeats the files of the message before it
            messages[-1].attachments = list(messages[-2].attachments)
            messages[-1].size = messages[-2].size
            contents[uid] = {**contents[uid - 1], "1": contents[uid]["1"]}
    gmail = FakeGmail(messages)
    gmail.contents = contents
    return gmail


def signed_in(storage: Storage) -> None:
    """Leave the app as if the person had already signed in."""
    storage.key_file(ADDRESS).parent.mkdir(parents=True, exist_ok=True)
    storage.key_file(ADDRESS).write_bytes(KEY_FILE)
    storage.save_refresh_token(ADDRESS, "refresh-token")
    storage.save_settings(Settings(current_account=ADDRESS))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8799)
    parser.add_argument("--signed-in", action="store_true")
    args = parser.parse_args()

    storage = Storage(Path(tempfile.mkdtemp(prefix="gac-e2e-")))
    os.environ["HOME"] = os.environ["USERPROFILE"] = str(storage.root / "home")  # where files are saved
    if args.signed_in:
        gmail = mailbox(3000)
        gmail.on_request = lambda name, request: time.sleep(0.15)  # slow enough to see progress
        signed_in(storage)
    else:
        gmail = FakeGmail([message(uid, attachments=1 + uid % 3, size=1_000_000) for uid in range(1, 1501)])
        gmail.on_fetch = lambda: time.sleep(0.3)  # slow enough to see progress
    accounts = {ADDRESS: gmail, SECOND: mailbox(20)}
    broadcaster = Broadcaster()
    core = Core(
        storage,
        SignInAtOnce(),
        lambda address, token: accounts[address].open(address, token),
        lambda request: accounts[request.token].send(request),
        notify=broadcaster.notify,
        publish=broadcaster.publish,
    )
    config = ServerConfig(port=args.port, token=TOKEN, static_dir=DIST)
    print(json.dumps({"data": str(storage.root)}), flush=True)
    uvicorn.run(create_app(core, config, broadcaster), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
