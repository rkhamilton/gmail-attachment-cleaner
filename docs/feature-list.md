# Gmail Attachment Cleaner — Feature list

## Purpose
A local web app for freeing Google storage. It lets the user page through Gmail messages that have attachments, preview the attachments visually, decide what to do with each message over one or more sessions, and then remove or shrink the attachments while keeping each message's text and metadata.

## Audience and distribution
- Published as a public GitHub repo for anyone to use, including non-technical people such as elderly parents. Their path is to tell their Claude to "set this up and run it for me" from the repo.
- Runs on macOS and Windows (Linux is a nice-to-have).
- **Repo contents for setup:**
  - `README.md`: the landing page for people and for AI assistants helping them use the app. It explains what the app does, with screenshots, and gives step-by-step setup and run instructions in plain language. It covers checking and installing prerequisites, walking the user through creating their own Personal mode Google OAuth client in the Google Cloud console (one action at a time, telling the user exactly what to click), starting the app, and opening it in the browser.
  - Single-command install and start.
- **In-app setup page:** on first run, the app checks prerequisites and the OAuth configuration and explains in plain words anything that is missing.
- When the Google sign-in expires, the app shows a clear "Sign in again" prompt.

## Constraints
- Runs on localhost only. Apart from calls to Google's APIs, no data leaves the machine.
- Each user signs in with their own Google OAuth client, created in Google's Personal mode. A Personal mode client works only for the Google account that created it, so each connected account needs its own client. Clients and tokens are stored locally.
- Nothing is permanently deleted without an explicit, plainly worded confirmation.
- **Plain-language UI:** large readable text, no jargon, and safe defaults throughout (originals go to Trash).

## Features

### 1. Sign-in
- Sign in with Google. Show the connected account and allow sign-out. More than one account can be added (section 12).

### 2. Indexing
- Scan messages matching a Gmail query (default: `has:attachment`).
- Keep a local index of message metadata (date, sender, subject, size, labels, thread), attachment metadata (filename, type, size) and review status.
- Fetch picture thumbnails and the start of each message's text for what is on screen and just ahead, and keep them locally within set limits. Videos show a tile with a play symbol.
- Scans show progress, can be resumed after interruption, and re-scan incrementally (only new or changed messages).

### 3. Layout
The screen has one main working area, the **message list**. Everything else either narrows down what the list shows or summarizes it. All marking, selecting and processing happens in the list.

- **Header** (summary only, no navigation or actions):
  - the account switcher (section 12)
  - the search box
  - totals: attachment storage, review progress ("1,240 of 3,900 messages reviewed"), and **Saved so far** for this account (space freed, plus space still waiting in Trash)
  - a keyboard shortcuts button
- **Left sidebar:**
  - **Navigation, at the top.** It is the only navigation in the app:
    - **Review:** the message list, with a count of unreviewed messages.
    - **Queue:** a prominent card showing how many messages are queued and how much space they will free, with a "Review and run" prompt. It is visually strong when the queue has items and quiet when it is empty. The queue is the only place processing starts.
    - **History:** past runs and space saved (section 12).
  - **Filter panels** below the navigation (section 5). They are shown only in Review.
- **Main pane:** the message list (section 4), or the History page. Active filters appear above the list as removable chips, with a **Clear all** option.
- **The Queue is never filtered:** it always shows exactly the work that Run queue will do. Going back to Review restores the Review filters, sort order and scroll position.

### 4. Message list
- A Gmail-style list with one row per message. Each row shows:
  - a checkbox and a status badge
  - sender, subject and the start of the message text. For an email the person sent, the recipients ("To: Pat Doe and 2 others") and a **Sent** badge instead of the sender. Sent emails are often the best to clean, because the person already has the originals.
  - date and total size
  - below that, a **thumbnail strip** that runs the full width of the pane. It shows picture thumbnails and video tiles, plus file-type tiles (name and size) for PDF, Office and other files. When there are more attachments than fit, the strip scrolls horizontally. An attachment that also appears in another message of the same conversation is marked as a repeat.
- **Thumbnail size** setting: small, medium or large. Medium is the default, and large is better for readability.
- Each row has an **Open in Gmail** link that opens its thread in the Gmail website. Message body text can be expanded within the row.
- Sorted biggest first by default. The list can also be sorted by date or sender.
- Footer totals: message count and size for the current filter and for the current selection.
- Scrolling is smooth at any speed: rows never jump, every attachment shows its name and size at once, and thumbnails are fetched ahead of the scroll, filled in while the app is idle, and kept on the computer. The list handles thousands of messages without paging.

### 5. Filter panels (sidebar)
Each panel lists its values together with a message count and total size. The counts reflect the other active filters, so the panels always describe what the list could show. Clicking a value filters the list. Ctrl or Cmd-click selects several values within one panel.

- **Status:** Unreviewed (the default), Keep, Failed, All. Queued messages are reached through Queue in the navigation, and cleaned ones through History.
- **Who sent it:** Others or Me.
- **Senders:** sorted by total size, with a toggle to group by domain and a type-to-find box. With Me chosen above, it lists the people the emails were sent to.
- **Timeline:** a small bar chart of storage by year. Clicking a year narrows the list to that year and breaks the chart down by month. The user can also drag across bars to select a range.
- **File type:** image / video / document / other.
- **Size:** over 25 MB, 10–25 MB, 5–10 MB, 1–5 MB, under 1 MB.
- **Labels:** Gmail labels.
- **Saved views:** named filter combinations, such as "Videos over 20 MB before 2020". The current filters can be saved as a new view.

### 6. Previewing
- Clicking a thumbnail opens a lightbox:
  - images at full size
  - video in a player (the full file is downloaded only when it plays)
  - next/previous navigation through the message's attachments
- The email can be marked from the lightbox, by button or with the same keys as in the list.
- Clicking a PDF, Office or other file tile opens the file in the system's default app.

### 7. Review status and the queue
- Each message has a status:
  - **Unreviewed**
  - **Keep:** leave as is and hide from the default view
  - **Remove attachments**
  - **Downsize**
  - **Failed:** a run couldn't clean it. The row says why, and it can be queued again.
- Marking a message only records a decision. Nothing changes in Gmail until the queue is run.
- Statuses persist across sessions. The app also remembers the last filters, sort order and scroll position, so returning later picks up where the user left off.
- **Queue view:** the message list showing only messages marked Remove attachments or Downsize. A banner at the top shows the number of queued messages, how many are set to Remove and how many to Downsize, the total space they will free, and the **Run queue** button. Each row shows the space it will free. Marking a message Keep or Unreviewed takes it out of the queue.
- After each mark, a brief message says what happened and offers **Undo**. For Remove or Downsize it names the queue and its new total.
- In Review, marked messages stay in place in the list, faded, until the filters or view change. In the Queue, a message taken out of the queue leaves the list at once.
- A mark that can't apply, such as Downsize on a message with no pictures or videos, or Remove attachments on a draft or a signed or encrypted message, leaves the message's status as it was, and the app says so.
- Any status can be changed back to Unreviewed at any time before processing.

### 8. Selection and marking
- A checkbox on each row, shift-click to select a range, select all in the current filter, and clear selection.
- Changing the filters clears the selection, as in Gmail. Changing the sort order keeps it.
- **Nothing acts on messages that aren't in the current list.** Select all covers the whole list, including rows scrolled off screen.
- Rows can be marked one at a time or in bulk. For example, choose a sender in the sidebar, select all, then mark them all Keep.
- **Whole conversations:** a button on a row brings the rest of its conversation into the list, under that row, so those messages can be selected and marked too. Replies often carry the same attachments as earlier messages.

### 9. Processing (when the queue runs)
For each queued message:
1. Optionally, save the original attachments to the computer, organized as `<account email>/YYYY/MM/sender/`. This is off by default. The folders are settings, with defaults by type: pictures in `~/Pictures/Gmail Attachment Cleaner`, videos in `~/Movies/Gmail Attachment Cleaner`, and other files in `~/Documents/Gmail Attachment Cleaner`.
2. Build a copy of the message with all original headers unchanged:
   - **Remove attachments:** drop every attachment, including inline images, and add a short note to the body listing each removed file's name and size, and where it was saved if saving is on.
   - **Downsize:** replace each image with a resized, recompressed version. Settings: maximum resolution in megapixels, file format (JPEG, the default, or WebP), and quality. Videos can optionally be re-encoded smaller (presets: e.g. 720p or 480p). Video re-encoding is off by default and is labelled as slow. Any non-image, non-video attachments stay unchanged. The note lists what was resized and the size before and after.
3. Insert the copy into Gmail so that it keeps:
   - the original date (internal date taken from the `Date` header), so date-range searches still find it
   - the original thread
   - all labels, including Inbox, Sent, Starred, Important, categories, read/unread, and user labels
4. Check that the copy exists with the same date, thread and labels, then move the original to Trash.

Before running, show a confirmation with the number of messages, the space freed, and a plain-words summary of what will happen. During the run, show progress. Stop finishes the message in progress and leaves the rest queued, so running the queue again carries on. Failed messages are listed with the reason and can be queued again.

Removing attachments never downloads them, so it is quick and light on Google's limits.

### 10. Safety and history
- **See result:** each message in the Queue can show its text as it will be, with the note, without changing anything.
- Originals go to Trash, never straight to permanent deletion. A separate **Permanently delete processed originals** action requires its own confirmation and explains that storage is freed only after this step (or after Gmail empties Trash at 30 days).
- **Undo:** for one message or a whole run, while the original is still in Trash: restore it, with any label changes made since, and move the cleaned copy to Trash.
- A persistent local log of every processed message: original ID, new ID, action, files affected, space freed, and where the attachments were saved, if they were.
- Handles Gmail API rate limits with automatic retry and backoff.

### 11. Keyboard controls
| Key | Action |
|---|---|
| ↑ / ↓ | Move between rows |
| Shift + ↑ / ↓ | Extend the selection |
| ← / → | Move between attachments in the current row (the strip scrolls to follow) |
| Space | Select or deselect the current row |
| Enter | Preview the current attachment |
| Esc | Close the preview or clear the selection |
| K | Mark Keep |
| R | Mark Remove attachments |
| D | Mark Downsize |
| U | Mark Unreviewed |
| G | Open in Gmail |
| / | Focus search |
| ? | Show shortcut help |

- Marking a row automatically moves focus to the next one.
- Keyboard shortcuts work on the current row, or on all selected rows when there is a selection.
- Every action is also available by mouse; the keyboard is never required.

### 12. Accounts and history
- **Multiple accounts, one at a time.** Each Google account the user signs in with has its own separate local data:
  - index and thumbnails
  - review statuses
  - saved views
  - processing log and history
  - saved attachments, when saving is on (each account in its own `<account email>` folder)
- **Account switcher** in the header: shows the current account and can switch to another account or add one. Adding an account includes the steps for creating that account's own OAuth client. Data for one account is never shown while another is selected.
- **History page** for the current account:
  - **Saved so far:** total space freed, counting only originals that have been permanently deleted.
  - **Waiting in Trash:** space that will be freed when Trash is emptied.
  - **Messages cleaned:** total count, and the number of runs.
  - **A table of runs:** date, number of messages, what was done (removed / downsized), space, status (In Trash / Freed), and where the attachments were saved, if they were.
  - **Permanently delete originals now:** requires its own confirmation, saying that this can't be undone.
- When Gmail empties Trash on its own after 30 days, the app detects this on the next scan and marks those runs as Freed.
- Totals are calculated from the per-message log, so they stay correct across sessions and app updates.

## Acceptance criteria
- A processed message appears in Gmail searches for its original date range.
- It stays in its original thread with the same labels and read state.
- Its headers (From, To, Cc, Subject, Date, Message-ID) match the original's.
- Its body text is intact, and the note lists the changes.
- Review statuses, filters and scroll position survive an app restart.
- Space-saved totals and history are kept separately for each account and are correct after switching accounts.
- A non-technical user can complete setup by following `README.md` with an AI assistant.

## Out of scope
- Sending or composing email.
- Showing several accounts at once (switching between them is supported).
- Hosting the app anywhere other than the user's own machine.
