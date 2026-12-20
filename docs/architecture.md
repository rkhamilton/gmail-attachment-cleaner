# Architecture

How the app is built and run. What it does is in [feature-list.md](feature-list.md). The Gmail approach was tested in [plans/google-api-test](plans/google-api-test/results.md).

## Running the app

- Users run the app from a clone of the repo. No built files are distributed. The interface is built on the user's computer.
- Global tools: git, [uv](https://docs.astral.sh/uv/) and [fnm](https://github.com/Schniz/fnm). Everything else is pinned by the project and installed inside it:
  - Python version in `.python-version`, libraries in `uv.lock`, installed into `backend/.venv`
  - Node version in `.node-version`, libraries in `package-lock.json`, installed into `frontend/node_modules`
- One start command builds the interface if its code has changed, starts the server, and opens the browser.

## Repo layout

| Folder | Contents |
|---|---|
| `backend/` | The Python server |
| `frontend/` | The React interface |
| `scripts/` | Developer scripts, such as the Google API test |
| `docs/` | Feature list, roadmap, architecture, plans |

## Backend

- Python, with FastAPI.
- **Gmail access:**
  - IMAP for indexing and downloading attachments. It's fast, and gives sizes, labels and attachment details without downloading attachments.
  - The Gmail API for inserting copies, trashing, deleting and changing labels.
  - Both use the same sign-in, with full Gmail access (`https://mail.google.com/`).
  - When a message is processed, its exact labels and date are read from the API, because IMAP doesn't list categories and its dates can differ by minutes.
- **Messages** are rebuilt with Python's email library, keeping the original header lines byte for byte and every picture in its original place.
- **Pictures:** Pillow, with pillow-heif for HEIC.
- **Video:** ffmpeg, from the `imageio-ffmpeg` package, installed with the other libraries.
- **Long jobs** (scanning, thumbnails, processing) run in the server process, with progress stored in the database so they can resume after interruption. Progress reaches the interface by server-sent events.

## Interface

- React and TypeScript, built with Vite.
- TanStack Virtual for the message list, so it handles thousands of rows.
- React Aria for accessible controls: keyboard use, focus and screen readers.
- TypeScript types for the server's data are generated from FastAPI's API description, so the two can't drift apart.

## Data

| What | Where |
|---|---|
| Index, review statuses, saved views, queue, history, job progress | One SQLite database per account, through SQLAlchemy, with Alembic for changes to its structure between versions |
| Thumbnails and settings | The system's app-data folder, found with `platformdirs` |
| Google sign-in for each account | The system keychain, through `keyring` |
| The OAuth client file for each account | The app-data folder |
| Saved attachments, when saving is on | Folders set by the user. Defaults are in the feature list |

## Local server security

- The server listens only on this computer (`127.0.0.1`).
- It rejects requests from other websites open in the same browser, by checking the `Host` and `Origin` headers and requiring a token issued when the app opens.

## Tools for developers

| | Backend | Interface |
|---|---|---|
| Tests | pytest | Vitest |
| Checks and formatting | Ruff | ESLint and Prettier |
| Whole-app tests | Playwright, driving the real app in a browser | |

## To check early

- Whether macOS asks for keychain access after uv updates Python, and how confusing it is.
- Installing on an Intel Mac and on Windows, to confirm every library has a ready-made version for them.
- How much of a video must be downloaded to make its thumbnail.
