"""The accounts, signing in to them, and which one is open. The web server is a thin layer over this."""

import json
import logging
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from . import saving
from .browse import Index
from .database import open_database
from .files import Files, clear_temporary_folder, open_with_system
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
from .marks import Marks, Review
from .options import DownsizeSettings, Options
from .previews import Preview, Previews
from .reader import GmailReader, PauseFile, ReaderClosed
from .records import Records
from .runner import CarryOn, RunEnded, Runner, RunProgress
from .scan import Scanner, ScanProgress, Totals, Turns, totals
from .storage import Storage, write_private

log = logging.getLogger(__name__)

# "setup" adds an account, the first or another. "sign_in" is for one that is signed out, and "opening" is
# for the moment while another account closes.
type View = Literal["setup", "sign_in", "opening", "scanning", "browse"]
type OpenMailbox = Callable[[str, str], Mailbox]  # (address, access token) to an open All Mail folder


@dataclass(frozen=True)
class KnownAccount:
    address: str
    signed_in: bool


@dataclass(frozen=True)
class AppState:
    view: View
    key_added: bool  # for the account being added
    account: str | None  # the one shown, or None while adding one
    accounts: list[KnownAccount]  # every one added
    sign_in_problem: SignInProblemCode | None
    scan: ScanProgress | None
    totals: Totals | None
    review: Review | None = None
    # Gmail throttled the account recently: nothing is read from it until then.
    paused_until: datetime | None = None
    # The list reached the app's own daily download limit: no new thumbnails until then.
    thumbnails_resume: datetime | None = None
    run: RunProgress | None = None  # a run or an undo in progress
    run_ended: RunEnded | None = None  # how the latest one ended, until the person has seen it
    savings: Savings | None = None
    carry_on: CarryOn | None = None  # what a new run does when the app may download or upload more
    options: Options | None = None
    save_folder: str | None = None  # where files are saved, in full
    last_downsize: DownsizeSettings | None = None  # what Downsize offers next time


@dataclass(frozen=True)
class _Flow:
    key: Key
    code_verifier: str
    redirect_uri: str


class NotSignedIn(Exception):
    """No account is open, or it isn't the one a request is about."""


class Busy(Exception):
    """An account can't be left while it is cleaning or undoing."""


class UnknownAccount(Exception):
    pass


class Account:
    """The open account: its index, its one connection to Gmail, and what reads from it."""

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
        self.notify = notify
        self.engine = open_database(storage.database_file(address))
        records = Records(self.engine)
        self.reader = GmailReader(
            open_mailbox, PauseFile(folder / "gmail-pause.json"), on_change=notify, records=records
        )
        self.marks = Marks(self.engine, on_change=notify)
        options = self.marks.options
        if options.get().account != address:
            options.set(options.get().model_copy(update={"account": address}))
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
        self.gmail = Gmail(send, access_token, folder, on_change=notify, sleep=self._sleep, records=records)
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

    # Where and whether files are saved

    def choose_options(self, **chosen) -> None:
        """Change some of the choices for cleaning. A run in progress keeps the ones it started with."""
        options = self.marks.options
        options.set(options.get().model_copy(update=chosen))
        self.notify()

    def choose_folder(self) -> None:
        """Ask the person, in the computer's own window, where files are saved."""
        if folder := saving.ask_for_folder():
            self.choose_options(folder=str(folder))

    def open_folder(self) -> None:
        options = self.marks.options.get()
        folder = options.save_folder()
        if not options.folder:
            folder.mkdir(parents=True, exist_ok=True)
        elif not folder.is_dir():
            raise saving.DiskProblem("folder_gone")
        open_with_system(folder)

    def save_file(self, attachment_id: int) -> Path:
        """Save one file on the person's computer, as it was attached."""
        file = self.files.original(attachment_id)
        options, data = self.marks.options.get(), file.path.read_bytes()
        return saving.save(options, file.sender, file.sent, file.date, file.name, data)


class Core:
    def __init__(
        self,
        storage: Storage,
        google: Google,
        open_mailbox: OpenMailbox,
        send: Send,
        notify: Callable[[], None] = lambda: None,
        publish: Callable[[list[Preview]], None] = lambda previews: None,
    ):
        self.storage = storage
        self.google = google
        self.open_mailbox = open_mailbox
        self.send = send
        self.notify = notify
        self.publish = publish  # sends rows' new text and thumbnails to the interface
        self.sign_in_problem: SignInProblemCode | None = None
        self._flows: dict[str, _Flow] = {}  # sign-ins in progress, by OAuth state
        self._pending: PendingSignIn | None = None  # a sign-in waiting for the Gmail API to be enabled
        self._account: Account | None = None
        self._adding = False  # the person is adding another account, so none is open
        self._lock = threading.Lock()  # for the fields above, held only for a moment
        # Held while one account is closed and another opened. An account's own threads never take it,
        # because closing waits for them.
        self._changing = threading.Lock()

    # Starting and stopping

    def startup(self) -> None:
        """Pick up the saved sign-in, and check for new emails."""
        clear_temporary_folder()  # files opened in the computer's apps last time
        if address := self.storage.load_settings().current_account:
            with self._changing:
                self._open_account(address)

    def shutdown(self) -> None:
        with self._changing:
            self._close_account()

    def _open_account(self, address: str) -> None:
        """Open this account in place of any other, if it is signed in."""
        self._close_account()
        if not self.storage.refresh_token(address):
            return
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
        with self._lock:
            account, self._account = self._account, None
        if account:
            self.notify()  # closing can take a moment, while a request to Gmail finishes
            account.close()

    def account(self, address: str | None = None) -> Account:
        """The open account. Raises NotSignedIn if there is none, or it isn't the one named.

        A page still showing another account may ask for something just after a switch. Its numbers for
        attachments, runs and so on would mean something else here.
        """
        account = self._account
        if account is None or address not in (None, account.address):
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
        accounts = [KnownAccount(a, self.storage.refresh_token(a) is not None) for a in settings.accounts]
        key_added = self.storage.pending_key_file.exists()
        # The scan thread can sign the account out at any moment, so work from one snapshot.
        if account := self._account:
            index = totals(account.engine)
            view: View = "browse" if index.last_checked else "scanning"
            progress, paused_until = account.scanner.progress, account.reader.paused_until
            options = account.marks.options.get()
            return AppState(
                view,
                key_added,
                account.address,
                accounts,
                None,
                progress,
                index,
                review=account.marks.review(),
                paused_until=paused_until,
                thumbnails_resume=account.previews.downloads.resume(),
                run=account.runner.progress,
                run_ended=account.runner.ended,
                savings=savings(account.engine),
                carry_on=account.runner.carry_on,
                options=options,
                save_folder=str(options.save_folder()),
                last_downsize=account.marks.last_downsize.get(),
            )
        address = None if self._adding else settings.current_account
        view = "setup"
        if address:
            view = "opening" if self.storage.refresh_token(address) else "sign_in"
        return AppState(view, key_added, address, accounts, self.sign_in_problem, None, None)

    # Changing accounts

    def switch(self, address: str) -> None:
        """Show another account, or go back to one from adding another."""
        if address not in self.storage.load_settings().accounts:
            raise UnknownAccount()
        with self._changing:
            self._check_idle()
            self._forget_sign_in()
            if self._account and self._account.address == address:
                return
            self._show(address)
        self.notify()

    def add_account(self) -> None:
        """Start setting up another account. The current one is closed until then, so nothing runs unseen."""
        with self._changing:
            self._check_idle()
            self._forget_sign_in()
            self._adding = True
            self._close_account()
        self.notify()

    def cancel_adding(self) -> None:
        address = self.storage.load_settings().current_account
        if self._adding and address:
            self.switch(address)

    def _check_idle(self) -> None:
        if self._account and self._account.runner.progress:
            raise Busy()

    def _forget_sign_in(self) -> None:
        """Drop what an earlier sign-in, or one not finished, left behind."""
        self._adding = False
        self._flows.clear()
        self._pending = None
        self.sign_in_problem = None
        self.storage.pending_key_file.unlink(missing_ok=True)

    def _show(self, address: str) -> None:
        settings = self.storage.load_settings()
        settings.current_account = address
        if address not in settings.accounts:
            settings.accounts.append(address)
        self.storage.save_settings(settings)
        self._open_account(address)

    # Signing in and out

    def add_key(self, data: bytes) -> None:
        """Keep a Google key file chosen by the person. Raises KeyProblem if it isn't the right file."""
        Key.parse(data)
        write_private(self.storage.pending_key_file, data)
        self.sign_in_problem = None
        self.notify()

    def begin_sign_in(self, redirect_uri: str) -> str:
        """The Google address to send the person to."""
        address = None if self._adding else self.storage.load_settings().current_account
        file = self.storage.key_file(address) if address else self.storage.pending_key_file
        key = Key.parse(file.read_bytes())
        state = secrets.token_urlsafe(32)
        verifier, challenge = new_pkce()
        with self._lock:
            self._flows[state] = _Flow(key, verifier, redirect_uri)
        return self.google.authorization_url(key, redirect_uri, state, challenge, address)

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
        with self._changing:
            # Before the new sign-in is saved, because an old one that ends now would delete it.
            self._close_account()
            self.storage.save_refresh_token(address, pending.refresh_token)
            self._forget_sign_in()
            log.info("Signed in")
            self._show(address)

    def sign_out(self, address: str) -> None:
        """Sign out of the open account. Its key and data stay, for signing in again."""
        with self._changing:
            self.account(address)
            self._check_idle()
            self.storage.delete_refresh_token(address)
            self._close_account()
        log.info("Signed out")
        self.notify()

    def _sign_in_expired(self, address: str) -> None:
        # Called from the scan's, previews' or run's thread, which is finishing. Several may notice at once,
        # and the person may have switched to another account by now.
        with self._lock:
            account = self._account
            if account is None or account.address != address:
                return
            self._account = None
            self.storage.delete_refresh_token(address)
        account.close()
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
