"""The accounts, signing in to them, and which one is open. The web server is a thin layer over this.

Acting on the wrong account could lose someone's email, so:
- One account is open at a time. The next opens only when everything the last one started has ended.
- Each opening has its own random session. A request names the one its page shows, and any other is refused.
- A sign-in belongs to the screen it was started from. If the person has left that, it changes nothing.
"""

import contextlib
import json
import logging
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from . import saving
from .browse import Index
from .database import open_database
from .files import Files, clear_opened_files, open_with_system
from .gmail import Gmail, Send
from .google import (
    Google,
    Intercepted,
    Key,
    KeyProblem,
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
from .options import DownsizeSettings, Limits, Options, Transfers
from .previews import Preview, Previews
from .reader import GmailReader, PauseFile, ReaderClosed
from .records import Records
from .runner import CarryOn, RunEnded, Runner, RunProgress
from .scan import Scanner, ScanProgress, Totals, Turns, totals
from .storage import Settings, Storage, write_private

log = logging.getLogger(__name__)

type View = Literal[
    "setup",  # adding an account, the first or another
    "sign_in",  # the account is signed out
    "closing",  # it was just signed out, and what it was doing is ending
    "opening",
    "cant_open",  # its data can't be read
    "scanning",
    "browse",
]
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
    session: str | None  # this opening of the account, or None if it isn't open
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
    limits: Limits | None = None  # the most that cleaning transfers in a day, as the person has chosen
    # When Google last asked for less than that, if it was in the last week and they haven't changed it since.
    slowed_at: datetime | None = None


@dataclass(frozen=True)
class _Flow:
    """A sign-in in progress."""

    key: Key
    code_verifier: str
    redirect_uri: str
    account: str | None  # the one signing in again, or None for one being added
    attempt: int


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
        on_sign_in_expired: Callable[[Account], None],
        send: Send,
        access_token: Callable[[], str],
    ):
        folder = storage.account_dir(address)
        self.address = address
        self.session = secrets.token_hex(8)
        self.notify = notify
        self.engine = open_database(storage.database_file(address))
        self.records = records = Records(self.engine)
        self.reader = GmailReader(
            open_mailbox, PauseFile(folder / "gmail-pause.json"), on_change=notify, records=records
        )
        self.marks = Marks(self.engine, on_change=notify)
        options = self.marks.options
        if options.get().account != address:
            options.set(options.get().model_copy(update={"account": address}))
        self._choosing = threading.Lock()
        self.index = Index(self.engine, address, self.marks)
        self.files = Files(self.engine, self.reader, folder, on_preview=publish)
        self.previews = Previews(
            self.engine,
            self.reader,
            folder / "thumbnails",
            publish,
            on_sign_in_expired=lambda: on_sign_in_expired(self),
            busy=lambda: self.runner.progress is not None,
            on_change=notify,
            load=self.files.load_thumbnail,
        )
        turns = Turns()
        self._closing = threading.Event()
        self.gmail = Gmail(
            send,
            access_token,
            folder,
            on_change=notify,
            sleep=self._sleep,
            records=records,
            address=address,
            limits=self.marks.limits,
        )
        self.runner = Runner(
            self.engine,
            self.reader,
            self.gmail,
            self.marks,
            turns,
            on_change=notify,
            on_sign_in_expired=lambda: on_sign_in_expired(self),
            on_undone=lambda: self.scanner.start(),
        )
        self.scanner = Scanner(
            self.engine,
            self.reader,
            on_change=notify,
            on_sign_in_expired=lambda: on_sign_in_expired(self),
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

    def close(self, app_closing: threading.Event) -> None:
        """Stop using Gmail. Returns only when nothing is under way any more, however long that takes: the
        account may be opened again, and two of it at work could each add a copy of an email, or miss a pause
        that Google asked the other for. If the app is closing too, that ends whatever takes too long."""
        with self._choosing:
            self._closing.set()
        self.reader.close()
        self.runner.close()
        self.previews.stop()
        self.scanner.stop()
        threads = [part._thread for part in (self.runner, self.previews, self.scanner) if part._thread]
        while self.reader.busy or any(thread.is_alive() for thread in threads):
            if app_closing.wait(0.05):
                break
        self.engine.dispose()

    def choose_limits(self, percent: int) -> None:
        """Change how much of Google's daily limits cleaning may use, from the next email on."""
        with self._choosing:
            if self._closing.is_set():
                return
            self.marks.transfers.set(Transfers(percent=percent, chosen_at=datetime.now(UTC)))
            self.runner.limits_changed()
        self.notify()

    def slowed_at(self) -> datetime | None:
        """See AppState. The person decides what to do about it: the app never changes their choice."""
        since = datetime.now(UTC) - timedelta(days=7)
        if chosen_at := self.marks.transfers.get().chosen_at:
            since = max(since, chosen_at)
        return self.records.last_pushed_back("api", since)

    # Where and whether files are saved

    def choose_options(self, **chosen) -> None:
        """Change some of the choices for cleaning. A run in progress keeps the ones it started with."""
        options = self.marks.options
        with self._choosing:
            if self._closing.is_set():
                return  # from a window for choosing a folder that was open all along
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

        # Everything below changes only while this is held, so one change ends before the next begins. An
        # account's own threads never take it, because closing waits for them.
        self._changing = threading.Lock()
        self._settings = Settings()
        self._signed_in: set[str] = set()
        self._account: Account | None = None  # the open one
        self._adding = False  # the person is adding another account, so none is open
        self._closing: str | None = None
        self._cant_open: str | None = None
        self._stopped = threading.Event()  # the app is closing: nothing opens any more
        self.sign_in_problem: SignInProblemCode | None = None
        self._flows: dict[str, _Flow] = {}  # sign-ins in progress, by OAuth state
        self._pending: tuple[_Flow, PendingSignIn] | None = None  # waiting for the Gmail API to be enabled
        self._attempt = 0  # goes up when the person leaves a sign-in, so that it can't finish later

    # Starting and stopping

    def startup(self) -> None:
        """Pick up the saved sign-ins, open the account shown last, and check it for new emails."""
        clear_opened_files()
        self.storage.clear_unfinished()
        with self._changing:
            self._settings = self.storage.load_settings()
            self._signed_in = {a for a in self._settings.accounts if self.storage.refresh_token(a)}
            if address := self._settings.current_account:
                self._forget_sign_in()  # a key left from adding another account
                self._open_account(address)

    def shutdown(self) -> None:
        self._stopped.set()  # first, so that an account being closed now doesn't hold this up
        with self._changing:
            self._close_account()

    def _open_account(self, address: str) -> None:
        self._cant_open = None
        if self._stopped.is_set() or address not in self._signed_in:
            return
        account = None
        try:
            account = Account(
                address,
                self.storage,
                open_mailbox=lambda: self._mailbox(address),
                notify=self.notify,
                publish=self.publish,
                on_sign_in_expired=self._sign_in_expired,
                send=self.send,
                access_token=lambda: self._access_token(address),
            )
            account.start()
            self._describe(account)
        except Exception:
            # Its data is damaged, or the disk is full. The other accounts must still work.
            log.exception("An account couldn't be opened")
            if account:
                account.close(self._stopped)
            self._cant_open = address
            return
        self._account = account

    def _close_account(self) -> None:
        account, self._account = self._account, None
        if account:
            self._closing = account.address
            self.notify()  # it can take a moment, while a request to Gmail finishes
            try:
                account.close(self._stopped)
            finally:
                self._closing = None

    def account(self, session: str | None = None) -> Account:
        """The open account. Raises NotSignedIn if there is none, or this isn't its session.

        A page still showing another account, or an earlier opening of this one, may ask for something. Its
        numbers for attachments, runs, undo and so on would mean something else here.
        """
        account = self._account
        if account is None or session not in (None, account.session):
            raise NotSignedIn()
        return account

    def _mailbox(self, address: str) -> Mailbox:
        return self.open_mailbox(address, self._access_token(address))

    def _access_token(self, address: str) -> str:
        refresh_token = self.storage.refresh_token(address)
        if not refresh_token:
            raise SignInExpired()
        key = self._key(self.storage.key_file(address))
        if key is None:
            raise SignInExpired()  # the sign-in page says what to do about it
        return self.google.access_token(key, refresh_token)

    @staticmethod
    def _key(file: Path) -> Key | None:
        """A saved key, or None if it is missing or damaged."""
        try:
            return Key.parse(file.read_bytes())
        except FileNotFoundError, KeyProblem:
            return None

    # What the interface shows

    def state(self) -> AppState:
        # The account can close at any moment, so work from one snapshot.
        if account := self._account:
            return self._describe(account)
        address = None if self._adding else self._settings.current_account
        view: View
        if address is None:
            view = "setup"
        elif address == self._cant_open:
            view = "cant_open"
        elif address in self._signed_in:
            view = "opening"
        else:
            view = "closing" if address == self._closing else "sign_in"
        return AppState(
            view, self._key_added(), address, None, self._accounts(), self.sign_in_problem, None, None
        )

    def _accounts(self) -> list[KnownAccount]:
        return [KnownAccount(a, a in self._signed_in) for a in list(self._settings.accounts)]

    def _key_added(self) -> bool:
        return self.storage.pending_key_file.exists()

    def _describe(self, account: Account) -> AppState:
        index = totals(account.engine)
        progress, paused_until = account.scanner.progress, account.reader.paused_until
        options = account.marks.options.get()
        return AppState(
            "browse" if index.last_checked else "scanning",
            self._key_added(),
            account.address,
            account.session,
            self._accounts(),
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
            limits=account.marks.limits(),
            slowed_at=account.slowed_at(),
        )

    # Changing accounts

    def switch(self, address: str) -> None:
        """Show another account, go back to one from adding another, or try again to open one."""
        with self._changing:
            if address not in self._settings.accounts:
                raise UnknownAccount()
            if self._account and self._account.address == address:
                return
            self._leave()
            self._settings.current_account = address
            self._close_account()
            self._show(address)
        self.notify()

    def add_account(self) -> None:
        """Start setting up another account. The current one is closed until then, so nothing runs unseen."""
        with self._changing:
            self._leave()
            self._adding = True
            self._close_account()
        self.notify()

    def cancel_adding(self) -> None:
        if self._adding and (address := self._settings.current_account):
            self.switch(address)

    def _leave(self) -> None:
        """Make sure nothing is being changed in the open account, and that nothing starts any more."""
        if self._account and not self._account.runner.release():
            raise Busy()
        self._forget_sign_in()

    def _forget_sign_in(self) -> None:
        """Drop what an earlier sign-in, or one not finished, left behind."""
        self._adding = False
        self._attempt += 1
        self._flows.clear()
        self._pending = None
        self.sign_in_problem = None
        with contextlib.suppress(OSError):  # on Windows, while something has it open
            self.storage.pending_key_file.unlink(missing_ok=True)

    def _show(self, address: str) -> None:
        if address not in self._settings.accounts:
            self._settings.accounts.append(address)
        self._settings.current_account = address
        self._open_account(address)
        try:
            self.storage.save_settings(self._settings)
        except OSError:
            log.exception("The settings couldn't be saved")  # they only say which account opens next time

    # Signing in and out

    def add_key(self, data: bytes) -> None:
        """Keep a Google key file for the account being added. Raises KeyProblem if it isn't the right one."""
        Key.parse(data)
        with self._changing:
            if self._settings.accounts and not self._adding:
                raise NotSignedIn()  # from a page that hasn't caught up
            write_private(self.storage.pending_key_file, data)
            self.sign_in_problem = None
        self.notify()

    def begin_sign_in(self, redirect_uri: str) -> str | None:
        """The Google address to send the person to, or None if the app isn't waiting for a sign-in."""
        with self._changing:
            address = None if self._adding else self._settings.current_account
            file = self.storage.key_file(address) if address else self.storage.pending_key_file
            if self._account or address in self._signed_in:
                return None
            key = self._key(file)
            if key is None:
                self.sign_in_problem = "no_key" if address else None
                return None
            state = secrets.token_urlsafe(32)
            verifier, challenge = new_pkce()
            self._flows[state] = _Flow(key, verifier, redirect_uri, address, self._attempt)
        return self.google.authorization_url(key, redirect_uri, state, challenge, address)

    def finish_sign_in(self, state: str | None, code: str | None, error: str | None) -> bool:
        """Complete a sign-in when Google sends the person back. False if the state isn't one we issued."""
        with self._changing:
            flow = self._flows.pop(state or "", None)
            if flow is None:
                return False
            self.sign_in_problem = None
            self._pending = None
        pending = None
        try:
            if error or not code:
                raise SignInProblem("cancelled")
            pending = self.google.exchange_code(flow.key, code, flow.redirect_uri, flow.code_verifier)
            self._complete(flow, pending)
        except SignInProblem as problem:
            self._failed(flow, pending, problem.code)
        except Intercepted:
            self._failed(flow, pending, "intercepted")
        except NetworkError:
            self._failed(flow, pending, "cancelled")
        self.notify()
        return True

    def retry_sign_in(self) -> None:
        """Try again after the person enabled the Gmail API, without signing in again."""
        with self._changing:
            waiting, self._pending = self._pending, None
        if waiting:
            try:
                self._complete(*waiting)
            except SignInProblem as problem:
                self._failed(*waiting, problem.code)
            except Intercepted:
                self._failed(*waiting, "intercepted")
            except NetworkError:
                self._failed(*waiting, "api_not_enabled")
        self.notify()

    def _failed(self, flow: _Flow, pending: PendingSignIn | None, code: SignInProblemCode) -> None:
        log.info("Sign-in problem: %s", code)
        with self._changing:
            if flow.attempt == self._attempt:
                self.sign_in_problem = code
                self._pending = (flow, pending) if pending and code == "api_not_enabled" else None

    def _complete(self, flow: _Flow, pending: PendingSignIn) -> None:
        found = self.google.address(pending.access_token)
        with self._changing:
            if flow.attempt != self._attempt or self._account or self._stopped.is_set():
                log.info("A sign-in finished after the person had left it")
                return
            address = next((a for a in self._settings.accounts if a.lower() == found.lower()), found)
            if flow.account and address != flow.account:
                raise SignInProblem("other_account")
            if flow.account is None and address in self._signed_in:
                raise SignInProblem("already_added")  # opening it could pass for the one they meant to add
            self._signed_in.discard(address)
            try:
                # In this order, so that a key is never left with a sign-in made with another one.
                self.storage.delete_refresh_token(address)
                write_private(self.storage.key_file(address), _key_bytes(pending.key))
                self.storage.save_refresh_token(address, pending.refresh_token)
            except OSError:
                log.exception("A sign-in couldn't be saved")
                raise SignInProblem("not_saved") from None
            self._signed_in.add(address)
            self._forget_sign_in()
            log.info("Signed in")
            self._show(address)

    def sign_out(self, session: str) -> None:
        """Sign out of the open account. Its key and data stay, for signing in again."""
        with self._changing:
            account = self.account(session)
            self._leave()
            self._end_sign_in(account.address)
        log.info("Signed out")
        self.notify()

    def _sign_in_expired(self, account: Account) -> None:
        """Google withdrew the sign-in. Called from the account's own threads, and several may notice."""
        threading.Thread(target=self._expire, args=(account,), name="expired", daemon=True).start()

    def _expire(self, account: Account) -> None:
        with self._changing:
            if self._account is not account:
                return  # closed meanwhile, or signed in to again
            self._end_sign_in(account.address)
        self.notify()

    def _end_sign_in(self, address: str) -> None:
        self._signed_in.discard(address)
        try:
            # First, so that it holds even if the app is closed while the account finishes.
            self.storage.delete_refresh_token(address)
        except OSError:
            log.exception("A saved sign-in couldn't be deleted")
        self._close_account()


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
