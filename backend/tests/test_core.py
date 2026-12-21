import json
from urllib.parse import parse_qs, urlparse

import pytest

from gmail_attachment_cleaner import reader
from gmail_attachment_cleaner.core import Core
from gmail_attachment_cleaner.google import KeyProblem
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
    app.core.sign_out()

    state = app.core.state()
    assert (state.view, state.key_added, state.account) == ("setup", True, ADDRESS)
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
    app.core.check_for_new_emails()
    wait_for(lambda: app.core.state().view == "sign_in_again")
    assert app.core.state().account == ADDRESS

    app.google.sign_in_expired = False
    app.sign_in()
    app.wait_for_scan()


def test_choosing_a_different_key_after_signing_out_uses_the_new_one(app):
    app.core.add_key(KEY_FILE)
    app.sign_in()
    app.wait_for_scan()
    app.core.sign_out()

    other = json.loads(KEY_FILE)
    other["installed"]["client_id"] = "other.apps.googleusercontent.com"
    app.core.add_key(json.dumps(other).encode())
    app.google.address_of_account = "other@example.com"
    app.sign_in()
    app.wait_for_scan()
    assert app.core.state().account == "other@example.com"
    saved_key = json.loads(app.storage.key_file("other@example.com").read_text())
    assert saved_key["installed"]["client_id"] == "other.apps.googleusercontent.com"
