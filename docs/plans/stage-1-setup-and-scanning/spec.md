# Stage 1: Setup, sign-in and scanning

Building stage 1 of the [roadmap](../../roadmap.md). Features are in the [feature list](../../feature-list.md) (sections 1 and 2), and the technical choices are in the [architecture](../../architecture.md).

## Status

Built, and tested with fakes for Google and Gmail. What remains is the checks that need the real test account, a person at the screen, or other computers: see [To check during this stage](#to-check-during-this-stage).

## Done when

On macOS (Apple silicon and Intel) and Windows, a person following the README can:

1. Run one command that installs everything the app needs, starts it, and opens it in the browser.
2. Follow the setup page to add their Google key and sign in.
3. Watch the app find their emails with attachments, and see the total when it finishes.
4. Close the app and start it again: it remembers the account, checks for new emails, and resumes an unfinished scan.
5. Sign out, and see a clear "Sign in again" screen when Google ends the sign-in.

The app writes nothing to Gmail in this stage. It only reads.

## Not in this stage

| What | When |
|---|---|
| Message list, filters, previews | Stage 2 |
| Thumbnails | Stage 2, where they are first seen. Making them needs downloads the scan doesn't |
| The start of each message's text | Stage 2. IMAP doesn't give it in the index request, so it needs its own small download |
| Choosing a different Gmail search than `has:attachment` | Later, if needed |
| Adding a second account, switching accounts | Stage 6. The data is kept per account from the start |
| Anything that changes Gmail | Stage 4 onward |

## Screens

The interface asks the server what state the app is in (needs a key, needs sign-in, scanning, ready) and shows the matching screen. Stage 1 needs no page navigation. Text is large (18 px base), and every control works by keyboard.

### Setup

Shown on first run, as three numbered steps. Finished steps show a tick.

> **Set up Gmail Attachment Cleaner**
> This app lets you free up Google storage by removing or shrinking email attachments that you select. It runs only on this computer. Nothing in your Gmail changes until you choose to.

**Step 1: Add your Google key**
> Choose the file you downloaded from Google during setup. Its name starts with `client_secret` and ends with `.json`.
> [Choose file]
> Don't have it yet? Follow the steps under "Connect the app to your Gmail" in the app's README file.

Once the key is added, the step says "Your key is added" with a **Choose a different file** link.

| Problem | Message |
|---|---|
| Not a Google key file | This isn't the file from Google. Look for a file whose name starts with client_secret and ends with .json. |
| A key for a different kind of app | This key is for a different kind of app. On Google's setup page, choose **Desktop app**, then download the file again. |

**Step 2: Sign in to Google**
> Sign in with the Gmail account you want to clean up. It must be the account you used to create the key.
> Google will ask to let this app read, change and delete your email. The app needs this to clean up attachments later. Allow all of it.
> [Sign in with Google]

| Problem | Message |
|---|---|
| Google refused, or the person cancelled | Google didn't finish signing you in. Check that you're signing in with the account you used to create the key, then try again. |
| Full access not allowed (a box was left unticked) | The app wasn't given full access to your email. Sign in again and allow everything Google asks for. |
| Gmail API not turned on | Gmail access isn't turned on for your key yet. Open the Gmail API page, check that your project is selected at the top, and click **Enable**. It can take a few minutes to start working. [Open the Gmail API page] [Try again] |

**Step 3: Find your emails with attachments.** Starts on its own after sign-in, and shows the scan screen.

### Scan

> **Finding your emails with attachments**
> Checked 12,400 of 38,200 emails. About 2 minutes left.
> (progress bar)
> If the app is closed, it carries on from where it stopped the next time you open it.

The count appears after a brief "Counting your emails…". When a scan stops on a problem:

| Problem | Message |
|---|---|
| Gmail can't be reached | Can't reach Gmail. Check your internet connection. The app will try again in 1 minute. [Try now] |
| All Mail is hidden from IMAP in Gmail's settings | Gmail isn't letting the app see all your emails. In Gmail on the web, open Settings, then See all settings, then Labels. Next to All Mail, tick Show in IMAP. Then click Try again. [Try again] |
| Anything else (details go to the log file) | Something went wrong while checking your emails. [Try again] |

### Finished

A placeholder for the message list, which replaces it in stage 2.

> **38,200 emails with attachments**
> Their attachments take up 61.8 GB.
> Last checked today at 3:14 pm. [Check for new emails]

Once a scan has finished, later scans (at start, or from the button) show their progress and problems on this screen instead of the Scan screen.

### Account and sign-out

The top of every screen after sign-in shows the account's address with a menu containing **Sign out**.

> **Sign out of name@gmail.com?**
> Your email stays as it is, and the app keeps what it has found so far. [Sign out] [Cancel]

After signing out, the setup page opens at step 2. The key stays.

### Sign in again

Shown whenever Google no longer accepts the saved sign-in.

> **Please sign in again**
> Google has signed the app out of name@gmail.com. This happens from time to time. Nothing has been lost. [Sign in with Google]

## How it works

### Start command

- One command from the repo folder: `uv run --project backend start`. uv installs the Python libraries on first run, so installing and starting are the same step.
- `start` then:
  1. Checks that fnm is installed, and explains in plain words how to install it if not.
  2. Installs the pinned Node version with fnm, and builds the interface if its code or libraries changed since the last build (a hash stored with the build).
  3. If the app is already running, opens the browser to it and exits.
  4. Otherwise starts the server and opens the browser.
- Developers can run Vite's dev server against the backend instead, with hot reload: `start --dev` skips the build, allows the Vite page's origin, and opens the app through Vite.

### Local server and security

- FastAPI on `127.0.0.1`, on a fixed port with a fallback to a free one. A file in the app-data folder records the running port and token, so a second `start` can find it.
- Every request must have a `Host` of `127.0.0.1` or `localhost` with the right port. Requests that change anything must have an `Origin` from the app.
- `start` opens the browser with a one-time token in the address. The server swaps it for a cookie that every API request needs, and removes the token from the address. Opening the app's address without the cookie shows "Open the app with the start command".
- The Google sign-in callback can't rely on the cookie, so it is checked by the OAuth `state` value instead.
- Progress reaches the interface by server-sent events.

### Google key and sign-in

- The key file is chosen in the browser and checked by the server: it must be JSON with an `installed` section (a Desktop app key).
- Sign-in uses Google's flow for desktop apps, with PKCE, redirecting back to the running server. It asks for full Gmail access (`https://mail.google.com/`). The scopes Google returns are checked, because the person can untick boxes on Google's consent screen.
- After sign-in, the app reads the account's address from the Gmail API. This is also where a Gmail API that isn't enabled shows up.
- The key and the refresh token are stored in the account's app-data folder, in files only the user can read. The system keychain was tried first, but macOS asks for a password whenever the Python program reading it changes.
- When a refresh fails because Google withdrew the sign-in, the app shows the Sign in again screen. Other failures, such as no internet, are retried.

### Scanning

- IMAP over `imap.gmail.com`, signed in with the same token (XOAUTH2).
- The All Mail folder is found by its special-use flag (`\All`), because its name is translated in other languages. Trash and Spam aren't scanned.
- The Gmail search `has:attachment` returns the message numbers (UIDs). Details are then requested in batches of up to 2,000, newest first, without downloading attachments: Gmail's message and conversation IDs, labels, read state, date, size, sender name and address, subject, each attachment's part number, name, type, size, encoding, and whether it is shown inside the text, and the part number, type, character set, encoding and size of each part holding the message text. The encodings and text parts are for stage 2, which downloads the start of photos and of the message text; they come from the same reply, so they cost nothing extra, but adding them later would mean fetching every message again.
- Each batch is saved in one database transaction, so an interrupted scan loses at most one batch.
- **First scan, resumed scan and re-scan are the same steps:**
  1. Search again, which takes seconds.
  2. Fetch details for messages not yet in the index.
  3. For messages already in the index, ask in one command (CONDSTORE's `CHANGEDSINCE`) for the labels and read state of those that changed since the last scan. Without CONDSTORE, fetch labels and read state for all of them.
  4. Remove messages that no longer match.
  5. If the folder's `UIDVALIDITY` changed, start the index again.
- A scan runs when the app starts, after sign-in, and from **Check for new emails**. One scan runs at a time. A scan left unfinished when the app stopped resumes when it starts.
- Messages that match the search but have no attachment parts stay in the index, so they aren't fetched again, and are left out of the totals.
- Short network failures are retried with a growing wait. Longer ones show the "Can't reach Gmail" message.
- When Gmail marks a reply `[THROTTLED]`, the scan stops at once and the app pauses all IMAP use for the account: 1 hour, then 2, 4 and 8, then every 12 hours until a scan finishes. The pause survives sleep and restarts. The screen says: "Gmail has asked the app to pause for a while. To keep your account safe, it will try again today at 3:15 pm, even if you close it and open it again. Nothing is lost." There is no button to try sooner.

### Data

- App-data folder from `platformdirs`. It contains an `accounts/<address>/` folder per account, holding the key and the database, plus an app-wide settings file recording the current account.
- SQLite in WAL mode, so the interface can read while a scan writes. Tables for messages, attachments, message labels and scans, with only the columns this stage uses. Alembic brings each account's database up to date at start.

### Repo

`backend/` is a uv project with a `src/` layout, with its tests under `backend/tests/`. `frontend/` is a Vite project. Both follow their standard layouts.

## Test mailbox tool

A developer command that fills the test account with realistic messages and changes them between scans. It is `backend/tests/live/mailbox.py`, next to the live tests that use it, and it uses the app's own sign-in: sign in to the app with the test account first.

- **Safety:** the test account's address is in `scratch/test-mailbox/config.json`, which git ignores. The tool refuses to run unless the signed-in account matches it, as CLAUDE.md requires.
- **`fill`:** adds a fixed set of messages, the same each time from a seed, and writes down what it added for the tests to compare with:
  - dates spread over about 15 years, many senders, a few domains with many senders
  - photos, a video, PDFs, Office files, other files, pictures shown inside the text, and a forwarded email as an attachment
  - file names with accents and non-Latin letters
  - conversations whose replies repeat earlier attachments
  - a mix of labels, categories, starred, important, read and unread
  - some messages without attachments, which the scan must skip
  - a few large messages
- **`change`:** adds, deletes and relabels some of its own messages, and marks some read or unread.
- **`check`:** compares the app's index of the test account with what the tool added.
- **`clear`:** deletes only the messages the tool added, found by a label and a header it puts on each one.

## Tests

- **Backend (pytest), run by default with no network:**
  - parsing attachment details from IMAP: nested parts, encoded and split file names, pictures in the text, forwarded emails, missing names
  - the scan steps: new, deleted and relabeled messages, interrupted and resumed scans, and a changed `UIDVALIDITY`, against a fake IMAP connection
  - key file checks, scope checks, and the Sign in again path
  - the server's `Host`, `Origin` and token checks
  - database setup from empty
- **Against the test account, run on request (`pytest -m live`, after `fill`):** scan and compare the index with what the tool wrote down; stop a scan partway, scan again, and compare; then `change`, re-scan, and compare again.
- **Interface (Vitest):** each screen and each error message, from fake server states.
- **Whole app (Playwright):** setup to Finished and sign-out, with Google and Gmail replaced by fakes (`backend/tests/e2e_server.py`).
- **By hand, on macOS and Windows:** a real sign-in from a fresh clone.

## To check during this stage

Done:

- The app is signed in to the test account (its sign-in is in the app-data folder), and the test mailbox tool's `fill` has added its 101 messages.
- What Google shows during sign-in: no "unverified app" warning, but Google names the app after the person's Cloud project, "personal-mode-app" by default. The README has a step for renaming it, and the test project's app is now "attachment-cleaner-app".

Remaining, in order:

1. **Done: Gmail has stopped throttling the test account.** On 2026-12-21 every IMAP reply came about 10 seconds late, still so at 12:58; at 17:38 a check (`uv run python -m tests.live.mailbox throttled` in `backend/`, one NOOP) was answered at once. It isn't known what set it off: the test scans, or the Mail apps on a Mac and an iPhone, which were also downloading the account. Those are now turned off, so any throttling from here on comes from this project. Check at most once an hour if it comes back.
2. **Done: the live scan tests pass** (2026-12-21, `uv run pytest -m live tests/live/test_live_scan.py`), with no throttling. They found that every re-scan failed: Python's `imaplib` doesn't accept FETCH modifiers as a separate argument. The fakes stand in for `imaplib`, so `test_imap.py` now also checks what it makes of each request, and `test_gmail.py` does the same for the web library.
3. **Start the app again** and check that it picks up the saved sign-in from its file and re-scans quickly. Sign out and back in once to confirm that Google shows "attachment-cleaner-app".
4. On or after 2026-12-28: the saved sign-in from 2026-12-20 still works (`scripts/google-api-test/signin.py --check`). This finishes the Google API test.
5. A fresh install on an Intel Mac and on Windows, following the README. On Windows, the start command runs `npm.cmd` through fnm, which hasn't been tried.
6. Scan time on a large real mailbox, read-only, with the owner's approval.
