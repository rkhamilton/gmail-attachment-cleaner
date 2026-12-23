# Gmail Attachment Cleaner

A local web app that frees Google storage by removing or shrinking Gmail attachments while keeping the messages. The user-facing features are listed in `docs/feature-list.md`, and how the app is built is in `docs/architecture.md`. Read them before designing or building a feature.

This file is for developing the app. If the user wants to install or use it, follow `README.md` instead.

## Rules

- The app runs on localhost only. No data leaves the machine except calls to Google's APIs.
- Never commit OAuth client files, tokens, or anything from a real mailbox (messages, attachments, the local index).
- Never run code that changes a real Gmail account without the user's explicit approval.
- **The app must never get a user's Google account throttled, limited or blocked.** If it did, they could lose access to their own email. This is a critical failure, worse than any missing feature. Every design that talks to Google stays well within Google's documented limits, uses only documented features, and stops and tells the person when Google signals that it is slowing the account down.
- Never probe Google's limits or try undocumented behaviour by sending requests. Research first: read Google's current documentation (quotas, costs, limits) before writing any code that sends many requests, and use the documented numbers. Any test against a real Google endpoint stays well under those limits, sends no more requests than it needs, and is explained to the user and approved before it runs.
- The spare test Gmail account may be changed freely during development. Every developer tool or test that writes to Gmail first checks that it is signed in to the test account, and stops if it isn't.
- The app must work on macOS and Windows.
- If Gmail throttles an account during development, stop and raise it with the user before going on.
- Text in the app is for non-technical people: plain words, no jargon.
## Testing

- **While editing,** run only the tests for the files being changed.
- **Before a commit,** run every local test, with the files in parallel. Always include `test_runner.py`: it is the slowest backend file, and it protects against losing email.
- **Tests against real Google** (`-m live`) run only at planned checks, never routinely.
- No test may wait without a time limit.
- A fake that stands in for a library hides what the library does with a request. Test each kind of request through the real library too, without contacting Google.

## Code and plans

- Claude may commit as it goes in this project, whenever it judges a change complete. It still never pushes without being asked.

- When a change touches more files than it should, or its code is more complex than the feature it delivers, consider whether a refactor is the right fix. Always look for ways to simplify the code so it stays the right code for what the app does now.
- Plans written before the code (the feature list, architecture, roadmap and specs) don't bind us. When the code shows a better way, change the plan.
