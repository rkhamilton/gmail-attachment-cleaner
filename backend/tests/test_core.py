import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from gmail_attachment_cleaner import cleaner, reader, runner
from gmail_attachment_cleaner.browse import ListRequest
from gmail_attachment_cleaner.core import Busy, Core, KnownAccount, NotSignedIn, UnknownAccount
from gmail_attachment_cleaner.google import Intercepted, KeyProblem, NetworkError, PendingSignIn
from gmail_attachment_cleaner.options import Options
from gmail_attachment_cleaner.runner import CantRun, RunProgress
from gmail_attachment_cleaner.storage import Settings, Storage, write_private

from .conftest import wait_for
from .fakes import ADDRESS, KEY_FILE, FakeGmail, FakeGoogle, message

REDIRECT = "http://127.0.0.1:8765/oauth/callback"
OTHER = "other@example.com"
OTHER_KEY = KEY_FILE.replace(b"id.apps", b"other.apps")


class App:
    """A Core with fakes for Google and Gmail, sharing one data folder across restarts."""

    def __init__(self, tmp_path):
        self.storage = Storage(tmp_path)
        self.google = FakeGoogle()
        # The same emails in both, so that one acted on in the wrong mailbox would be found there.
        self.mail = {a: FakeGmail([message(1), message(2)], address=a) for a in (ADDRESS, OTHER)}
        self.gmail = self.mail[ADDRESS]
        self.core = self.restart()

    def restart(self) -> Core:
        self.core = Core(self.storage, self.google, self._open, lambda r: self.mail[r.token].send(r))
        self.core.startup()
        return self.core

    def _open(self, address, token):
        assert address == token
        return self.mail[token].open()

    def begin(self) -> str:
        """Go to Google's sign-in page. Returns what it comes back with."""
        return parse_qs(urlparse(self.core.begin_sign_in(REDIRECT)).query)["state"][0]

    def sign_in(self, error=None) -> None:
        assert self.core.finish_sign_in(self.begin(), None if error else "code", error)

    def session(self) -> str:
        return self.core.state().session

    def client_id(self, address) -> str:
        return json.loads(self.storage.key_file(address).read_text())["installed"]["client_id"]

    def wait_for_scan(self) -> None:
        wait_for(lambda: self.core.state().view == "browse")


@pytest.fixture
def app(tmp_path):
    app = App(tmp_path)
    yield app
    app.core.shutdown()


def test_first_run_asks_for_the_key(app):
    state = app.core.state()
    assert (state.view, state.key_added, state.account) == ("setup", False, None)


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (b"not json", "not_a_key"),
        (b'{"something": "else"}', "not_a_key"),
        (json.dumps({"web": {"client_id": "x", "client_secret": "y"}}).encode(), "wrong_kind"),
        (json.dumps({"installed": {"client_id": "x"}}).encode(), "not_a_key"),
    ],
)
def test_wrong_files_are_refused_with_a_reason(app, data, problem):
    with pytest.raises(KeyProblem) as raised:
        app.core.add_key(data)
    assert raised.value.code == problem
    assert not app.core.state().key_added


def test_signing_in_saves_the_account_and_starts_a_scan(app):
    app.core.add_key(KEY_FILE)
    assert app.core.state().key_added
    app.sign_in()
    app.wait_for_scan()

    state = app.core.state()
    assert state.account == ADDRESS
    assert state.totals.messages == 2
    assert app.storage.refresh_token(ADDRESS) == ADDRESS
    assert app.storage.key_file(ADDRESS).exists()
    assert not app.storage.pending_key_file.exists()


def test_cancelled_sign_in_says_so(app):
    app.core.add_key(KEY_FILE)
    app.sign_in(error="access_denied")
    state = app.core.state()
    assert (state.view, state.sign_in_problem) == ("setup", "cancelled")


def test_a_sign_in_that_something_intercepts_says_so(app, monkeypatch):
    def refuse(access_token):
        raise Intercepted

    app.core.add_key(KEY_FILE)
    app.google.api_enabled = False
    app.sign_in()
    monkeypatch.setattr(app.google, "address", refuse)
    app.core.retry_sign_in()
    assert app.core.state().sign_in_problem == "intercepted"
    app.sign_in()
    assert app.core.state().sign_in_problem == "intercepted"


def test_unticked_permission_says_so(app):
    app.core.add_key(KEY_FILE)
    app.google.exchange_problem = "missing_access"
    app.sign_in()
    assert app.core.state().sign_in_problem == "missing_access"


def test_unknown_sign_in_is_refused(app):
    assert not app.core.finish_sign_in("made-up", "code", None)


def test_after_enabling_the_gmail_api_try_again_finishes_without_signing_in_again(app):
    app.core.add_key(KEY_FILE)
    app.google.api_enabled = False
    app.sign_in()
    assert app.core.state().sign_in_problem == "api_not_enabled"

    app.google.api_enabled = True
    app.core.retry_sign_in()
    app.wait_for_scan()
    assert app.core.state().account == ADDRESS


def test_restarting_the_app_keeps_the_sign_in_and_checks_for_new_emails(app):
    app.core.add_key(KEY_FILE)
    app.sign_in()
    app.wait_for_scan()
    app.core.shutdown()

    app.gmail.messages[3] = message(3)
    app.restart()
    wait_for(lambda: app.core.state().totals.messages == 3)


def test_signing_out_keeps_the_key_and_the_index(app):
    app.core.add_key(KEY_FILE)
    app.sign_in()
    app.wait_for_scan()
    app.core.sign_out(app.session())

    state = app.core.state()
    assert (state.view, state.account) == ("sign_in", ADDRESS)
    assert state.accounts == [KnownAccount(ADDRESS, signed_in=False)]
    assert app.storage.refresh_token(ADDRESS) is None
    assert app.storage.database_file(ADDRESS).exists()

    app.sign_in()  # with the account's own key
    app.wait_for_scan()


def test_withdrawn_sign_in_asks_to_sign_in_again(app, monkeypatch):
    monkeypatch.setattr(reader, "IDLE_CLOSE", 0.01)
    app.core.add_key(KEY_FILE)
    app.sign_in()
    app.wait_for_scan()

    # Google is asked for access again when the next connection opens, once the idle one has closed.
    wait_for(lambda: app.core.account().reader._mailbox is None)
    app.google.sign_in_expired = True
    app.core.account().scanner.start()
    wait_for(lambda: app.core.state().view == "sign_in")
    assert app.core.state().account == ADDRESS

    app.google.sign_in_expired = False
    app.sign_in()
    app.wait_for_scan()


# Several accounts


def add_other(app) -> None:
    app.core.add_account()
    app.core.add_key(OTHER_KEY)
    app.google.address_of_account = OTHER
    app.sign_in()
    app.wait_for_scan()


@pytest.fixture
def two(app):
    """The first account, and another added after it, which is open."""
    app.core.add_key(KEY_FILE)
    app.sign_in()
    app.wait_for_scan()
    add_other(app)
    return app


def test_an_added_account_opens_with_its_own_key_and_the_first_keeps_its_own(two):
    state = two.core.state()
    assert state.account == OTHER
    assert state.accounts == [KnownAccount(ADDRESS, True), KnownAccount(OTHER, True)]
    assert two.client_id(OTHER) == "other.apps.googleusercontent.com"
    assert two.client_id(ADDRESS) == "id.apps.googleusercontent.com"


def test_choices_belong_to_the_account_they_were_made_in(two):
    message_id = two.core.account().index.list(ListRequest()).ids[0]
    two.core.account().marks.mark([message_id], "keep")
    assert two.core.state().review.reviewed == 1

    two.core.switch(ADDRESS)
    two.wait_for_scan()
    assert (two.core.state().account, two.core.state().review.reviewed) == (ADDRESS, 0)

    two.core.switch(OTHER)
    two.wait_for_scan()
    assert two.core.state().review.reviewed == 1


def test_the_account_shown_last_opens_after_a_restart(two):
    two.core.switch(ADDRESS)
    two.core.shutdown()
    two.restart()
    assert two.core.state().account == ADDRESS


def test_a_page_from_an_earlier_opening_is_refused_even_for_the_same_account(two):
    # Numbers for undoing a choice start again at 1, so its old Undo would undo a newer choice.
    earlier = two.session()
    two.core.switch(ADDRESS)
    two.core.switch(OTHER)
    assert two.core.account(two.session()).address == OTHER
    with pytest.raises(NotSignedIn):
        two.core.account(earlier)


def test_accounts_stay_as_they_are_while_one_is_cleaning(two):
    two.core.account().runner.progress = RunProgress("clean", 0, 0, 1)
    for change in (
        lambda: two.core.switch(ADDRESS),
        two.core.add_account,
        lambda: two.core.sign_out(two.session()),
    ):
        with pytest.raises(Busy):
            change()
    two.core.account().runner.progress = None
    assert two.core.state().account == OTHER
    assert two.storage.refresh_token(OTHER)


def test_cancelling_goes_back_to_the_account_and_drops_the_key_chosen(two):
    two.core.add_account()
    two.core.add_key(KEY_FILE)
    state = two.core.state()
    assert (state.view, state.account) == ("setup", None)

    two.core.cancel_adding()
    assert two.core.state().account == OTHER
    two.core.add_account()
    assert not two.core.state().key_added


def test_signing_out_of_one_account_leaves_the_other_signed_in(two):
    two.core.sign_out(two.session())
    assert two.core.state().view == "sign_in"
    two.core.switch(ADDRESS)
    two.wait_for_scan()
    assert two.core.state().accounts == [KnownAccount(ADDRESS, True), KnownAccount(OTHER, False)]


def test_only_an_account_that_was_added_can_be_switched_to(two):
    with pytest.raises(UnknownAccount):
        two.core.switch("../elsewhere")
    assert two.core.state().account == OTHER


def test_settings_from_when_the_app_had_one_account_still_open_it(app):
    old = {"current_account": ADDRESS, "sign_in_expired": True}
    (app.storage.root / "settings.json").write_text(json.dumps(old))
    state = app.restart().state()
    assert (state.view, state.account) == ("sign_in", ADDRESS)
    assert state.accounts == [KnownAccount(ADDRESS, signed_in=False)]


def test_each_account_saves_files_in_its_own_folder_unless_another_was_chosen(two, tmp_path):
    assert Path(two.core.state().save_folder).parts[-2:] == ("Gmail Attachments", OTHER)
    two.core.account().choose_options(folder=str(tmp_path))
    two.core.switch(ADDRESS)
    assert Path(two.core.state().save_folder).parts[-2:] == ("Gmail Attachments", ADDRESS)
    two.core.switch(OTHER)
    assert two.core.state().save_folder == str(tmp_path)


def test_google_slowing_the_app_down_is_said_until_the_person_chooses_a_limit(two):
    account = two.core.account()
    account.choose_limits(95)
    assert two.core.state().slowed_at is None
    account.records.pushed_back("imap", "[THROTTLED]", datetime.now(UTC))  # not what the limit is about
    assert two.core.state().slowed_at is None
    account.records.pushed_back("api", "429", datetime.now(UTC))
    assert two.core.state().slowed_at is not None
    assert two.core.state().limits.percent == 95  # the choice stays theirs
    account.choose_limits(80)
    assert two.core.state().slowed_at is None


# Never the wrong account, and never the same one twice


def clean(app, *ids) -> None:
    app.core.account().marks.mark(list(ids), "remove")
    app.core.account().runner.run()


def finished(app) -> None:
    wait_for(lambda: app.core.state().view == "browse" and app.core.state().run is None)


def changes(gmail) -> list[str]:
    return [r.url for r in gmail.sent if r.method == "POST"]


def test_cleaning_and_undoing_change_only_the_account_shown(two):
    clean(two, "10")
    finished(two)
    assert two.core.state().run_ended.done == 1
    two.core.account().runner.undo(run_id=1)
    finished(two)
    assert two.core.state().run_ended.done == 1
    assert changes(two.mail[OTHER])
    assert not changes(two.mail[ADDRESS])


def test_an_email_half_done_waits_for_its_own_account(two, monkeypatch):
    monkeypatch.setattr(cleaner, "LOOK_AGAIN", 0)

    def app_closes(name, request):
        if name == "messages.trash":
            two.core.account().runner._cancel.set()
            raise NetworkError

    two.mail[OTHER].on_request = app_closes
    clean(two, "10")
    wait_for(lambda: not two.core.account().runner._thread.is_alive())
    two.core.shutdown()
    two.mail[OTHER].on_request = lambda name, request: None
    two.storage.save_settings(Settings(ADDRESS, [ADDRESS, OTHER]))

    two.restart()
    finished(two)
    assert not changes(two.mail[ADDRESS])
    two.core.switch(OTHER)
    finished(two)
    assert len(two.mail[OTHER].outside_trash()) == 2  # the other email, and one copy


def held(gmail, wanted) -> tuple[threading.Event, threading.Event]:
    """Hold the first request of a kind. Returns events for when it's reached, and to let it go."""
    reached, go = threading.Event(), threading.Event()

    def hold(name, request):
        if name == wanted and not reached.is_set():
            reached.set()
            go.wait(10)

    gmail.on_request = hold
    return reached, go


def dont_wait_long(monkeypatch) -> None:
    """As if every wait for a thread to end had run out of time."""
    join = threading.Thread.join
    monkeypatch.setattr(threading.Thread, "join", lambda t, timeout=None: join(t, min(timeout or 5, 0.05)))


def test_an_account_opens_again_only_when_its_last_request_has_ended(app, monkeypatch):
    # Two of it at work would each add a copy of the email being cleaned.
    monkeypatch.setattr(cleaner, "LOOK_AGAIN", 0)
    dont_wait_long(monkeypatch)
    app.core.add_key(KEY_FILE)
    app.sign_in()
    app.wait_for_scan()
    reached, go = held(app.gmail, "messages.insert")
    clean(app, "10")
    assert reached.wait(5)
    app.core._sign_in_expired(app.core.account())  # as when a scan finds it out
    wait_for(lambda: app.core.state().view == "closing")

    again = threading.Thread(target=app.sign_in)
    again.start()
    time.sleep(0.4)
    assert app.core.state().view == "closing"
    go.set()
    wait_for(lambda: not again.is_alive())
    finished(app)
    assert len([url for url in changes(app.gmail) if "/upload/" in url]) == 1
    assert len(app.gmail.outside_trash()) == 2


def test_the_app_can_close_while_an_account_takes_long_to(two, monkeypatch):
    dont_wait_long(monkeypatch)
    reached, go = held(two.mail[OTHER], "messages.insert")
    clean(two, "10")
    assert reached.wait(5)
    two.core._sign_in_expired(two.core.account())
    wait_for(lambda: two.core.state().view == "closing")
    closing = threading.Thread(target=two.core.shutdown)
    closing.start()
    wait_for(lambda: not closing.is_alive())
    go.set()


@pytest.mark.parametrize(("error", "phase"), [(NetworkError, "offline"), (Intercepted, "intercepted")])
def test_an_account_whose_cleaning_waits_for_gmail_can_be_left(two, monkeypatch, error, phase):
    monkeypatch.setattr(cleaner, "LOOK_AGAIN", 0)
    monkeypatch.setattr(runner, "BACKOFF", (0,) * 6)

    def unreachable(name, request):
        if name == "messages.trash":
            raise error

    two.mail[OTHER].on_request = unreachable
    clean(two, "10")
    wait_for(lambda: two.core.state().run.phase == phase)
    two.core.switch(ADDRESS)
    two.wait_for_scan()
    two.mail[OTHER].on_request = lambda name, request: None
    two.core.switch(OTHER)
    finished(two)
    assert len(two.mail[OTHER].outside_trash()) == 2
    assert not changes(two.mail[ADDRESS])


def test_a_problem_while_ending_a_run_doesnt_lock_the_account(two, monkeypatch):
    def full(*args):
        raise OSError("disk full")

    monkeypatch.setattr(two.core.account().runner, "_close_run", full)
    clean(two, "10")
    wait_for(lambda: two.core.state().run_ended)
    assert two.core.state().run_ended.ended == "problem"
    two.core.switch(ADDRESS)
    assert two.core.state().account == ADDRESS


def test_an_email_undone_just_before_switching_is_listed_on_return(two):
    clean(two, "10")
    finished(two)
    account = two.core.account()
    account.scanner.start = lambda: None  # the scan that follows is cut off by switching
    account.runner.undo(run_id=1)
    finished(two)
    two.core.switch(ADDRESS)
    two.core.switch(OTHER)
    wait_for(lambda: two.core.state().totals.messages == 2)


def test_the_app_checks_whose_mailbox_it_is_before_changing_it(two):
    two.mail[OTHER].address = "someone@example.com"
    clean(two, "10")
    wait_for(lambda: two.core.state().view == "sign_in")
    assert not changes(two.mail[OTHER])


def test_adding_an_account_that_is_there_already_says_so_and_changes_nothing(two):
    two.core.add_account()
    two.core.add_key(OTHER_KEY)
    two.google.address_of_account = ADDRESS
    two.sign_in()
    state = two.core.state()
    assert (state.view, state.sign_in_problem) == ("setup", "already_added")
    assert two.client_id(ADDRESS) == "id.apps.googleusercontent.com"


def test_an_account_with_a_damaged_key_can_be_added_again(two):
    two.core.sign_out(two.session())
    two.storage.key_file(OTHER).write_bytes(b"{")
    assert two.core.begin_sign_in(REDIRECT) is None
    assert two.core.state().sign_in_problem == "no_key"
    add_other(two)
    assert two.core.state().account == OTHER


def test_a_key_is_taken_only_while_adding_an_account(two):
    with pytest.raises(NotSignedIn):
        two.core.add_key(KEY_FILE)  # from an old tab


@pytest.mark.parametrize("code", ["code", None])
def test_a_sign_in_left_behind_neither_opens_an_account_nor_reports_a_problem(two, code):
    two.core.add_account()
    two.core.add_key(KEY_FILE)
    flow = two.core._flows[two.begin()]
    two.core.cancel_adding()
    two.core.sign_out(two.session())
    two.core._flows["late"] = flow  # Google's answer was already being handled
    two.google.address_of_account = "third@example.com"
    two.core.finish_sign_in("late", code, None)
    state = two.core.state()
    assert (state.view, state.account, state.sign_in_problem) == ("sign_in", OTHER, None)
    assert len(state.accounts) == 2


def test_a_sign_in_that_finishes_after_cancelling_changes_nothing(two):
    two.core.add_account()
    two.core.add_key(KEY_FILE)
    two.google.address_of_account = ADDRESS
    state = two.begin()
    exchange = two.google.exchange_code

    def cancelled_meanwhile(*args):
        two.core.cancel_adding()
        clean(two, "10")
        return exchange(*args)

    two.google.exchange_code = cancelled_meanwhile
    two.core.finish_sign_in(state, "code", None)
    assert two.core.state().account == OTHER
    finished(two)
    assert two.core.state().run_ended.done == 1


def test_a_sign_in_that_fails_after_cancelling_says_nothing_elsewhere(two):
    two.core.add_account()
    two.core.add_key(KEY_FILE)
    state = two.begin()
    two.core.cancel_adding()
    assert not two.core.finish_sign_in(state, None, "access_denied")
    two.core.sign_out(two.session())
    assert two.core.state().sign_in_problem is None


def test_an_open_account_has_no_way_to_sign_in(two):
    assert two.core.begin_sign_in(REDIRECT) is None  # from an old tab


def test_signing_in_again_with_a_different_account_changes_neither(two):
    two.core.sign_out(two.session())
    two.google.address_of_account = ADDRESS
    two.sign_in()
    state = two.core.state()
    assert (state.view, state.account, state.sign_in_problem) == ("sign_in", OTHER, "other_account")
    assert two.client_id(ADDRESS) == "id.apps.googleusercontent.com"
    assert two.storage.refresh_token(ADDRESS) == ADDRESS


def test_an_account_is_the_same_however_google_writes_its_address(app):
    app.core.add_key(KEY_FILE)
    app.sign_in()
    app.core.sign_out(app.session())
    app.google.exchange_code = lambda key, *rest: PendingSignIn(key, ADDRESS, ADDRESS.title())
    app.sign_in()
    app.wait_for_scan()
    assert app.core.state().accounts == [KnownAccount(ADDRESS, True)]


def test_a_sign_in_that_cant_be_saved_leaves_the_account_signed_out(app, monkeypatch):
    app.core.add_key(KEY_FILE)

    def full(*args):
        raise OSError("disk full")

    monkeypatch.setattr(app.storage, "save_refresh_token", full)
    app.sign_in()
    assert (app.core.state().view, app.core.state().sign_in_problem) == ("setup", "not_saved")


def test_what_is_left_of_an_earlier_opening_cant_sign_out_the_new_one(app):
    app.core.add_key(KEY_FILE)
    app.sign_in()
    earlier = app.core.account()
    app.core.sign_out(app.session())
    app.sign_in()
    app.core._expire(earlier)
    app.wait_for_scan()
    assert app.storage.refresh_token(ADDRESS)


def test_a_damaged_account_doesnt_stop_the_others_or_the_app(two):
    two.core.switch(ADDRESS)
    for file in two.storage.account_dir(OTHER).glob("index.sqlite3*"):
        file.unlink()
    two.storage.database_file(OTHER).write_bytes(b"not a database" * 500)
    two.core.switch(OTHER)
    assert (two.core.state().view, two.core.state().account) == ("cant_open", OTHER)

    two.core.shutdown()
    two.restart()
    assert two.core.state().view == "cant_open"
    two.core.switch(ADDRESS)
    two.wait_for_scan()


def cut_in_half(database: Path) -> None:
    database.write_bytes(database.read_bytes()[: database.stat().st_size // 2])


def lose_a_page(database: Path) -> None:
    data = database.read_bytes()
    database.write_bytes(data[:4096] + bytes(4096) + data[8192:])


def lose_the_decisions(database: Path) -> None:
    """Nothing that the app does as it opens an account reads this part."""
    with closing(sqlite3.connect(database)) as connection:
        names = connection.execute("SELECT rootpage FROM sqlite_master WHERE name = 'ix_decisions_status'")
        [(page,)] = names.fetchall()
    data = database.read_bytes()
    database.write_bytes(data[: (page - 1) * 4096] + bytes(4096) + data[page * 4096 :])


def update_as_a_newer_version_would(database: Path) -> None:
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("UPDATE alembic_version SET version_num = 'fffffffffff1'")


@pytest.mark.parametrize(
    "change", [cut_in_half, lose_a_page, lose_the_decisions, update_as_a_newer_version_would]
)
def test_data_that_cant_be_read_is_left_as_it_is(two, change):
    message_id = two.core.account().index.list(ListRequest()).ids[0]
    two.core.account().marks.mark([message_id], "keep")
    two.core.switch(ADDRESS)
    two.wait_for_scan()
    database = two.storage.database_file(OTHER)
    change(database)
    changed = database.read_bytes()

    two.core.switch(OTHER)
    assert (two.core.state().view, two.core.state().account) == ("cant_open", OTHER)
    assert database.read_bytes() == changed


def test_damaged_settings_and_sign_ins_only_ask_to_sign_in_again(two):
    two.core.shutdown()
    (two.storage.root / "settings.json").write_bytes(b"{")
    (two.storage.account_dir(OTHER) / "sign-in.json").write_bytes(b"\xff")
    two.restart()
    state = two.core.state()
    assert (state.view, state.account) == ("sign_in", OTHER)
    assert state.accounts == [KnownAccount(OTHER, False), KnownAccount(ADDRESS, True)]
    two.core.switch(ADDRESS)
    two.wait_for_scan()


@pytest.mark.parametrize("saved", [{"accounts": [1]}, {"current_account": 5}, [], {"accounts": None}])
def test_settings_with_odd_values_dont_stop_the_app(two, saved):
    two.core.shutdown()
    (two.storage.root / "settings.json").write_text(json.dumps(saved))
    two.restart()
    assert {a.address for a in two.core.state().accounts} == {ADDRESS, OTHER}


def test_an_address_saved_in_two_spellings_is_one_account(app):
    app.storage.save_settings(Settings(ADDRESS.title(), [ADDRESS, ADDRESS.title()]))
    state = app.restart().state()
    assert (state.account, [a.address for a in state.accounts]) == (ADDRESS, [ADDRESS])


def test_a_sign_in_cut_off_while_being_written_isnt_left_on_the_disk(app):
    left = app.storage.account_dir(ADDRESS) / "sign-in.json.1234.tmp"
    left.parent.mkdir(parents=True)
    left.write_text("secret")
    app.restart()
    assert not left.exists()


def test_a_file_in_use_for_a_moment_is_still_replaced(tmp_path, monkeypatch):
    replace, tries = os.replace, []

    def in_use_twice(*args):  # as Windows says while a virus scanner reads it
        tries.append(args)
        if len(tries) < 3:
            raise PermissionError
        replace(*args)

    monkeypatch.setattr(os, "replace", in_use_twice)
    write_private(tmp_path / "file", b"new")
    assert [(f.name, f.read_bytes()) for f in tmp_path.iterdir()] == [("file", b"new")]


def test_a_folder_chosen_after_switching_changes_nothing(two, tmp_path, monkeypatch):
    earlier = two.core.account()

    def slow_choice():
        two.core.switch(ADDRESS)
        two.core.switch(OTHER)
        two.core.account().choose_options(save=True)
        return tmp_path

    monkeypatch.setattr("gmail_attachment_cleaner.saving.ask_for_folder", slow_choice)
    earlier.choose_folder()
    two.core.switch(ADDRESS)
    two.core.switch(OTHER)
    options = two.core.state().options
    assert (options.save, options.folder) == (True, None)


def test_nothing_starts_in_an_account_that_was_closed(two):
    earlier = two.core.account()
    earlier.marks.mark(["10"], "remove")
    two.core.switch(ADDRESS)
    with pytest.raises(CantRun):
        earlier.runner.run()
    earlier.scanner.start()
    assert not earlier.scanner.running


def test_an_undo_cant_start_in_an_account_being_left(two):
    clean(two, "10")
    finished(two)
    account = two.core.account()
    assert account.runner.release()
    with pytest.raises(CantRun):
        account.runner.undo(run_id=1)


def test_no_account_opens_once_the_app_is_closing(two):
    two.core.shutdown()
    two.core.switch(ADDRESS)
    with pytest.raises(NotSignedIn):
        two.core.account()


def test_runs_from_before_there_were_accounts_still_say_where_their_files_are():
    before = Options.model_validate_json('{"save": true, "folder": null}')
    assert before.save_folder().name == "Gmail Attachments"
