"""Test A: sign in to the test account, or check that the saved sign-in still works.

    uv run signin.py spare.account@gmail.com
    uv run signin.py spare.account@gmail.com --link    # to use a different browser
    uv run signin.py --check
"""

import argparse
import json
import time
from datetime import datetime, timezone

from google_auth_oauthlib.flow import InstalledAppFlow

from common import ACCOUNT_FILE, CLIENT_FILE, SCOPES, TOKEN_FILE, Gmail, connect, stop, write_private

# A spare account is nearly empty. More than this suggests a real mailbox.
MAX_MESSAGES = 500


def first_profile(gmail):
    """The account's profile, allowing a few minutes for a newly enabled Gmail API to start working."""
    deadline = time.monotonic() + 300
    while True:
        try:
            return gmail.profile()
        except RuntimeError as error:
            if "Gmail API has not been used" not in str(error):
                raise
            if time.monotonic() > deadline:
                stop("the Gmail API isn't enabled for this project. Enable it in the Google Cloud console, then sign in again.")
            print("The Gmail API isn't available yet. Trying again in 15 seconds.")
            time.sleep(15)


def sign_in(address, open_browser):
    if not CLIENT_FILE.exists():
        stop(f"put the JSON file you downloaded from Google at {CLIENT_FILE}")
    if "installed" not in json.loads(CLIENT_FILE.read_text()):
        stop("this client isn't a 'Desktop app' client.")
    known = json.loads(ACCOUNT_FILE.read_text())["address"] if ACCOUNT_FILE.exists() else None
    if known and known.lower() != address.lower():
        stop(f"the test account is already set to {known}. Delete {ACCOUNT_FILE} to change it.")

    flow = InstalledAppFlow.from_client_secrets_file(CLIENT_FILE, SCOPES)
    creds = flow.run_local_server(host="127.0.0.1", port=0, open_browser=open_browser, login_hint=address)

    # Nothing is saved until the account is confirmed to be the test account.
    profile = first_profile(Gmail(creds))
    if profile["emailAddress"].lower() != address.lower():
        stop(f"you signed in as {profile['emailAddress']}, not {address}. Nothing was saved.")
    if not known and profile["messagesTotal"] > MAX_MESSAGES:
        stop(f"{address} has {profile['messagesTotal']} messages, so it doesn't look like a spare account. Nothing was saved.")

    now = datetime.now(timezone.utc).isoformat()
    write_private(TOKEN_FILE, creds.to_json())
    write_private(ACCOUNT_FILE, json.dumps({"address": profile["emailAddress"], "signed_in": now}))
    print(f"PASS  Signed in as {profile['emailAddress']} ({profile['messagesTotal']} messages).")
    print("Note whether Google showed an 'unverified app' warning.")


def check():
    profile = connect().profile()
    signed_in = datetime.fromisoformat(json.loads(ACCOUNT_FILE.read_text())["signed_in"])
    days = (datetime.now(timezone.utc) - signed_in).days
    print(f"PASS  The sign-in from {days} days ago still works for {profile['emailAddress']}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sign in to the test account.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("address", nargs="?", help="the spare Gmail account's address")
    group.add_argument("--check", action="store_true", help="check the saved sign-in")
    parser.add_argument("--link", action="store_true", help="print a link instead of opening the default browser")
    args = parser.parse_args()
    check() if args.check else sign_in(args.address, open_browser=not args.link)
