# Architecture

The decisions behind how the app is built, and why. What it does is in [feature-list.md](feature-list.md); what each stage built is in its spec under [plans](plans/). For how something works now, read the code.

## Running the app

- People run the app from a clone of the repo; nothing built is distributed, and the interface is built on their computer. The only global tools are git, [uv](https://docs.astral.sh/uv/) and [fnm](https://github.com/Schniz/fnm). Python, Node and every library are pinned by the project and installed inside it, so one command installs and starts the app on macOS and Windows.
- The start command is `uv run --project backend start`, run from the repo folder.
- It runs on this computer only, as a local web server opened in the person's browser.

## Choices

- **Backend:** Python with FastAPI. **Interface:** React and TypeScript, built with Vite, with React Aria Components for keyboard use, focus and screen readers.
- **The server holds the state.** It pushes the whole app state to the interface over server-sent events, and the interface shows the screen that matches it. Long jobs (scans, thumbnails, processing) run in the server process and resume after interruption from what the database holds.
- **The interface's types are generated from the server's API description**, so the two can't drift apart. A backend test fails if the committed description is out of date.
- **One SQLite database per account**, through SQLAlchemy, with Alembic migrations. WAL mode, so the interface reads while a scan writes. Each account's data (index, thumbnails, downloads, statuses, history) stays separate.
- **One account is open at a time,** and the others do nothing in the background. The next opens only when every request of the last has ended, however long that takes: two of the same account at work could each add a copy of an email. Before the first change to a mailbox, the app asks Gmail whose it is.
- **Each opening of an account has its own random session.** Every request names the one its page shows, and the server refuses any other: attachments, runs and marks are numbered from 1 in each account, and undo from 1 at each opening, so a late request could otherwise act on the wrong thing. A page never changes its session; it reloads. Pictures have the session in their address, because the browser keeps them by address.
- **A sign-in belongs to the screen it was started from.** If the person has cancelled or moved on, it changes nothing when it finishes. Signing in again with a different account than the one shown is refused.
- **What improves the app is recorded, always, with no setting.** What each cleaned file and each picture read turned out to be, and what was downloaded and for what, stay in the database for good, because a real mailbox can be downloaded only so fast and what isn't recorded can't be found out later. A developer command, `report`, prints counts from it and nothing personal.
- **Pictures:** Pillow, with pillow-heif for HEIC. **Video:** ffmpeg from the `imageio-ffmpeg` package. Both install with the other libraries and have ready-made versions for Macs and Windows.
- **Messages are rebuilt** with Python's email library, keeping the original header lines byte for byte and every picture in its place.
- **The message list is virtual** (TanStack Virtual), so it handles tens of thousands of emails. Every row's height is known before anything is fetched from Gmail, so the list never jumps. The heights are worked out in `display.ts`, and `rows.css` must match them. The page scrolls as one, title included, so a small window still has room for the emails.
- **The interface holds the order of the whole list** and fetches rows by ID, so marking emails never moves or skips rows. The server works the order out once per set of filters and keeps nothing about the screen.
- **What the person decided about each email is kept by Gmail's message ID, apart from the index.** A scan can delete and rebuild the index at any time; the decisions can't be rebuilt, so nothing in a scan or a migration may drop them.

## Gmail access

- **First principle:** the app must never get the person's account throttled, limited or blocked, because they could lose access to their email. It stays well within Google's documented limits, uses only documented features, and stops and tells the person when Google signals that it is slowing the account down.
- **IMAP for reading, the Gmail API for changing.** IMAP returns sizes, labels and attachment details for thousands of messages per request without downloading attachments, and can download just part of a message. The API inserts the rebuilt copies, trashes, deletes and changes labels. When a message is processed, its exact labels and date come from the API, because IMAP doesn't show categories and its dates can differ by minutes. Both use one sign-in with full Gmail access (`https://mail.google.com/`).
- **Why not the API for reading:** it allows 6,000 quota units per user per minute ([quotas](https://developers.google.com/workspace/gmail/api/guides/quotas)). Reading a message with its attachment details costs 60, so at most 100 messages a minute. Going over returns 403 `rateLimitExceeded`. Google is moving projects to new quota tiers; each person's project shows its own limits in the Cloud console.
- **Gmail's IMAP allowance is undocumented.** Past it, Gmail marks replies `[THROTTLED]` and slows the account for an hour to a day, longer if a client keeps going. For Workspace accounts Google gives 2,500 MB a day down and 500 MB up ([bandwidth](https://knowledge.workspace.google.com/admin/gmail/gmail-bandwidth-limits)); it gives nothing for personal ones. The test account was throttled while mail apps on a Mac and an iPhone were also downloading it, so what set it off isn't known. People will have mail apps connected too, sharing the same allowance, so the app must expect it at any time. So:
  - **One connection per account, shared by everything that reads Gmail**, one request at a time, with what the person is looking at first.
  - **Few, large requests.** Re-scans ask only for what changed since the last scan (CONDSTORE).
  - **Gmail is read for what the person is about to see,** not the whole mailbox. Filling in ahead while they're idle is bounded, and thumbnails stop after 1,500 MB in 24 hours, until some of that is a day old. Most photos have a small preview in their first 64 KB, which is all that is read. A picture over 1 MB without one is downloaded whole only when it can be seen on screen and scrolling has stopped, because a mailbox can hold more of these than a day's allowance.
  - **Otherwise, whole files download only when the person asks.**
  - **At the first `[THROTTLED]` reply everything stops** for a pause that grows to every 12 hours. The pause is saved, so it survives sleep and restarts, and nothing in the app can cut it short.
  - **If throttling comes back** with these measures in place, stop and raise it with the owner before going on. The log records what each scan and each batch of previews downloaded.
- **The API has its own limits, separate from IMAP's:** the quota units above, and a daily bandwidth "equal to, but independent of, IMAP" ([errors](https://developers.google.com/workspace/gmail/api/guides/handle-errors)). The app counts the published cost of every API request before sending it, stays under 5,000 units in any 60 seconds, sends one at a time, and moves at most 1,500 MB down (500 MB in an hour) and 250 MB up in 24 hours. When a clean has used a day's allowance it ends, and a new one carries on when there is allowance again, so nothing else is blocked for days. If the app was closed at that time, it asks first. Automatic runs are always at least 15 minutes apart, so a wrong estimate can never have them start each other over and over.
- **Attachments are never downloaded to remove them,** unless the person asks to save them first. Only the parts being kept are read, so cleaning an email costs a few KB each way.
- **Emails to downsize, or whose files are saved first, are fetched whole over the API.** That is about a third more data than fetching file by file, but Google doesn't document how the API numbers an email's parts, and a wrong match would damage an email. Whole files use the API's allowance so that they don't take from the one that mail apps share.

## Changing emails

- **Nothing is lost at any interruption.** Each step is recorded before the next begins, the copy is read back and compared before the original goes to Trash, and files to be saved are on the disk, and checked, before that too.
- **The download is kept until its email is done, not the finished copy.** The copy is built from it, always the same, so one file serves for building, comparing and saving. Videos made smaller are kept beside it, because making one again takes minutes.
- **Videos keep their codec** (H.265 stays H.265, with its HDR), because converting HDR to ordinary color looked wrong. ffmpeg makes the picture and sound, but its date, place and camera information isn't readable by Apple's software, so the app copies the original's bytes in (`mp4.py`). Each new video is played through and compared with the original before it is used.
- **ffmpeg reads files from strangers,** so it is told the format and may open only that one file.
- **Of pictures, only JPEG and HEIC are made smaller,** because only those can be shrunk simply and reliably. All photo information is carried over as the original bytes, not rewritten, since a library drops what it doesn't understand. A picture that wouldn't come out at least 20% smaller, or whose information can't all be kept, is left as it is.
- **Open question for a later stage:** re-scans could use the API's `history.list`, Google's recommended way to keep a local copy in sync, to keep routine re-scans off IMAP.

## Signing in and stored secrets

- Google's flow for desktop apps with PKCE, redirecting back to the running server. Each person makes their own OAuth client in Google's Personal mode; the README walks them through it.
- **The refresh token is kept in a file only the user can read**, as gcloud keeps its sign-ins, not in the system keychain. macOS asks for a password whenever the program reading the keychain changes, which happens every time uv updates Python.
- App data lives in the platform's app-data folder (`platformdirs`). `GAC_DATA_DIR` overrides it for development and tests.

## Local server security

The server listens on `127.0.0.1` only, but any website the person visits could still try to reach it. So:

- Every request must name this server as its `Host`, which stops other websites reaching it by pointing their own name at 127.0.0.1.
- The start command opens the app with a one-time token, which the server swaps for an HttpOnly, SameSite=Strict cookie that every API request needs.
- Requests that change anything must come from the app's own page (`Origin`).
- Google's redirect back can't carry the cookie, so the OAuth `state` value is checked there instead.
- **Attachments are untrusted.** Only pictures, videos and sounds are shown inside the app, sandboxed. Anything else, HTML and SVG included, opens in the computer's own app, because a page served by the app could act as the app. Files opened that way are marked as downloaded from the internet, as browsers mark them, so macOS and Windows check a program or script before it runs. An email's HTML is never shown as a page.

## Developing

- Commands are in `backend/pyproject.toml` and `frontend/package.json`. Run `npm` through the pinned Node: `fnm exec --using=frontend/.node-version -- npm …`.
- Google and Gmail sit behind small interfaces, so tests use fakes. The whole-app tests (Playwright) drive the real app against fake servers from `backend/tests/e2e_server.py`.
- **The test Gmail account:** `backend/tests/live/mailbox.py` fills it with realistic messages, changes them, checks the app's index against them, and clears them. It stops unless the app is closed and signed in to the account named in `scratch/test-mailbox/config.json`, and what is in the mailbox fits a test account. Tests against it are marked `live` and are run only with the owner's approval. Avoid repeated full scans of it.

## To check early

- Installing on an Intel Mac and on Windows, including the start command running `npm.cmd` through fnm on Windows.
