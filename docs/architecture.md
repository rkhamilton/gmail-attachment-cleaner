# Architecture

How the app is built and run. What it does is in [feature-list.md](feature-list.md). The Gmail approach was tested in [plans/google-api-test](plans/google-api-test/results.md).

## Running the app

- Users run the app from a clone of the repo. No built files are distributed. The interface is built on the user's computer.
- Global tools: git, [uv](https://docs.astral.sh/uv/) and [fnm](https://github.com/Schniz/fnm). Everything else is pinned by the project and installed inside it:
  - Python version in `backend/.python-version`, libraries in `backend/uv.lock`, installed into `backend/.venv`
  - Node version in `frontend/.node-version`, libraries in `frontend/package-lock.json`, installed into `frontend/node_modules`
- **The start command**, run from the repo folder: `uv run --project backend start` (`backend/src/gmail_attachment_cleaner/start.py`).
  - uv installs the Python libraries first, so installing and starting are one step.
  - If the interface's code or libraries changed since the last build, it installs the pinned Node with fnm, runs `npm ci` and `npm run build`, and records a hash of the inputs in `frontend/dist/.build-hash`.
  - If the app is already running, it opens the browser to that copy and exits.
  - Otherwise it starts the server on port 8765 (or a free port if that is taken) and opens the browser.
  - `--no-browser` prints the address instead. `--dev` is for developers (see below).

## Repo layout

| Folder | Contents |
|---|---|
| `backend/` | The Python server: a uv project with a `src/` layout, tests in `backend/tests/` |
| `frontend/` | The React interface: a Vite project, whole-app tests in `frontend/e2e/` |
| `scripts/` | Developer scripts, such as the Google API test |
| `docs/` | Feature list, roadmap, architecture, plans |

## Backend

- Python, with FastAPI. The modules in `backend/src/gmail_attachment_cleaner/`:

  | Module | What it does |
  |---|---|
  | `start.py` | The start command |
  | `server.py` | The web server: security checks, the API, the event stream, the built interface |
  | `core.py` | What the app is doing (its state) and the actions the interface can take. The server is a thin layer over it |
  | `google.py` | The Google key file, signing in, and refreshing access |
  | `imap.py` | Reading message details, and parts of messages, from All Mail over IMAP |
  | `reader.py` | The one shared IMAP connection per account: requests take turns by priority, and the pause after throttling |
  | `scan.py` | Building and refreshing an account's index |
  | `browse.py` | The message list, filter counts, search, saved views and the remembered place, all from the index |
  | `previews.py` | Fetching the start of each message's text and its thumbnails, for what is on screen and just ahead |
  | `content.py` | Decoding downloaded parts: text, HTML reduced to text, camera previews in JPEGs, thumbnails |
  | `files.py` | Whole files and whole messages, downloaded when the person asks, and the caches' limits |
  | `database.py`, `migrations/` | The index's tables, and Alembic migrations |
  | `storage.py` | Where files go, and the app-wide settings |
  | `openapi.py` | Prints the API description, for the interface's types |

- **Gmail access:**
  - IMAP for indexing and downloading attachments. It's fast, and gives sizes, labels and attachment details without downloading attachments.
  - The Gmail API for inserting copies, trashing, deleting and changing labels, and for the account's address at sign-in.
  - Both use the same sign-in, with full Gmail access (`https://mail.google.com/`).
  - When a message is processed, its exact labels and date are read from the API, because IMAP doesn't list categories and its dates can differ by minutes.
- **Gmail API limits** ([quotas](https://developers.google.com/workspace/gmail/api/guides/quotas)): 6,000 quota units per user per minute for each Cloud project. Reading a message costs 20 units with `format=metadata` (headers only) and 60 with `full` (needed for attachment names and sizes). So the API can index at most 100 messages a minute with attachment details, which is why indexing uses IMAP. Going over returns 403 `rateLimitExceeded` for the rest of the minute. Google is moving projects to new quota tiers; unenrolled projects get Standard Tier limits from April 2027. Each person's project shows its actual limits on the Gmail API's Quotas page in the Cloud console.
- **Open question for a later stage:** re-scans could use the API's `history.list`, Google's recommended way to sync a local copy, instead of IMAP. It returns exactly what was added, deleted or relabeled since a history ID, and would keep routine re-scans off IMAP.
- **Signing in** uses Google's flow for desktop apps with PKCE, redirecting back to the running server at `/oauth/callback`. Google and IMAP sit behind small interfaces (`Google`, `Mailbox`), so tests replace them with fakes.
- **One Gmail reader per account** (`reader.py`): everything that reads Gmail over IMAP (scans, text starts, thumbnails, downloads) shares one connection and sends one request at a time. Waiting requests go in order: what the person asked for (a file, a whole message), then what is on screen, then the scan, then warming up ahead. The connection closes after 5 minutes unused; a connection that has gone stale is replaced once. The reader owns the pause (below), so a throttled reply to any request, even while signing in, stops them all.
- **Scanning:** a first scan, a resumed scan and a re-scan are the same steps: search All Mail for `has:attachment`, refresh labels and read state for messages already indexed, fetch details for new ones (newest first), and drop messages that no longer match. The details include each attachment's IMAP part number and encoding, where the message text is (part number, type, character set, encoding), and the recipients (To, Cc and, in the sender's own copy, Bcc), so later stages can download just the parts they need. Each batch is saved as it arrives, so a scan resumes from what the index already holds. Scans run in a background thread, one at a time. They start when the app starts, after sign-in, and on request.
- **Browsing** (`browse.py`) answers the list, every filter panel's counts (each with its own filter left out), search and sort from the index alone. Measured on a fake index: a page of rows takes 35 ms and all the panels' counts 0.3 s at 50,000 emails. "Who sent it: Me" means sent from the account's address or labelled Sent or Draft; with only Me chosen, the Senders panel lists recipients. Dates are grouped by year and month in the computer's time zone.
- **Previews** (`previews.py`): the interface tells the server which rows are on screen as it scrolls (`POST /api/window`, at most every 150 ms). The server fetches for those rows, then two screens ahead in the direction of scrolling, then one behind, in batches of 10 messages, one IMAP command per set of part numbers. Queued work for rows that have left is dropped. After 3 s without scrolling it warms up the next 200 rows, a batch every 2 s. Text starts are the first 2 KB of the plain part (else the HTML, reduced to text), 200 characters kept. Thumbnails come from the camera preview in a JPEG's first 64 KB, else from the whole picture if under 1 MB, else the tile waits until the picture is opened. Results reach the interface as `previews` events on the event stream.
- **Downloads** (`files.py`): a whole attachment or message text is fetched only when the person asks, and kept. HEIC and other pictures a browser can't show are converted to JPEG. Only pictures, videos and sounds are ever served to the page, with `Content-Security-Policy: sandbox` and `nosniff`; anything else (an HTML or SVG file, say) opens in the computer's own app, from a copy in the temporary folder.
- **Caches** (`files.py`, `tidy`): thumbnails (500 MB) and downloaded files (1 GB, and 7 days unopened) are removed when their email leaves the index, then least recently used first past the limits. Checked at start and after each scan. Files opened in the computer's apps are cleared at the next start.
- **First principle for all Gmail access:** the app must never get the person's account throttled, limited or blocked, because they could lose access to their email. It stays well within Google's documented limits and uses only documented features.
- **Gmail's IMAP allowance:** Gmail limits how much each account can read over IMAP. Past the limit, it marks every reply `[THROTTLED]` and answers each command about 10 seconds late, for an hour or up to a day. Google doesn't document the limit (Workspace accounts get 2,500 MB of IMAP downloads a day). So scanning sends as few commands as it can:
  - Batches of up to 2,000 messages, with UIDs written as ranges and each command kept under 7,000 characters.
  - Re-scans use CONDSTORE: each scan records All Mail's `HIGHESTMODSEQ`, and the next one asks in one command for only the messages whose labels or read state changed since. Without CONDSTORE, it refreshes every known message in batches.
  - **At the first `[THROTTLED]` reply the app stops.** It closes the connection without sending even LOGOUT, keeps everything already saved, and sends nothing more to IMAP until a pause has passed: 1 hour, then 2, 4 and 8, then every 12 hours until a scan finishes. The pause is saved in `accounts/<address>/gmail-pause.json` and measured against the clock, so it survives sleep, wake and restarts. "Check for new emails" can't cut it short. Throttling is reported to last 1 to 24 hours, and to last longer when a client keeps going; few mail clients handle it at all (research of 2026-12-21).
  - The log records each scan's time and how much it downloaded.
  - During development, avoid repeated full scans of the test account: use a fresh `GAC_DATA_DIR` only when needed.
  - What triggers throttling is unknown. The test account was throttled after only megabytes of IMAP downloads, far below the published Workspace figure, so the app must expect it at any time.
  - **If throttling comes back** with these measures in place, on the test account or a real one, stop and raise it with the owner before going on: look at what the log says each scan downloaded, and consider further changes (fetching less per message, scanning less often, smaller or fewer preview batches). The log also records what each batch of previews downloaded.
- **Messages** are rebuilt with Python's email library, keeping the original header lines byte for byte and every picture in its original place.
- **Pictures:** Pillow, with pillow-heif for HEIC (it has ready-made versions for Intel and Apple Macs and Windows).
- **Video:** ffmpeg, from the `imageio-ffmpeg` package, installed with the other libraries.
- **Long jobs** (scanning, thumbnails, processing) run in the server process, and can resume after interruption from what the database holds. Progress reaches the interface by server-sent events.
- **Logs** go to `logs/app.log` in the app-data folder.

## Interface

- React and TypeScript, built with Vite.
- The server sends the whole app state (`AppState`) over server-sent events at `/api/events` whenever it changes, and the interface shows the screen that matches it. Rows that gained text or thumbnails come as `previews` events on the same stream. Actions are small POST requests. There is no page navigation yet.
- The message list uses TanStack Virtual: only rows near the screen exist in the page, fetched from the server 50 at a time. Every row has a fixed height for the thumbnail size (`rowHeight` in `browse/display.ts`, matched by the CSS), so nothing moves when text or thumbnails arrive. Thumbnails are served with year-long cache headers.
- Filters, sort, thumbnail size, the timeline's year and the first row on screen are saved on the server (`/api/place`) half a second after they change, and restored when the app opens.
- React Aria Components for accessible controls: keyboard use, focus and screen readers.
- TypeScript types for the server's data are generated from FastAPI's API description, so the two can't drift apart. `npm run api-types` in `frontend/` regenerates `src/api/openapi.json` and `src/api/schema.d.ts`, and a backend test fails if the committed description is out of date. The generator, openapi-typescript, needs TypeScript 5 while the project uses TypeScript 7, so the script runs it with `npx` at pinned versions instead of installing it.

## Data

| What | Where |
|---|---|
| Index, review statuses, saved views, queue, history | One SQLite database per account, `accounts/<address>/index.sqlite3`, through SQLAlchemy, with Alembic for changes to its structure between versions. WAL mode, so the interface reads while a scan writes |
| The Google key (OAuth client) for each account | `accounts/<address>/key.json`. A key chosen before signing in waits in `pending-key.json` |
| Current account, and whether Google ended its sign-in | `settings.json` |
| The running server's port, token and process ID | `running.json`, removed when the server stops |
| Thumbnails | `accounts/<address>/thumbnails/<message>-<part>.jpg`, at most 384 px a side |
| Downloaded files and whole message texts | `accounts/<address>/files/` |
| Files opened in the computer's apps | The system's temporary folder, in a `Gmail Attachment Cleaner` folder, emptied at start |
| The pause after Gmail throttled the account | `accounts/<address>/gmail-pause.json` |
| Google sign-in for each account | `accounts/<address>/sign-in.json`: the refresh token, in a file only the user can read, as gcloud keeps its sign-ins. Not the system keychain, because macOS asks for a password whenever the Python program reading it changes, such as after uv updates Python |
| Saved attachments, when saving is on | Folders set by the user. Defaults are in the feature list |

The app-data folder comes from `platformdirs` (on macOS, `~/Library/Application Support/Gmail Attachment Cleaner`). The `GAC_DATA_DIR` environment variable overrides it, for development and tests.

## Local server security

- The server listens only on this computer (`127.0.0.1`).
- Every request must name this server as its `Host` (`127.0.0.1` or `localhost` with the right port), which stops other websites reaching it by pointing their own name at 127.0.0.1.
- The start command opens the browser at `/api/session` with a token issued when the server starts. The server swaps it for an HttpOnly, SameSite=Strict cookie, which every API request needs. Without it, the page says to open the app with the start command.
- Requests that change anything must come with an `Origin` of the app's own page.
- Google's redirect back to `/oauth/callback` can't carry the cookie, so the OAuth `state` value is checked there instead.

## Tools for developers

| | Backend (in `backend/`) | Interface (in `frontend/`) |
|---|---|---|
| Tests | `uv run pytest` | `npm test` (Vitest) |
| Checks and formatting | `uv run ruff check` and `uv run ruff format` | `npm run lint` (oxlint and Prettier) and `npm run format` |
| Whole-app tests | | `npm run build`, then `npm run test:e2e` (Playwright, driving the real app with Google and Gmail replaced by fakes from `backend/tests/e2e_server.py`: one server starting from nothing, and one already signed in to 3,000 varied emails) |
| Tests against the test Gmail account | `uv run pytest -m live` | |

- Run `npm` commands through the pinned Node: `fnm exec --using=frontend/.node-version -- npm …`, or set up fnm in the shell so it switches on entering the folder.
- **Hot reload:** run `uv run --project backend start --dev`, then `npm run dev` in `frontend/`. The dev server on port 5173 passes API calls to the backend on port 8765.
- **Database changes:** edit `database.py`, then `uv run alembic revision --autogenerate -m "…"` in `backend/`. A test checks that the migrations build exactly the tables the code expects.
- **The test Gmail account:** `backend/tests/live/mailbox.py` fills it with realistic messages, changes them, compares the app's index with them, and deletes them. It uses the app's own sign-in, so sign in to the app with the test account first, and it stops unless the signed-in account is the one in `scratch/test-mailbox/config.json`. Run it from `backend/` as `uv run python -m tests.live.mailbox fill|change|check|clear|throttled`. `throttled` sends one NOOP to see whether Gmail is throttling the account.

## To check early

- Installing on an Intel Mac and on Windows, to confirm every library has a ready-made version for them, and that the start command can run `npm.cmd` through fnm on Windows.
- How much of a video must be downloaded to make its thumbnail.
