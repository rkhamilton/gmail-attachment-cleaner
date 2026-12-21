"""The person's Google key, signing in, and the saved sign-in."""

import base64
import contextlib
import hashlib
import json
import secrets
from dataclasses import dataclass
from typing import Literal, Protocol
from urllib.parse import urlencode

import keyring
import keyring.errors
import requests

from . import APP_NAME

# Full Gmail access is the only permission that allows permanent delete.
SCOPE = "https://mail.google.com/"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
TIMEOUT = 30

type KeyProblemCode = Literal["not_a_key", "wrong_kind"]
type SignInProblemCode = Literal["cancelled", "missing_access", "api_not_enabled"]


class KeyProblem(Exception):
    def __init__(self, code: KeyProblemCode):
        super().__init__(code)
        self.code: KeyProblemCode = code


class SignInProblem(Exception):
    def __init__(self, code: SignInProblemCode):
        super().__init__(code)
        self.code: SignInProblemCode = code


class SignInExpired(Exception):
    """Google no longer accepts the saved sign-in."""


class NetworkError(Exception):
    """Google couldn't be reached."""


@dataclass(frozen=True)
class Key:
    """A Desktop app OAuth client, from the JSON file Google gives the person."""

    client_id: str
    client_secret: str
    auth_uri: str
    token_uri: str

    @classmethod
    def parse(cls, data: bytes) -> Key:
        try:
            content = json.loads(data)
        except ValueError, UnicodeDecodeError:
            raise KeyProblem("not_a_key") from None
        if not isinstance(content, dict):
            raise KeyProblem("not_a_key")
        if "installed" not in content:
            # A key for a web app or another kind of client has a different top-level section.
            if any(isinstance(section, dict) and "client_id" in section for section in content.values()):
                raise KeyProblem("wrong_kind")
            raise KeyProblem("not_a_key")
        section = content["installed"]
        try:
            return cls(
                section["client_id"], section["client_secret"], section["auth_uri"], section["token_uri"]
            )
        except KeyError, TypeError:
            raise KeyProblem("not_a_key") from None


@dataclass(frozen=True)
class SignIn:
    address: str
    refresh_token: str


@dataclass(frozen=True)
class PendingSignIn:
    """A sign-in that worked but couldn't finish, kept so the person can try again without signing in."""

    key: Key
    refresh_token: str
    access_token: str


def new_pkce() -> tuple[str, str]:
    """A PKCE code verifier and its challenge."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


class Google(Protocol):
    """Google's sign-in service and the Gmail profile. Replaced by a fake in tests."""

    def authorization_url(self, key: Key, redirect_uri: str, state: str, code_challenge: str) -> str: ...

    def exchange_code(self, key: Key, code: str, redirect_uri: str, code_verifier: str) -> PendingSignIn: ...

    def address(self, access_token: str) -> str: ...

    def access_token(self, key: Key, refresh_token: str) -> str: ...


class RealGoogle:
    def authorization_url(self, key: Key, redirect_uri: str, state: str, code_challenge: str) -> str:
        params = {
            "client_id": key.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            # Without this, Google returns a refresh token only the first time.
            "prompt": "consent",
        }
        return f"{key.auth_uri}?{urlencode(params)}"

    def exchange_code(self, key: Key, code: str, redirect_uri: str, code_verifier: str) -> PendingSignIn:
        response = self._post(
            key.token_uri,
            {
                "code": code,
                "client_id": key.client_id,
                "client_secret": key.client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": code_verifier,
            },
        )
        if not response.ok:
            raise SignInProblem("cancelled")
        tokens = response.json()
        # The person can untick permissions on Google's consent screen.
        if SCOPE not in tokens.get("scope", "").split() or "refresh_token" not in tokens:
            raise SignInProblem("missing_access")
        return PendingSignIn(key, tokens["refresh_token"], tokens["access_token"])

    def address(self, access_token: str) -> str:
        try:
            response = requests.get(
                PROFILE_URL, headers={"Authorization": f"Bearer {access_token}"}, timeout=TIMEOUT
            )
        except requests.RequestException as error:
            raise NetworkError() from error
        if response.status_code == 403 and _gmail_api_disabled(response):
            raise SignInProblem("api_not_enabled")
        response.raise_for_status()
        return response.json()["emailAddress"]

    def access_token(self, key: Key, refresh_token: str) -> str:
        response = self._post(
            key.token_uri,
            {
                "client_id": key.client_id,
                "client_secret": key.client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if response.status_code in (400, 401) and _error_code(response) in (
            "invalid_grant",
            "invalid_client",
        ):
            raise SignInExpired()
        response.raise_for_status()
        return response.json()["access_token"]

    @staticmethod
    def _post(url: str, data: dict) -> requests.Response:
        try:
            return requests.post(url, data=data, timeout=TIMEOUT)
        except requests.RequestException as error:
            raise NetworkError() from error


def _error_code(response: requests.Response) -> str | None:
    try:
        return response.json().get("error")
    except ValueError, AttributeError:
        return None


def _gmail_api_disabled(response: requests.Response) -> bool:
    try:
        details = response.json()["error"].get("details", [])
    except ValueError, KeyError, AttributeError:
        return "has not been used" in response.text
    return any(detail.get("reason") == "SERVICE_DISABLED" for detail in details) or (
        "has not been used" in response.text
    )


class SavedSignIns:
    """Refresh tokens in the system keychain, one per account.

    Only the refresh token is stored, because Windows Credential Manager limits the size of an entry.
    """

    def get(self, address: str) -> str | None:
        return keyring.get_password(APP_NAME, address.lower())

    def save(self, address: str, refresh_token: str) -> None:
        keyring.set_password(APP_NAME, address.lower(), refresh_token)

    def delete(self, address: str) -> None:
        with contextlib.suppress(keyring.errors.PasswordDeleteError):
            keyring.delete_password(APP_NAME, address.lower())
