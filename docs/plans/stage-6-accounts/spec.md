# Stage 6: Multiple accounts

Building stage 6 of the [roadmap](../../roadmap.md). Features are in the [feature list](../../feature-list.md) (section 12).

## Status

Built, and tested with fakes, including switching in the whole app. Remaining: [the checks with a second real account](#to-check-with-real-accounts).

## Done when

1. From the account menu, a person can add a second Google account, with its own Google key, and switch between the two.
2. Each account has its own emails, choices, saved views, history, totals and folder for saved files, and nothing of one shows while the other is selected.
3. The app opens the account shown last.

## What the person sees

- **Account menu:** the account shown, with Sign out; then the other accounts, marked "(signed out)" if they are, and Add another account.
- **Add another account:** the setup steps, with Cancel, which goes back to the account shown before.
- **Signed out:** one screen, whether the person signed out or Google ended the sign-in. It offers Sign in with Google, and the menu still offers the other accounts.
- **While cleaning or undoing,** switching, adding and signing out are unavailable, and the menu says why.

## Decisions

- **One account is open at a time.** Switching closes the other completely: no scans, thumbnails or cleaning in the background. A clean waiting for the next day's allowance asks before it resumes, as it does after the app was closed.
- **Every request names the account the page shows,** and the server refuses one about another account. Attachments, runs and marks are numbered from 1 in each account, so a late request could otherwise act on the wrong one.
- **Pictures have the account in their address,** because the browser keeps them for a year by address.
- **The page reloads when the account changes,** so nothing under way for the old one is left over.
- **Saved files** go to `Gmail Attachments/<address>` unless the person chose a folder. Files saved before this stage are not moved, and the history still points to them.
- **Replacing an account's key:** add the account again with the new key. Its data is kept.
- **Not built:** removing an account and its data from the app. Signing out is enough for now.

## To check with real accounts

Needs a second Gmail account, its own Google key, and the owner at the screen.

- Google offers a choice of account when adding one, and the right account when signing in again.
- After switching, Open in Gmail opens the right account.
- Sign out and in again.
