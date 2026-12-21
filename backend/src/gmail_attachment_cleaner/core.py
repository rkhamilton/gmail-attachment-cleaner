"""What the app is doing, and the actions the interface can take. The web server is a thin layer over this."""

import json
import logging
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Engine

from .database import open_database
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
from .imap import Mailbox
from .reader import GmailReader, PauseFile
from .scan import Scanner, ScanProgress, Totals, totals
from .storage import Storage, write_private

log = logging.getLogger(__name__)

type View = Literal["setup", "sign_in_again", "scanning", "finished"]
type OpenMailbox = Callable[[str, str], Mailbox]  # (address, access token) to an open All Mail folder


@dataclass(frozen=True)
class AppState:
    view: View
    key_added: bool
    account: str | None
    sign_in_problem: SignInProblemCode | None
    scan: ScanProgress | None
    totals: Totals | None


@dataclass(frozen=True)
class _Flow:
    key: Key
    code_verifier: str
    redirect_uri: str


class Core:
    def __init__(
        self,
        storage: Storage,
        google: Google,
        open_mailbox: OpenMailbox,
        notify: Callable[[], None] = lambda: None,
    ):
        self.storage = storage
        self.google = google
        self.open_mailbox = open_mailbox
        self.notify = notify
        self.sign_in_problem: SignInProblemCode | None = None
        self._flows: dict[str, _Flow] = {}  # sign-ins in progress, by OAuth state
        self._pending: PendingSignIn | None = None  # a sign-in waiting for the Gmail API to be enabled
        self._signed_in: str | None = None
        self._engine: Engine | None = None
        self._scanner: Scanner | None = None
        self._reader: GmailReader | None = None
        self._lock = threading.RLock()

    # Starting and stopping

    def startup(self) -> None:
        """Pick up the saved sign-in, and check for new emails."""
        account = self.storage.load_settings().current_account
        if account and self.storage.refresh_token(account):
            self._open_account(account)
            self._scanner.start()

    def shutdown(self) -> None:
        self._close_account()

    def _open_account(self, address: str) -> None:
        self._close_account()
        self._signed_in = address
        self._engine = open_database(self.storage.database_file(address))
        self._reader = GmailReader(
            lambda: self._mailbox(address),
            PauseFile(self.storage.account_dir(address) / "gmail-pause.json"),
            on_change=self.notify,
        )
        self._scanner = Scanner(
            self._engine,
            self._reader,
            on_change=self.notify,
            on_sign_in_expired=lambda: self._sign_in_expired(address),
        )

    def _close_account(self) -> None:
        if self._reader:
            self._reader.close()
        if self._scanner:
            self._scanner.stop()
        if self._engine:
            self._engine.dispose()
        self._signed_in, self._engine, self._scanner, self._reader = None, None, None, None

    def _mailbox(self, address: str) -> Mailbox:
        refresh_token = self.storage.refresh_token(address)
        if not refresh_token:
            raise SignInExpired()
        key = Key.parse(self.storage.key_file(address).read_bytes())
        return self.open_mailbox(address, self.google.access_token(key, refresh_token))

    # What the interface shows

    def state(self) -> AppState:
        settings = self.storage.load_settings()
        account = settings.current_account
        key_added = self.storage.pending_key_file.exists() or bool(
            account and self.storage.key_file(account).exists()
        )
        # The scan thread can sign the account out at any moment, so work from one snapshot.
        signed_in, engine, scanner = self._signed_in, self._engine, self._scanner
        if signed_in and engine and scanner:
            index = totals(engine)
            view: View = "finished" if index.last_checked else "scanning"
            return AppState(view, key_added, signed_in, None, scanner.progress, index)
        view = "sign_in_again" if account and settings.sign_in_expired else "setup"
        return AppState(view, key_added, account, self.sign_in_problem, None, None)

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
        self._scanner.start()

    def sign_out(self) -> None:
        address = self._signed_in
        self._close_account()
        if address:
            self.storage.delete_refresh_token(address)
        settings = self.storage.load_settings()
        settings.sign_in_expired = False
        self.storage.save_settings(settings)
        log.info("Signed out")
        self.notify()

    def check_for_new_emails(self) -> None:
        if self._scanner:
            self._scanner.start()

    def _sign_in_expired(self, address: str) -> None:
        # Called from the scan thread, which is finishing; closing the account must not wait for it.
        if self._reader:
            self._reader.close()
        self._signed_in, self._scanner, self._reader = None, None, None
        if self._engine:
            self._engine.dispose()
            self._engine = None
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
