# Gmail Attachment Cleaner — Feature list

This is the spec that the app was built from. It is updated when the app's features change.

## Purpose
A local web app for freeing Google storage. It lets the user page through Gmail messages that have attachments, preview the attachments visually, decide what to do with each message over one or more sessions, and then remove or shrink the attachments while keeping each message's text and metadata.

## Audience and distribution
- Published as a public GitHub repo for anyone to use, including non-technical people. Their path is to tell their Claude to "set this up and run it for me" from the repo.
- Runs on macOS and Windows (Linux is a nice-to-have).
- **Repo contents for setup:**
  - `README.md`: a regular GitHub README, written for a developer: what the app does, with screenshots, requirements, install commands, and creating the Personal mode Google OAuth client. It links to other projects' own install instructions, and gives the commands that install the required tools on Windows. It also has a message that people can give to an AI assistant to have the app installed for them, and notes for the assistant.
  - `docs/user-guide.md`: for people who aren't developers. It explains what the app does to their email and how to use it, and links to the README for installing it.
  - Single-command install and start.
- **In-app setup page:** on first run, the app shows the steps for creating the Google key and signing in, and explains in plain words what to do if one of them fails.
- When the Google sign-in expires, the app shows a clear "Sign in again" prompt.

## Constraints
- Runs on localhost only. Apart from calls to Google's APIs, no data leaves the machine.
- Each user signs in with their own Google OAuth client, created in Google's Personal mode. A Personal mode client works only for the Google account that created it, so each connected account needs its own client. Clients and tokens are stored locally.
- The app never permanently deletes an email. Gmail does, 30 days after cleaning or when the person empties Trash there.
- **Plain-language UI:** large readable text, no jargon, and safe defaults throughout (originals go to Trash).
- **Precise, neutral wording:** standard web app text, never conversational. It says exactly what happens to what, and uses one term for each thing: a **cleaned copy** replaces the **original**, space is **freed**, a paused clean **resumes**, and an undo **restores** emails.

## Features

### 1. Sign-in
- Sign in with Google. Show the connected account and allow sign-out. More than one account can be added (section 12).

### 2. Indexing
- Scan messages matching the Gmail query `has:attachment`.
- **Meeting invitations aren't treated as attachments.** The app doesn't list, count, or remove them, and the cleaned copy keeps them. An email whose only file is an invitation isn't in the list.
- Keep a local index of message metadata (date, sender, subject, size, labels, thread) and attachment metadata (filename, type, size). Review statuses are stored separately, so a new scan never loses them.
- Fetch picture thumbnails and the start of each message's text for what is on screen and just ahead, and keep them locally within set limits. Videos show a tile with a play symbol.
- Scans show progress, can be resumed after interruption, and re-scan incrementally (only new or changed messages).

### 3. Layout
- **Three steps across the top** are the only navigation in the app:
  1. **Choose emails:** the message list (section 4), with the filters beside it (section 5).
  2. **Ready to clean:** the emails whose files will be removed, how much space that frees, and the **Clean** button. The step shows how many there are. It is the only place cleaning starts.
  3. **Cleaned:** what has been cleaned and the space it frees (section 12).
- **Header:** the steps, Help (how it works, the keyboard shortcuts, and saving a problem report) and the account switcher (section 12).
- **Above the list on Choose emails:** how many emails match and their size, when Gmail was last checked, the search box, and the active filters as removable chips with **Show all emails**.
- **Ready to clean is never filtered:** it always shows exactly the work that Clean will do. During a clean it shows the progress, and under it only what has been marked for next time. Going back to Choose emails restores its filters, sort order, and scroll position.
- **Messages never move the page:** a clean's progress and result are a card in the bottom right corner, a choice just made is confirmed at the bottom left with **Undo**, and only a limit or something that needs the person takes a banner under the header.

### 4. Message list
- A Gmail-style list with one row per message. Each row shows:
  - a checkbox, and buttons to keep or remove its files
  - sender, subject, and the start of the message text. For an email the person sent, the recipients ("To: Pat Doe and 2 others") and a **Sent** badge instead of the sender. Sent emails are often the best to clean, because the person already has the originals.
  - date and total size
  - its files: picture thumbnails and video tiles, plus tiles with the name and size for PDF, Office, and other files. They sit beside the text where there's room, and under it otherwise. When there are more than fit, the last tile says how many more, and the preview shows them all. An attachment that also appears in an earlier message of the same conversation is marked as a repeat.
- **Picture size** setting: small (the default) or large.
- Pressing the row's text shows the whole message, with an **Open in Gmail** link to its thread in the Gmail website.
- Sorted biggest first by default. The list can also be sorted by date or sender.
- A bar that stays above the list as it scrolls: select all, sort, and picture size. With emails selected, it shows their number and size, and what to do with them.
- Scrolling is smooth at any speed: rows never jump, every attachment shows its name and size at once, and thumbnails are fetched ahead of the scroll, filled in while the app is idle, and kept on the computer. The list handles thousands of messages without paging.

- **Large pictures without a built-in preview** are downloaded for their thumbnails only when they are on screen and scrolling has stopped, with a spinner on the tile meanwhile. Clicking a picture whose thumbnail hasn't loaded loads it in its place, and clicking a loaded one opens it. When the day's allowance for thumbnails is used up, they load only by clicking.

### 5. Filter panels (sidebar)
Each panel lists its values together with a message count and total size. The counts reflect the other active filters, so the panels always describe what the list could show. Each value has a checkbox, so several can be chosen in one panel. The last four are under **More filters**.

- **Couldn't be cleaned** and **Skipped:** at the top, each only when there are any.
- **Repeated files:** only when there are any. Emails whose every file is also in an earlier email of the same conversation, by name and size. The earlier email must be keeping its files: one in Ready to clean, or a draft, doesn't count. If the user removes files from an email in this list, the app checks just before cleaning that an earlier email is still in Gmail and has the same files. If it can't confirm that, it leaves the email alone and says why. The user can still remove the files by choosing the email again without this filter. The app doesn't warn the user if they later delete the earlier email, or remove its files.
- **Sender:** sorted by total size, with a toggle to group by company (domain) and a type-to-find box. With only Sent by you chosen below, it lists the people the emails were sent to.
- **Type of file:** pictures, videos, documents, other files.
- **Year:** a small bar chart of storage by year. Clicking a year narrows the list to that year and breaks the chart down by month. A range can be chosen by dragging across bars, or from two menus. The year or month under the mouse, and its size, are shown beside the title.
- **Size of email:** over 25 MB, 10 to 25 MB, 5 to 10 MB, 1 to 5 MB, under 1 MB.
- **Sent or received.**
- **Your decision:** undecided (the default), keeping, or all.
- **Gmail labels.**
- **Saved views:** named filter combinations, such as "Videos over 20 MB before 2020". The current filters can be saved as a new view.

### 6. Previewing
- Clicking a thumbnail opens a lightbox:
  - images at full size
  - video in a player (the full file is downloaded only when it plays)
  - next/previous navigation through the message's attachments
- The email can be marked from the lightbox, by button or with the same keys as in the list. The button says how many files it covers ("Remove all 5 files"), because a choice always applies to the whole email.
- Clicking a PDF, Office, or other file tile opens the file in the system's default app.

### 7. Decisions and Ready to clean
- Each message has a status:
  - **Undecided**
  - **Keep files:** leave as is and hide from the default view
  - **Remove files**
  - **Downsize**
  - **Skipped:** the app left the email as it was on purpose, because cleaning it might have lost something, or because it changed in Gmail. This is not an error, so it is never shown as a warning. The row says why. Try again is offered only if the reason may have passed, for example after the email was unsnoozed. If the reason never changes, for example because the message itself may be in an attached file, Remove files is turned off and says why.
  - **Couldn't be cleaned:** something went wrong. Gmail didn't return the whole email or didn't accept the change, the cleaned copy didn't match, or there was an unexpected error. The row says why, and it can be tried again.
- Marking a message only records a decision. Nothing changes in Gmail until the person presses Clean.
- Statuses persist across sessions. The app also remembers the last filters, sort order, and scroll position, so returning later picks up where the user left off.
- **Ready to clean:** the message list showing only messages marked Remove files or Downsize. Above it are how many there are, the space they will free, about how long cleaning takes, whether to save the files to the computer first, and the **Clean** button. The **X** button removes a message from the list, so it isn't cleaned. A message marked Downsize shows its settings, which can be changed there.
- **Downsize asks for its settings,** offering those used last, and says about how much space it frees. Each message keeps its own.
- After each mark, a brief message says what happened and offers **Undo**. For Remove or Downsize it gives the new total in Ready to clean.
- In Choose emails, a marked message folds to one line in its place, with its own Undo, until the filters or view change.
- **When a whole list is marked at once,** it is replaced by what was done and what to do next: go to Ready to clean, or show all emails. Coming back to a person with nothing left to decide says what became of their emails.
- A mark that can't apply, such as Downsize on a message with no large photos, or Remove files on a draft or a signed or encrypted message, leaves the message's status as it was, and the app says so.
- Any status can be changed back to Undecided at any time before cleaning.

### 8. Selection and marking
- A checkbox on each row, shift-click to select a range, select all in the current filter, and clear selection.
- Changing the filters clears the selection, as in Gmail. Changing the sort order keeps it.
- **Nothing acts on messages that aren't in the current list.** Select all takes every message that matches the filters, including rows scrolled off screen. It doesn't take the other messages of an opened conversation. Those are selected with their own checkboxes or with shift-click.
- **Selecting never changes an earlier decision by surprise.** A message that has already been decided on can't be selected, unless **Your decision** is set to show it, and a message leaves the selection when it is marked.
- Rows can be marked one at a time or in bulk. For example, choose a sender in the sidebar, select all, then remove the files from them all.
- **Whole conversations:** a button on a row brings the rest of its conversation into the list, under that row, so those messages can be selected and marked too. Replies often carry the same attachments as earlier messages.

### 9. Cleaning
For each message in Ready to clean:
1. Optionally, save the original attachments to the computer, in a folder for each sender inside `Gmail Attachments` in the home folder, which can be changed. This is off by default. One file can also be saved from its preview.
2. Build a copy of the message with all original headers unchanged:
   - **Remove files:** drop every attachment, including inline images, and add a short note to the body listing each removed file's name and size.
   - **Downsize:** replace each JPEG and HEIC photo with a smaller JPEG, and each MP4, MOV, M4V, and 3GP video with a smaller one of the same kind, keeping their information (date, place, camera). Settings, chosen for the emails being marked: for photos, megapixels and quality; for videos, the size (same, 1080p, or 720p) and one of three qualities. Everything else stays unchanged. The note lists what was made smaller and the size before and after.
3. Insert the copy into Gmail so that it keeps:
   - the original date (internal date taken from the `Date` header), so date-range searches still find it
   - the original thread
   - all labels, including Inbox, Sent, Starred, Important, categories, read/unread, and user labels
4. Check that the copy exists with the same date, thread, and labels, then move the original to Trash.

Before running, show a confirmation with the number of messages, the space freed, and a plain-words summary of what will happen. If any emails will be downsized, it also says about how much more storage is used until Trash is emptied, because Gmail has both the original and the copy until then. During the run, show progress. Stop finishes the message in progress and leaves the rest in Ready to clean, so they can be cleaned later. Messages that were skipped, and those that couldn't be cleaned, are counted and listed separately, each with the reason.

**If the app is closed during a clean,** it finishes only the message that was in progress when it next opens. It then asks whether to resume, on every page, and says how many messages were cleaned, skipped, and are left. It never resumes by itself after being closed, because opening the app should not change anything in Gmail. The question stays until the user answers it, even if the app is closed again. If the user chooses not to resume, the messages stay in Ready to clean.

**Anything expected to take more than an hour gets a warning** with the estimate, before it starts: in the Downsize dialog, on Ready to clean, and when confirming a clean or an undo.

Removing attachments without saving them never downloads them, so it is quick and light on Google's limits. Downsizing and saving do download them, up to a daily limit. A larger clean resumes automatically the next day while the app is open.

**Daily transfer limit:** a slider and a number on Ready to clean, for how much of Google's published daily limits cleaning may use, from 10% to 100% (60% by default). It is remembered for each account, and warns above 80%.

### 10. Safety and history
- **Damaged emails and files:** if the app can't be sure to read an email or a file correctly, it leaves the original as it was and says why. A photo or video like this stays unchanged when the others in its email are downsized. A file like this can't be opened or saved from its preview, and the app suggests opening it in Gmail.
- **Emails whose message may be in a file:** the app doesn't remove files from an email if one of them may be part of the message itself. There are four cases:
  - The email's only text is in an attached text file or web page. Some old mail programs gave the message itself a file name, such as `msg.txt`, so the app can't tell it from an attached file.
  - A text file or web page has a name such as `ATT00001.htm`. Microsoft Exchange makes such a file of anything typed after a photo.
  - The email has a file named `winmail.dat`, in which Outlook may put the message and its attachments, or it is one piece of a long email that was sent in several.
  - The email contains the same message in several versions, and one of them is a file, such as a web page or an RTF document.
- **See the result first:** pressing the text of a message in Ready to clean shows it as it will be, with the note, without changing anything.
- Originals go to Trash, and the app never permanently deletes them. If it ever makes a mistake, the original is still there. Storage is freed when Gmail deletes them after 30 days, or sooner if the person empties Trash in Gmail. The Cleaned page links to it and warns that this deletes everything in Trash and ends undo.
- **Undo:** for one message or a whole run, while the original is still in Trash: restore it, with any label changes made since, and move the cleaned copy to Trash. If the person already took the original out of Trash, it stays as they left it, and only the cleaned copy moves to Trash. Once the app has checked Gmail and found such an original, it lists the email as restored, and both versions stay. An original in Spam has to be taken out of Spam first.
- A persistent local log of every processed message: original ID, new ID, action, files affected, space freed, and where the attachments were saved, if they were.
- Stays under Google's published limits. If Gmail asks the app to slow down, the app pauses and says until when.
- **Problem report:** a button in Help, and on the pages for an unexpected error, saves a text file to attach to a GitHub issue: version, system, the latest log, and counts and sizes. Email addresses, file names, and quoted text are removed from the log. The app sends it nowhere.

### 11. Keyboard controls
| Key | Action |
|---|---|
| ↑ / ↓ | Move between rows |
| Shift + ↑ / ↓ | Extend the selection |
| ← / → | Move between attachments in the current row |
| Space | Select or deselect the current row |
| Enter | Preview the current attachment |
| Esc | Close the preview or clear the selection |
| K | Keep files |
| R | Remove files |
| D | Downsize |
| U | Mark as undecided |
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
  - saved attachments, when saving is on (each account in its own `<account email>` folder, unless the user chose another folder)
- **Account switcher** in the header: shows the current account and can switch to another account or add one, except while emails are being cleaned or restored. Adding an account includes the steps for creating that account's own OAuth client. Data for one account is never shown while another is selected.
- **Cleaned page** for the current account:
  - **Where the storage is:** freed (counting only originals that have been permanently deleted), waiting in Trash, and still in the email. It leads with how much will be freed, and when.
  - **Each time emails were cleaned:** date, number of messages, how long it took, space, and until when it can be undone (a day before Gmail deletes the first of its originals), or that it is freed or restored. Each opens to its emails, with what was removed, or why it was skipped or couldn't be cleaned, and where the attachments were saved, if they were.
  - **Check Gmail:** the same button as on Choose emails. It finds new emails, and which originals have left Trash.
- When originals have been deleted from Trash, by Gmail or by the person, the app finds this at its next check and marks them as Freed.
- Totals are calculated from the per-message log, so they stay correct across sessions and app updates.

## Acceptance criteria
- A processed message appears in Gmail searches for its original date range.
- It stays in its original thread with the same labels and read state.
- Its headers (From, To, Cc, Subject, Date, Message-ID) match the original's.
- Its body text is intact, and the note lists the changes.
- Review statuses, filters, and scroll position survive an app restart.
- Space-saved totals and history are kept separately for each account and are correct after switching accounts.
- A non-technical user can complete setup by following `README.md` with an AI assistant.

## Out of scope
- Sending or composing email.
- Showing several accounts at once (switching between them is supported).
- Hosting the app anywhere other than the user's own machine.
