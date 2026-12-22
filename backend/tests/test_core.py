import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from gmail_attachment_cleaner import reader
from gmail_attachment_cleaner.browse import ListRequest
from gmail_attachment_cleaner.core import Busy, Core, KnownAccount, NotSignedIn, UnknownAccount
from gmail_attachment_cleaner.google import KeyProblem
from gmail_attachment_cleaner.options import Options
from gmail_attachment_cleaner.runner import RunProgress
from gmail_attachment_cleaner.storage import Storage

from .conftest import wait_for
from .fakes import ADDRESS, KEY_FILE, FakeGmail, FakeGoogle, message

REDIRECT = "http://127.0.0.1:8765/oauth/callback"


class App:
    """A Core with fakes for Google and Gmail, sharing one data folder across restarts."""

    def __init__(self, tmp_path, gmail=None):
        self.storage = Storage(tmp_path)
        self.google = FakeGoogle()
        self.gmail = gmail or FakeGmail([message(1), message(2)])
        self.core = self.restart()

    def restart(self) -> Core:
        self.core = Core(self.storage, self.google, self.gmail.open, self.gmail.send)
        self.core.startup()
        return self.core

    def sign_in(self, error=None) -> None:
        url = self.core.begin_sign_in(REDIRECT)
        state = parse_qs(urlparse(url).query)["state"][0]
        assert self.core.finish_sign_in(state, None if error else "code", error)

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
    assert app.storage.refresh_token(ADDRESS) == "refresh-token"
    assert app.storage.key_file(ADDRESS).exists()
    assert not app.storage.pending_key_file.exists()


def test_cancelled_sign_in_says_so(app):
    app.core.add_key(KEY_FILE)
    app.sign_in(error="access_denied")
    state = app.core.state()
    assert (state.view, state.sign_in_problem) == ("setup", "cancelled")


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
    app.core.sign_out(ADDRESS)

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

OTHER = "other@example.com"


def add_other(app) -> None:
    other = json.loads(KEY_FILE)
    other["installed"]["client_id"] = "other.apps.googleusercontent.com"
    app.core.add_account()
    app.core.add_key(json.dumps(other).encode())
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

    def client_id(address):
        return json.loads(two.storage.key_file(address).read_text())["installed"]["client_id"]

    assert client_id(OTHER) == "other.apps.googleusercontent.com"
    assert client_id(ADDRESS) == json.loads(KEY_FILE)["installed"]["client_id"]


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


def test_a_request_about_another_account_than_the_open_one_is_refused(two):
    assert two.core.account(OTHER).address == OTHER
    with pytest.raises(NotSignedIn):
        two.core.account(ADDRESS)


def test_accounts_stay_as_they_are_while_one_is_cleaning(two):
    two.core.account().runner.progress = RunProgress("clean", 0, 0, 1)
    for change in (
        lambda: two.core.switch(ADDRESS),
        two.core.add_account,
        lambda: two.core.sign_out(OTHER),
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
    two.core.sign_out(OTHER)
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
    state = app.core.state()
    assert (state.view, state.account) == ("sign_in", ADDRESS)
    assert state.accounts == [KnownAccount(ADDRESS, signed_in=False)]


def test_each_account_saves_files_in_its_own_folder_unless_another_was_chosen(two, tmp_path):
    assert Path(two.core.state().save_folder).parts[-2:] == ("Gmail Attachments", OTHER)
    two.core.account().choose_options(folder=str(tmp_path))
    two.core.switch(ADDRESS)
    assert Path(two.core.state().save_folder).parts[-2:] == ("Gmail Attachments", ADDRESS)
    two.core.switch(OTHER)
    assert two.core.state().save_folder == str(tmp_path)


def test_runs_from_before_there_were_accounts_still_say_where_their_files_are():
    before = Options.model_validate_json('{"save": true, "folder": null}')
    assert before.save_folder().name == "Gmail Attachments"
