# Google API test

Step 1 of the [roadmap](../../roadmap.md). A short experiment to find out whether Google lets us do what the app depends on, before we design around it.

## Questions

1. Can a Personal mode client use every Gmail permission the app needs, including permanent delete?
2. Does a rebuilt message keep its date, conversation, labels, read state, headers and text?
3. Do undo and permanent delete work as the feature list describes?
4. What is the fastest way to index a large mailbox and make thumbnails?
5. Which image formats can mail apps show?

## Safety

- Use a spare personal Gmail account, never a real mailbox.
- Every script checks the signed-in address and stops if it isn't the test account.
- Scripts trash or delete only messages whose IDs they recorded earlier in the test.
- The scripts are in [`scripts/google-api-test/`](../../../scripts/google-api-test/README.md). The client file, tokens and anything downloaded from the mailbox go in `scratch/google-api-test/`, which git ignores.

## Setup

The owner does steps 1 to 3 in the browser. Write down every screen and snag, because users will follow the same path.

1. Sign in to Google as the test account. A Personal mode client works only for the account that created it.
2. Open the [Personal mode setup page](https://console.cloud.google.com/auth/overview/personal), choose **Desktop app**, and download the JSON file. Google shows the full secret only once.
3. Enable the Gmail API for the project if it wasn't enabled automatically.
4. Put test messages in the account:
   - **Sent from another account:** an email with several iPhone photos, one with a video, one with a PDF, one with pictures inside the text, and a conversation with replies where a middle message has an attachment.
   - **Sent from the test account:** one email with an attachment.
   - **Added by script:** a few messages with attachments, dated years ago.
5. In Gmail, give the messages a mix of labels: a custom label, Starred, Important, a category, read and unread.

## Tests

### A. Sign-in and permissions
- Sign in through the browser and request full Gmail access (`https://mail.google.com/`). It is the only permission that allows permanent delete.
- **Pass:** sign-in works with no "unverified app" warning, and the scripts can read messages.
- Use the saved sign-in again after at least 8 days. **Pass:** it still works.

### B. Remove attachments
For each test message: download it, build a copy without attachments and with a note added, insert the copy, then move the original to Trash.

**Pass**, checked by script and by eye in Gmail:
- The date is the original date, and a search of that date range finds the copy.
- The copy is in the same conversation, in the right position.
- Labels and read state match, including Inbox, Sent and categories.
- From, To, Cc, Subject, Date and Message-ID match the original.
- The text and formatting are intact, and the note is readable.
- Gmail shows the copy normally even though the trashed original has the same Message-ID.

### C. Downsize
- Repeat test B on the photo messages with smaller versions of the images.
- **Pass:** the same checks, and the images open in Gmail. Note whether iPhone HEIC photos need special handling.

### D. Undo and permanent delete
- **Undo:** restore one original from Trash and delete its copy. **Pass:** the mailbox looks as it did before.
- **Permanent delete:** delete one trashed original. **Pass:** it is gone, and its copy is unaffected.
- Note whether the account's storage total drops, and how long that takes.

### E. Speed
The index needs each message's date, sender, subject, size, labels and conversation, plus each attachment's name, type and size. Reading full messages through the Gmail API gives all of this, but Google's limits cap it at about 100 messages a minute. Compare that with two faster ways:

- **IMAP** (the protocol mail apps use): can return all of these details for many messages in one request, without downloading the attachments. It uses the same sign-in and permission, and its message IDs match the Gmail API's.
- **Gmail search:** one API request returns up to 500 message IDs. Searches such as `has:attachment larger:10M` can find the biggest messages first, so the user can start while the rest is indexed.

Steps:
- Use a script to add about 2,000 small messages with attachments. Index speed depends on the number of messages, not their size.
- Index them with IMAP and with the Gmail API. Compare the speed, and check that both give the same details.
- Estimate the time for mailboxes of 10,000 and 100,000 messages.
- Make photo thumbnails from only the first part of each file over IMAP, since many photos contain a small preview there. Note how often it works, and compare the time with downloading the whole photo.
- Watch for IMAP limits. Google publishes 2,500 MB of downloads a day for Workspace accounts and doesn't say what applies to personal accounts.

**Pass:** IMAP indexes at least 1,000 messages a minute with complete details.

### F. Image formats
Downsizing can save pictures in a newer format that makes smaller files, but only if mail apps can show it.

- Take a real email with photos shown inside the text, and add a copy of it for each format (JPEG, WebP, AVIF and HEIC), with the photos converted at about 2 megapixels. Keep the email's structure, as Downsize will.
- Compare the file sizes.
- Open each message in Gmail on the web and on a phone, and in any other mail app at hand. Note whether the picture shows inside the text, as an attachment preview, and when opened.

**Pass:** a format can be offered if every app tried shows it in all three places.

## If a test fails

| Result | What we'd do |
|---|---|
| Personal mode blocks full Gmail access | Use `gmail.modify` and drop permanent delete from the app |
| Personal mode blocks Gmail entirely | Choose another sign-in option |
| Copies lose their date, conversation or labels | Try Gmail's `import` method; if that fails too, rethink the approach before going further |
| Undo is unreliable | Remove it, or limit what the app promises |
| IMAP is blocked, incomplete or slow | Index through the Gmail API, biggest messages first, and let the user start while it continues |
| Thumbnails are too slow | Make them only for rows on screen, and show plain tiles for videos until played |

## Finish

Record the answers in `results.md` in this folder, and update `feature-list.md` where they change a feature. Keep the scripts.
