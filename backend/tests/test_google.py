import base64
import hashlib
from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from gmail_attachment_cleaner import google
from gmail_attachment_cleaner.gmail import Request, send_to_google
from gmail_attachment_cleaner.google import Key, RealGoogle, SignInExpired, SignInProblem, new_pkce

from .fakes import KEY_FILE

KEY = Key.parse(KEY_FILE)


class Reply:
    def __init__(self, status: int, body: dict):
        self.status_code, self._body = status, body
        self.ok = status < 400
        self.text = str(body)

    def json(self):
        return self._body

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError(str(self.status_code))


@pytest.fixture
def reply(monkeypatch):
    """Make Google's next answer the given one."""

    def set_reply(status: int, body: dict):
        monkeypatch.setattr(google.requests, "post", lambda *a, **k: Reply(status, body))
        monkeypatch.setattr(google.requests, "get", lambda *a, **k: Reply(status, body))

    return set_reply


def test_sign_in_address_asks_for_full_gmail_access_offline_with_pkce():
    verifier, challenge = new_pkce()
    url = RealGoogle().authorization_url(KEY, "http://127.0.0.1:1/oauth/callback", "state1", challenge, None)
    query = parse_qs(urlparse(url).query)
    assert query["scope"] == ["https://mail.google.com/"]
    assert query["access_type"] == ["offline"]
    assert query["code_challenge_method"] == ["S256"]
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert query["code_challenge"] == [expected]


def test_google_offers_the_account_signing_in_again_and_a_choice_for_a_new_one():
    def asked(account):
        url = RealGoogle().authorization_url(KEY, "http://127.0.0.1:1/oauth/callback", "s", "c", account)
        query = parse_qs(urlparse(url).query)
        return query["prompt"], query.get("login_hint")

    assert asked("pat@example.com") == (["consent"], ["pat@example.com"])
    # Otherwise, Google could go straight on with an account that is in the app already.
    assert asked(None) == (["select_account consent"], None)


def test_sign_in_with_full_access_is_accepted(reply):
    reply(200, {"access_token": "a", "refresh_token": "r", "scope": "https://mail.google.com/"})
    pending = RealGoogle().exchange_code(KEY, "code", "uri", "verifier")
    assert (pending.refresh_token, pending.access_token) == ("r", "a")


def test_sign_in_without_full_access_is_refused(reply):
    reply(
        200,
        {
            "access_token": "a",
            "refresh_token": "r",
            "scope": "https://www.googleapis.com/auth/gmail.readonly",
        },
    )
    with pytest.raises(SignInProblem) as raised:
        RealGoogle().exchange_code(KEY, "code", "uri", "verifier")
    assert raised.value.code == "missing_access"


def test_gmail_api_not_enabled_is_recognised(reply):
    reply(403, {"error": {"code": 403, "details": [{"reason": "SERVICE_DISABLED"}]}})
    with pytest.raises(SignInProblem) as raised:
        RealGoogle().address("a")
    assert raised.value.code == "api_not_enabled"


def test_withdrawn_sign_in_is_recognised(reply):
    reply(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."})
    with pytest.raises(SignInExpired):
        RealGoogle().access_token(KEY, "r")


def test_no_network_is_reported_as_such(monkeypatch):
    def fail(*args, **kwargs):
        raise requests.ConnectionError()

    monkeypatch.setattr(google.requests, "post", fail)
    with pytest.raises(google.NetworkError) as raised:
        RealGoogle().access_token(KEY, "r")
    assert type(raised.value) is google.NetworkError


def test_a_server_that_isnt_googles_is_recognised(impostor, monkeypatch):
    server = impostor()
    address = f"https://127.0.0.1:{server.port}/"
    monkeypatch.setattr(google, "PROFILE_URL", address)
    for ask in (
        lambda: RealGoogle().access_token(replace(KEY, token_uri=address), "r"),
        lambda: RealGoogle().address("a"),
        lambda: send_to_google(Request("GET", address, "a")),
    ):
        with pytest.raises(google.Intercepted):
            ask()
    assert server.heard == []
