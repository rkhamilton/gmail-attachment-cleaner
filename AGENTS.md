# Gmail Attachment Cleaner

A local web app that frees Google storage by removing or shrinking Gmail attachments while keeping the emails.

This file is for developing the app. If the user wants to install or use it, follow `README.md` instead.

Before designing or building a feature, read:

- `docs/feature-list.md`: what the app does
- `docs/architecture.md`: why it is built this way, and what a change must not break

## Rules

- The app runs on localhost only. No data leaves the machine except calls to Google's APIs.
- Never commit OAuth client files, tokens, or anything from a real mailbox (messages, attachments, the local index).
- Never run code that changes a real Gmail account without the user's explicit approval.
- **The app must never get a user's Google account throttled, limited, or blocked.** If it did, they could lose access to their own email. This is a critical failure, worse than any missing feature. Every design that talks to Google stays well within Google's documented limits, uses only documented features, and stops and tells the person when Google signals that it is slowing the account down.
- Never probe Google's limits or try undocumented behavior by sending requests. Research first: read Google's current documentation (quotas, costs, limits) before writing any code that sends many requests, and use the documented numbers. Any test against a real Google endpoint stays well under those limits, sends no more requests than it needs, and is explained to the user and approved before it runs.
- If Gmail throttles an account during development, stop and raise it with the user before going on.
- The app must work on macOS and Windows.
- Text in the app is for non-technical people: plain words, no jargon.

## Commands

Run `npm` through fnm, which uses the version of Node that the project pins. On Windows, write `npm.cmd` instead of `npm` in these commands, because fnm can't find `npm` there.

| Task | Folder | Command |
|---|---|---|
| Start the app | repo root | `uv run --project backend start` |
| All backend tests, with the files in parallel | `backend/` | `uv run --with pytest-xdist pytest -n auto --dist loadfile` |
| Some backend tests | `backend/` | `uv run pytest tests/test_marks.py` |
| Check the backend code | `backend/` | `uv run ruff check .` |
| Interface tests | `frontend/` | `fnm exec --using=.node-version -- npm test` |
| Check the interface code | `frontend/` | `fnm exec --using=.node-version -- npm run lint` |
| Build the interface | `frontend/` | `fnm exec --using=.node-version -- npm run build` |
| Install the browser for the whole-app tests, once | `frontend/` | `fnm exec --using=.node-version -- npm exec playwright install chromium` |
| Whole-app tests, after building the interface | `frontend/` | `fnm exec --using=.node-version -- npm run test:e2e` |
| Update the interface's types after changing the server's API | `frontend/` | `fnm exec --using=.node-version -- npm run api-types` |

To try a change in the browser without a Google account, run the demo mailbox described in `CONTRIBUTING.md`.

## Testing

- **While editing,** run only the tests for the files being changed.
- **Before a commit that changes code,** run every local test, with the files in parallel. Always include `test_runner.py`: it is the slowest backend file, and it protects against losing email.
- No test may wait without a time limit.
- A fake that stands in for a library hides what the library does with a request. Test each kind of request through the real library too, without contacting Google.

### Testing with a real account

Most tests replace Google and Gmail with fakes. Tests marked `live` use a real test account instead.

- Run `live` tests only when the user has approved it, never routinely.
- The test account's email may be changed freely. Never use anyone's own mailbox.
- Every tool or test that writes to Gmail first checks that it is signed in to the test account, and stops if it isn't. The account's address is in `scratch/test-mailbox/config.json`, which each developer creates. Git ignores it.
- `backend/tests/live/mailbox.py` fills the test account with realistic emails and clears it again. The top of the file explains how to use it.
- Don't scan the whole test account over and over. Each scan counts toward Gmail's limits.

## Code

- When a change touches more files than it should, or its code is more complex than the feature it delivers, consider whether a refactor is the right fix. Always look for ways to simplify the code so it stays the right code for what the app does now.
- If a change makes the feature list or the architecture doc wrong, update that doc in the same change.

## Writing docs

- Write for someone who hasn't seen the code. Use complete sentences and everyday words.
- Say who does what, and why. If a situation isn't obvious, describe it with an example.
- Use Oxford commas and American spelling.
- Don't put to-do items or progress notes in the docs.
