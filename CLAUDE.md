# Gmail Attachment Cleaner

A local web app that frees Google storage by removing or shrinking Gmail attachments while keeping the messages. The user-facing features are listed in `docs/feature-list.md`. Read it before designing or building a feature.

This file is for developing the app. If the user wants to install or use it, follow `README.md` instead.

## Rules

- The app runs on localhost only. No data leaves the machine except calls to Google's APIs.
- Never commit OAuth client files, tokens, or anything from a real mailbox (messages, attachments, the local index).
- Never run code that changes a real Gmail account without the user's explicit approval.
- The app must work on macOS and Windows.
- Text in the app is for non-technical people: plain words, no jargon.
