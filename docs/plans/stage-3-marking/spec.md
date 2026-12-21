# Stage 3: Marking

## Status

Built and tested with fakes (backend tests, interface tests, and whole-app tests on a fake mailbox of 3,000 emails). Nothing here needs the real test account, because marking never talks to Gmail. Decisions made while building:

- **The interface holds the list, not the server** (see "The list is worked out once", below, which replaced a plan to keep it in the server's memory).
- **Marking works in the preview too**, by button and with K, R, D and U, as in the mockup.
- **The selection's marks take the place of the list's title and sort menu**, at the same height, so selecting an email never moves the list. To sort, clear the selection first.
- **Sizes of attachments in totals are what Gmail stores**, which is about 37% more than the files themselves. This applies to Attachment storage in the header and to the space to free. A tile still shows its file's own size.
- **Holding a mark key down marks one email**, not a run of them.

Building stage 3 of the [roadmap](../../roadmap.md). Features are in the [feature list](../../feature-list.md) (sections 3, 7, 8 and 11), the layout is in the [main screen mockup](https://claude.ai/artifact/VNR1ASzcCbvatUNVBgZnkY), and the technical choices are in the [architecture](../../architecture.md). Where the mockup and this spec differ, this spec wins.

## Done when

A person whose mailbox has been scanned can:

1. Mark an email Keep, Remove attachments or Downsize, and see it leave the emails still to review.
2. Select many emails, by hand, by range or everything in the current list, and mark them together.
3. Open the rest of an email's conversation in the list, and mark those emails too.
4. Undo a mark, however many emails it covered.
5. See what is queued and how much space it will free, and take emails out of the queue.
6. Do all of it with the keyboard, or all of it with the mouse.
7. Close the app, come back, and find every decision kept, including after a re-scan.

Marking only records a decision on the computer. It sends nothing to Gmail, and nothing in Gmail changes.

## Not in this stage

| What | When |
|---|---|
| Running the queue, dry run, the Processed and Failed statuses | Stage 4 |
| "Saved so far" in the header, and History in the sidebar | Stage 4 |
| Downsize settings, and estimates based on them | Stage 5 |

## Two rules

**Nothing acts on emails the person can't see.** "Can see" means in the current list, including rows scrolled off screen. An email the filters leave out is never marked. This rule decides most of the behaviour below.

**A mark that can't apply changes nothing.** The email keeps the status it had, and the app says so.

## Statuses

An email is Unreviewed until marked. In this stage a person can mark it **Keep**, **Remove attachments** or **Downsize**, change that to another, or put it back to **Unreviewed**.

Marks that can't apply:

| Mark | Skipped for |
|---|---|
| Remove attachments | Emails with no attachment the app can remove |
| Downsize | Emails with no pictures or videos |
| Remove attachments, Downsize | Drafts, until stage 4 settles whether they can be cleaned |

On a single email, a mark that can't apply is shown as unavailable, with the reason. When marking many, those emails are skipped and counted in the message.

For stage 4: an email that fails during a run becomes Failed, so it can be found and retried. An email the run skips keeps its status and is reported as skipped. Processed emails can't be marked; Failed ones can.

## Selecting

- A checkbox on each row. Shift-click selects the range from the last row clicked.
- **Select all** selects every email in the current list, including rows scrolled off screen and the emails of open conversations.
- The line above the list shows the selection's count and total size, the mark buttons and **Clear selection**.
- **Changing any filter, the search or the view (Review or Queue) clears the selection**, as in Gmail. Changing the sort order keeps it, because the emails are the same.
- Marking a selection clears it.
- An email that leaves the list for any other reason, such as being deleted in Gmail, leaves the selection too.

## Marking

- Every row has its own mark buttons, and a status badge once marked. With a selection, the buttons above the list mark all of it.
- **In Review, marked rows stay where they are**, faded and with their badge, until the filters, search or view change or the app is reopened. The list doesn't jump while the person works through it, and a mistake is still in front of them. Counts and totals update at once.
- After each mark, a short message says what happened and offers **Undo**:
  - "Marked 12 Keep."
  - "Added to queue. 42 emails, about 1.8 GB to free." with a **View queue** link
  - "Marked 38 Downsize. 4 have no pictures or videos and were left as they were."
- Undo gives every email in that mark the status it had before. It covers the latest mark that changed something, and stays available until the next one or until the message is dismissed. If another message takes its place, such as why a mark can't apply, that one offers "Undo the last mark". The message doesn't disappear on a timer.

## Conversations

Replies often carry the same attachments as earlier emails, so a person may want to deal with a conversation together.

- A row whose conversation has other emails with attachments shows a **3 more in this conversation** button.
- It opens the conversation in place: the other emails appear right under the row, slightly indented, oldest first. The filters and the selection stay as they are.
- The other emails are shown even if the filters leave them out. They can then be selected and marked like any row.
- Those already in the list move up under the opened row, so no email appears twice.
- **Hide conversation** closes it. Rows that leave the list are deselected; the others go back to their places.
- Changing the filters, search or view closes every open conversation. Changing the sort keeps them open under their rows.

## Screens

### Sidebar

Navigation goes at the top, above the filter panels:

- **Review**, with the number of unreviewed emails.
- **Queue**, a card with the number of queued emails and the space they will free, and "Review and run". It stands out when the queue has emails and is quiet when it is empty.

### Status filter

A panel in Review only: **Unreviewed** (the default), **Keep** and **All**, each with its count and size like every other filter. All includes queued emails, with their badges. **Clear all** goes back to Unreviewed. A chip appears for any choice other than Unreviewed. Views saved before this stage show Unreviewed.

### Queue

The queue is exactly the work that will be done when **Run queue** is pressed, no more and no less. So it is never filtered: the filter panels, the search box and the chips are hidden here, and the list always shows every queued email and nothing else.

It is the same message list, showing the emails marked Remove attachments or Downsize:

- A banner with the number of emails, how many are set to Remove and to Downsize, the total space they will free, and **Run queue**, which is unavailable until stage 4.
- Each row shows the space it will free.
- An email marked Keep or Unreviewed here leaves the list at once, with Undo in the message. Rows don't stay faded as they do in Review.
- Conversations can't be opened here, because that would show emails that aren't queued.
- Selecting, marking and sorting work as in Review.
- When empty: "Nothing is queued. Mark emails Remove attachments or Downsize in Review, and they will wait here."

Going back to Review restores its filters, sort order and place.

### Header

Review progress next to Attachment storage: "1,240 of 3,900 reviewed". Reviewed means any status other than Unreviewed. A button opens the keyboard shortcuts.

### Space to free

- **Remove attachments:** the attachments' size as stored in the email, which is what Gmail counts.
- **Downsize:** half the size of the email's pictures, until stage 5 has real settings. Videos count as nothing, because shrinking them will be off by default. An email with only videos says "Depends on video settings".
- Any total that includes a Downsize says "about".

## Keyboard

The keys are those in the feature list, section 11. How they behave:

- One row is the current row, with a visible outline. The arrow keys move it and keep it in view.
- K, R, D and U mark the selection if there is one, otherwise the current row. Marking the current row moves to the next.
- **If the current row has been scrolled out of view, a mark key brings it back into view and marks nothing.** The next press marks it. In view means its top line, which says what the email is, is on screen. Space and Enter on a button in such a row do the same.
- Space selects the current row instead of scrolling the page.
- Esc clears the selection when no preview is open.
- Keys do nothing while the person is typing in a box, while a dialog or menu is open, or together with Ctrl, Cmd or Alt. While a preview is open, only its own keys and the marks work.
- Screen readers are told the current row, its status and whether it is selected, and each message after a mark is announced.

## How it works

### Where statuses are kept

A new table in the account's database holds one row per marked email: Gmail's message ID, the status and when it was set. An email with no row is Unreviewed.

It isn't linked to the index's message rows. A re-scan deletes and re-adds those, and a mailbox renumbering empties them all, but Gmail's message ID stays the same, so the decisions still match. A decision whose email isn't in the index is kept and left out of every count. From this stage on, a migration must never drop what the person has decided.

### The list is worked out once

In stage 2 each page of the list was a fresh query, cut by position. That stops working once marking changes which emails match: rows would shift under the person, and pages would skip emails.

Instead, the server sends the whole list as message IDs and sizes, in order, when the filters, search, sort or view change. The interface keeps it and asks for rows by ID as they come into view. Working out 50,000 took about 60 ms. Everything else then follows from one list the interface already has: rows that stay put, Select all, Shift ranges, open conversations, and going back to an email rather than a position. The server keeps nothing about what is on screen.

Each set of filters gets its own list object, which also holds the selection, the current row and the open conversations. Changing the filters makes a new one, so nothing selected can carry over to a list that doesn't show it.

When a scan adds or removes emails, or a mark is undone, the interface asks for the list again, naming the emails marked in it so they stay, and keeps the same emails on screen.

The interface also tells the app which emails to fetch text and thumbnails for, by ID and most wanted first, with a fixed limit on how many, so no request can ask Gmail for a whole mailbox.

### Marking and undo

The interface sends the message IDs and the status. The server applies them in one transaction, skips those the mark can't apply to, remembers the previous statuses for Undo, and replies with the counts for the message. The interface then refreshes the rows, the filter counts and the queue's totals.

The selection isn't kept when the app closes.

## Tests

- **Server:**
  - statuses survive a re-scan, a renumbered mailbox and a migration
  - each kind of skipped email keeps the status it had
  - undo restores mixed statuses
  - the list keeps its order and, in Review, its marked rows through marks and scans
  - the Queue's list is always exactly the queued emails
  - open conversations never repeat an email
  - the space estimates, the Status filter's counts and the queue's totals
- **Interface (Vitest):** selection and when it clears, Shift ranges, marking one and many, the messages and Undo, opening and hiding a conversation, and each key, including while typing and with the current row out of view.
- **Whole app (Playwright), on the fake mailbox of 3,000 emails:**
  - review with the keyboard only, then with the mouse only
  - select all for one sender, mark, undo
  - fast scrolling after marking keeps every row's height and shows no empty row
  - restart and find the decisions kept
- **Against the test account:** nothing new. Marking never talks to Gmail.

## Order of work

1. The statuses table and its migration, marking and undo.
2. The list worked out once, with stage 2's behaviour unchanged.
3. The Status filter, sidebar navigation, Queue and header progress.
4. Selecting and marking in the interface.
5. Conversations.
6. Keyboard controls and the shortcuts help.
