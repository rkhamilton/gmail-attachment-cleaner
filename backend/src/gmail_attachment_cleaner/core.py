"""What the app is doing, and the actions the interface can take. The web server is a thin layer over this."""

import json
import logging
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from .browse import Index
from .database import open_database
from .files import Files, clear_temporary_folder
from .gmail import Gmail, Send
from .google import (
    Google,
    Key,
    NetworkError,
    PendingSignIn,
    SignInExpired,
    SignInProblem,
    SignInProblemCode,
    new_pkce,
)
from .history import Savings, savings
from .imap import Mailbox
from .marks import Marks, Review, review
from .previews import Preview, Previews
from .reader import GmailReader, PauseFile, ReaderClosed
from .runner import CantRun, RunEnded, Runner, RunProgress
from .scan import Scanner, ScanProgress, Totals, Turns, totals
from .storage import Storage, write_private

log = logging.getLogger(__name__)

# Running the queue changes real mailboxes, so it stays off until its checks with the test account pass.
# See "With the test account" in docs/plans/stage-4-removing/spec.md.
RUNS_ALLOWED = False

type View = Literal["setup", "sign_in_again", "scanning", "browse"]
type OpenMailbox = Callable[[str, str], Mailbox]  # (address, access token) to an open All Mail folder


@dataclass(frozen=True)
class AppState:
    view: View
    key_added: bool
    account: str | None
    sign_in_problem: SignInProblemCode | None
    scan: ScanProgress | None
    totals: Totals | None
    review: Review | None = None
    # Gmail throttled the account recently: nothing is read from it until then.
    paused_until: datetime | None = None
    # The list reached the app's own daily download limit: no new thumbnails until then.
    thumbnails_resume: datetime | None = None
    runs_allowed: bool = False
    run: RunProgress | None = None  # a run or an undo in progress
    run_ended: RunEnded | None = None  # how the latest one ended, until the person has seen it
    savings: Savings | None = None


@dataclass(frozen=True)
class _Flow:
    key: Key
    code_verifier: str
    redirect_uri: str


class NotSignedIn(Exception):
    pass


class Account:
    """A signed-in account: its index, its one connection to Gmail, and what reads from it."""

    def __init__(
        self,
        address: str,
        storage: Storage,
        open_mailbox: Callable[[], Mailbox],
        notify: Callable[[], None],
        publish: Callable[[list[Preview]], None],
        on_sign_in_expired: Callable[[], None],
        send: Send,
        access_token: Callable[[], str],
    ):
        folder = storage.account_dir(address)
        self.address = address
        self.engine = open_database(storage.database_file(address))
        self.reader = GmailReader(open_mailbox, PauseFile(folder / "gmail-pause.json"), on_change=notify)
        self.marks = Marks(self.engine, on_change=notify)
        self.index = Index(self.engine, address, self.marks)
        self.files = Files(self.engine, self.reader, folder, on_preview=publish)
        self.previews = Previews(
            self.engine,
            self.reader,
            folder / "thumbnails",
            publish,
            on_sign_in_expired=on_sign_in_expired,
            busy=lambda: self.runner.progress is not None,
            on_change=notify,
        )
        turns = Turns()
        self._closing = threading.Event()
        self.gmail = Gmail(send, access_token, folder, on_change=notify, sleep=self._sleep)
        self.runner = Runner(
            self.engine,
            self.reader,
            self.gmail,
            self.marks,
            turns,
            on_change=notify,
            on_sign_in_expired=on_sign_in_expired,
            on_undone=lambda: self.scanner.start(),
        )
        self.scanner = Scanner(
            self.engine,
            self.reader,
            on_change=notify,
            on_sign_in_expired=on_sign_in_expired,
            on_finished=self._scanned,
            turns=turns,
        )

    def _sleep(self, seconds: float) -> None:
        if self._closing.wait(seconds):
            raise ReaderClosed()

    def _scanned(self) -> None:
        self.runner.look_in_trash()
        self.files.tidy()

    def start(self) -> None:
        self.files.tidy()
        self.previews.start()
        self.runner.open()
        self.scanner.start()

    def close(self) -> None:
        """Stop using Gmail. Called from the scan's, previews' or run's own thread, that one just finishes."""
        self._closing.set()
        self.reader.close()
        self.runner.close()
        self.previews.stop()
        self.scanner.stop()
        self.engine.dispose()


class Core:
    def __init__(
        self,
        storage: Storage,
        google: Google,
        open_mailbox: OpenMailbox,
        send: Send,
        notify: Callable[[], None] = lambda: None,
        publish: Callable[[list[Preview]], None] = lambda previews: None,
        runs_allowed: bool = RUNS_ALLOWED,
    ):
        self.storage = storage
        self.google = google
        self.open_mailbox = open_mailbox
        self.send = send
        self.runs_allowed = runs_allowed
        self.notify = notify
        self.publish = publish  # sends rows' new text and thumbnails to the interface
        self.sign_in_problem: SignInProblemCode | None = None
        self._flows: dict[str, _Flow] = {}  # sign-ins in progress, by OAuth state
        self._pending: PendingSignIn | None = None  # a sign-in waiting for the Gmail API to be enabled
        self._account: Account | None = None
        self._lock = threading.RLock()

    # Starting and stopping

    def startup(self) -> None:
        """Pick up the saved sign-in, and check for new emails."""
        clear_temporary_folder()  # files opened in the computer's apps last time
        address = self.storage.load_settings().current_account
        if address and self.storage.refresh_token(address):
            self._open_account(address)

    def shutdown(self) -> None:
        self._close_account()

    def _open_account(self, address: str) -> None:
        self._close_account()
        account = Account(
            address,
            self.storage,
            open_mailbox=lambda: self._mailbox(address),
            notify=self.notify,
            publish=self.publish,
            on_sign_in_expired=lambda: self._sign_in_expired(address),
            send=self.send,
            access_token=lambda: self._access_token(address),
        )
        self._account = account
        account.start()

    def _close_account(self) -> None:
        account, self._account = self._account, None
        if account:
            account.close()

    def account(self) -> Account:
        """The signed-in account. Raises NotSignedIn if there isn't one."""
        account = self._account
        if account is None:
            raise NotSignedIn()
        return account

    def _mailbox(self, address: str) -> Mailbox:
        return self.open_mailbox(address, self._access_token(address))

    def _access_token(self, address: str) -> str:
        refresh_token = self.storage.refresh_token(address)
        if not refresh_token:
            raise SignInExpired()
        key = Key.parse(self.storage.key_file(address).read_bytes())
        return self.google.access_token(key, refresh_token)

    # What the interface shows

    def state(self) -> AppState:
        settings = self.storage.load_settings()
        address = settings.current_account
        key_added = self.storage.pending_key_file.exists() or bool(
            address and self.storage.key_file(address).exists()
        )
        # The scan thread can sign the account out at any moment, so work from one snapshot.
        if account := self._account:
            index = totals(account.engine)
            view: View = "browse" if index.last_checked else "scanning"
            progress, paused_until = account.scanner.progress, account.reader.paused_until
            return AppState(
                view,
                key_added,
                account.address,
                None,
                progress,
                index,
                review(account.engine),
                paused_until,
                account.previews.downloads.resume(),
                self.runs_allowed,
                account.runner.progress,
                account.runner.ended,
                savings(account.engine),
            )
        view = "sign_in_again" if address and settings.sign_in_expired else "setup"
        return AppState(view, key_added, address, self.sign_in_problem, None, None)

    # Actions

    def add_key(self, data: bytes) -> None:
        """Keep a Google key file chosen by the person. Raises KeyProblem if it isn't the right file."""
        Key.parse(data)
        write_private(self.storage.pending_key_file, data)
        self.sign_in_problem = None
        self.notify()

    def begin_sign_in(self, redirect_uri: str) -> str:
        """The Google address to send the person to."""
        key = self._key_for_sign_in()
        state = secrets.token_urlsafe(32)
        verifier, challenge = new_pkce()
        with self._lock:
            self._flows[state] = _Flow(key, verifier, redirect_uri)
        return self.google.authorization_url(key, redirect_uri, state, challenge)

    def _key_for_sign_in(self) -> Key:
        if self.storage.pending_key_file.exists():
            return Key.parse(self.storage.pending_key_file.read_bytes())
        account = self.storage.load_settings().current_account
        return Key.parse(self.storage.key_file(account).read_bytes())

    def finish_sign_in(self, state: str | None, code: str | None, error: str | None) -> bool:
        """Complete a sign-in when Google sends the person back. False if the state isn't one we issued."""
        with self._lock:
            flow = self._flows.pop(state or "", None)
        if flow is None:
            return False
        self.sign_in_problem = None
        self._pending = None
        try:
            if error or not code:
                raise SignInProblem("cancelled")
            self._pending = self.google.exchange_code(flow.key, code, flow.redirect_uri, flow.code_verifier)
            self._complete(self._pending)
        except SignInProblem as problem:
            log.info("Sign-in problem: %s", problem.code)
            self.sign_in_problem = problem.code
        except NetworkError:
            self.sign_in_problem = "cancelled"
        self.notify()
        return True

    def retry_sign_in(self) -> None:
        """Try again after the person enabled the Gmail API, without signing in again."""
        self.sign_in_problem = None
        if self._pending:
            try:
                self._complete(self._pending)
            except SignInProblem as problem:
                self.sign_in_problem = problem.code
            except NetworkError:
                self.sign_in_problem = "api_not_enabled"
        self.notify()

    def _complete(self, pending: PendingSignIn) -> None:
        address = self.google.address(pending.access_token)
        write_private(self.storage.key_file(address), _key_bytes(pending.key))
        self.storage.pending_key_file.unlink(missing_ok=True)
        self.storage.save_refresh_token(address, pending.refresh_token)
        settings = self.storage.load_settings()
        settings.current_account, settings.sign_in_expired = address, False
        self.storage.save_settings(settings)
        self._pending = None
        log.info("Signed in")
        self._open_account(address)

    def sign_out(self) -> None:
        account = self._account
        self._close_account()
        if account:
            self.storage.delete_refresh_token(account.address)
        settings = self.storage.load_settings()
        settings.sign_in_expired = False
        self.storage.save_settings(settings)
        log.info("Signed out")
        self.notify()

    def check_for_new_emails(self) -> None:
        if account := self._account:
            account.scanner.start()

    def run_queue(self) -> None:
        if not self.runs_allowed:
            raise CantRun()
        self.account().runner.run()

    def _sign_in_expired(self, address: str) -> None:
        # Called from the scan's, previews' or run's thread, which is finishing. Several may notice at once.
        with self._lock:
            account, self._account = self._account, None
        if account is None:
            return
        account.close()
        self.storage.delete_refresh_token(address)
        settings = self.storage.load_settings()
        settings.sign_in_expired = True
        self.storage.save_settings(settings)
        self.notify()


def _key_bytes(key: Key) -> bytes:
    """The key in Google's file format, keeping only what the app uses."""
    return json.dumps(
        {
            "installed": {
                "client_id": key.client_id,
                "client_secret": key.client_secret,
                "auth_uri": key.auth_uri,
                "token_uri": key.token_uri,
            }
        },
        indent=2,
    ).encode()
