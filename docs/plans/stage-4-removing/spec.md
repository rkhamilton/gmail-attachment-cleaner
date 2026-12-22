# Stage 4: Removing attachments

## Status

Built, and its checks with the test account passed on 2026-12-21 (see "With the test account").

Building stage 4 of the [roadmap](../../roadmap.md). Features are in the [feature list](../../feature-list.md) (sections 9, 10 and 12), what we learned about Gmail is in the [API test results](../google-api-test/results.md), and the technical choices are in the [architecture](../../architecture.md). Where the mockup or the feature list and this spec differ, this spec wins.

This is the first stage that changes anything in Gmail.

## Done when

A person with emails in their Queue can:

1. See what an email will look like once cleaned, before anything changes.
2. Run the queue, watch its progress, keep using the app meanwhile, and stop it at any time.
3. Find each cleaned email in Gmail with its text, date, conversation, labels and read state as they were, and a note listing what was removed.
4. See which emails couldn't be cleaned and why, and try them again.
5. See every past run, how much space it freed, and how much is waiting in Trash.
6. Undo one email or a whole run, while the originals are still in Trash.
7. Lose power, network or sign-in at any point and never end up with a lost email or two copies of one.

## Not in this stage

| What | When | Why |
|---|---|---|
| Saving attachments to the computer | Stage 5 (moved) | It is the only part of removing that has to download attachments. Downsizing needs the same bulk downloading within a daily limit, so both are built once, together. |
| Downsizing | Stage 5 | |
| Permanently deleting originals from the app | Stage 6 | Until then the person can empty Trash in Gmail, or wait 30 days. |

**Downsize is hidden until stage 5:** its buttons, its key and its mention in the help. So the Queue stays exactly the work Run queue does. The code behind it stays, and stage 5 turns it back on.

## Rules

1. **The original goes to Trash only after its copy has been read back from Gmail and matches.** If anything is off, the original isn't touched.
   Before either version goes to Trash, the app makes sure the other is outside it. After a pause or a restart it asks Gmail again, because the person may have deleted one of the two.
2. **The app never permanently deletes anything in this stage.** Its own copies go to Trash too when they are undone or fail the check.
3. **What the person saw is what is removed.** The attachments removed are the ones listed on the email's row. If Gmail describes the email differently from the index, the email fails and nothing changes.
4. **One email at a time, one request at a time,** at no faster than 5,000 of the 6,000 units a minute Google allows.
5. **The first sign that Google is slowing the account down stops the run** and the person is told.

## Attachments are never downloaded to remove them

The API test downloaded each whole email, rebuilt it and uploaded the copy. For a person clearing 10 GB, that is 10 GB of downloads, against allowances that are small or unpublished.

Instead, the app fetches only what it keeps: the email's header, its text, and the short header of each part, in the same small requests that already fetch text for the list. An email with 25 MB of attachments costs a few KB to read, and its copy a few KB to upload. The kept parts arrive exactly as Gmail stores them, so they go into the copy unchanged.

The rebuilding code from the API test is moved into the app. It is given the email with its attachments left empty, plus their names and sizes from the index.

## Google's limits

From Google's documentation, read on 2026-12-21 ([quotas](https://developers.google.com/workspace/gmail/api/guides/quotas), [errors](https://developers.google.com/workspace/gmail/api/guides/handle-errors), [bandwidth](https://knowledge.workspace.google.com/admin/gmail/gmail-bandwidth-limits)):

| Limit | Google's number | What the app does |
|---|---|---|
| Quota units, per person per minute | 6,000 | At most 5,000 |
| Uploading by API | "Equal to, but independent of, IMAP": 500 MB a day | At most 250 MB a day, counted across restarts |
| Requests at once | A limit exists, no number given | One |
| Price | Free on the standard tier | Nothing to do |

The bandwidth page is written for Workspace accounts. Google publishes nothing for personal ones, so the app treats these as the most it could hope for.

**Counting units.** Google publishes a fixed cost for each kind of request, and its replies don't say what a request cost, so the app keeps its own count:

- Every request is counted before it is sent, at its published cost, including retries and requests that fail.
- The limit covers any 60 seconds in a row, so it holds however Google measures its minute. A request that would go over waits just long enough.
- Every API request goes through the one counter, including undo and checking Trash.
- The costs are one table in the code, with a link to Google's page and the date it was read. A request with no known cost can't be sent.
- The log records what each run used, to compare with the usage Google shows for the project in its Cloud console.

Cleaning one email normally takes these, 125 units in all. That figure is used only to estimate how long a run will take:

| Request | Units |
|---|---|
| Read the original's labels, date, conversation and headers (`messages.get`, metadata) | 20 |
| Add the copy (`messages.insert`) | 25 |
| Read the copy back (`messages.get`, raw) | 60 |
| Move the original to Trash (`messages.trash`) | 20 |

So a run cleans at most 40 emails a minute, and 1,000 take at least 25 minutes. Sending one request at a time may make it slower. The confirmation and the progress show the time.

**When Google pushes back:**

- **429, or 403 with a rate or daily limit reason:** at this pace neither should happen, so the app treats it as a warning. The run pauses for the time Google gives or one hour, whichever is longer, growing to 12 hours if it happens again. As with IMAP, the pause is saved, and nothing in the app can cut it short. It is kept separately from the IMAP pause, because Google counts the two separately.
- **Throttled over IMAP:** the existing pause applies, and the run waits it out.
- **500 to 504, or no network:** wait 1 second, doubling to 32, then try once a minute. A write is never simply repeated (see "If something is interrupted").

## Cleaning one email

1. **Read the original's current state** from the API: labels, date, conversation, and headers. If it is gone or already in Trash, there is nothing to do: it leaves the Queue and is reported.
2. **Read what will be kept** over IMAP. Its Gmail ID must be the original's, and its attachments must match the index.
3. **Build the copy.** All original header lines stay byte for byte, except those describing the content. The app adds one header, `X-Gmail-Attachment-Cleaner`, holding a random ID for this attempt, so it can always recognise its own copy. The note goes at the end of the text, in every version of it:

   > [Attachments removed: beach.jpg (3.2 MB), clip.mov (18 MB)]

   If the text is stored in a way the app can't decode with certainty, it stays byte for byte and the note goes in a part of its own after it. If that part could hide the text, the email fails.

4. **Write down** that the copy is about to be added, then add it with the original's labels and conversation, dated by its Date header. An unread email's copy is added as read, so that phones don't show a notification, and marked unread just before step 6. If that date is more than an hour from Gmail's own date for the original, or missing, the email fails instead: a copy would move to another place in the mailbox.
5. **Read the copy back** and check that it is in the same conversation, with the same labels, read state and headers, within an hour of the same date, and that its content is exactly what was built.
6. **Move the original to Trash.**
7. **Record the result**, and take the email out of the Queue and the index, in one database transaction.

If the check in step 5 fails, the app moves its copy to Trash, leaves the original alone, and marks the email Failed. If only the conversation is wrong, it adds one more copy first.

## Emails that can't be cleaned

- **Known before marking:** Remove attachments is unavailable, with the reason, for
  - signed or encrypted emails, because a change would break the signature. The index already shows them by their signature attachment.
  - drafts. Stage 3 left this open; the answer is no. A draft is unfinished, and the person can remove its attachments in Gmail.
- **Found during a run:** the email becomes **Failed**, with a plain reason, and leaves the Queue. Failed is a new choice in the Status filter. Marking it Remove attachments again puts it back in the Queue, by itself or with Select all.
- **Snoozed or muted,** or in a conversation that is: Failed, because the copy would be neither. The app searches for them at the start of a run and once a minute during it, for 10 units each time. For the same reason, undo leaves a copy that has been snoozed or muted since.
- **Not a failure:** losing the network, a pause, or an expired sign-in. The run waits.
- **Three failures in a row stop the run.** Something is probably wrong with the app or Gmail, not with the emails.

## If something is interrupted

The app writes down each step before taking it, so it always knows what was in progress.

- **It isn't known whether the copy was added** (the app closed or the connection dropped during step 4): the app looks in the original's conversation, then by Message-ID, for a copy with this attempt's ID. If it finds one, it goes on from step 5. If not, it waits a minute from then and looks once more before adding it again.
- **Two copies turn up anyway:** it keeps one, moves the other to Trash and records it.
- **The copy was added, but the rest wasn't done:** it goes on from step 5. Moving an email to Trash twice does no harm.

- **Before the original goes to Trash,** the app waits until the last few requests fit in Google's limits, and only then looks at both versions. So nothing waits between that look and the original going.
- **The person deleted one of the two versions meanwhile:** the app keeps the other. If they deleted both, it leaves both alone.
- **Gmail refuses a step, or the app fails on it:** that email ends as Failed with its original in place, so it can never hold up the others.

**Only one copy of the app works on the mailbox.** One that was just stopped may still be finishing an email, so starting the app again waits for it.

**When the app opens again** after closing during a run, it finishes the one email that was in progress and nothing more. The rest are still in the Queue, and a message says "The last run stopped early. 212 emails are still queued."

## Running

### Preview the result

Each row in the Queue gets **See result**, which shows the email's text as it will be, with the note, made by the same code as the real run. It changes nothing in Gmail.

This replaces the dry run. The Queue already lists every email a run would change, the files it would remove and the space it would free, so a dry run would only repeat it.

### Confirmation

**Run queue** opens a dialog:

> **Remove the attachments from 212 emails?**
>
> - Each email is replaced by a copy without its attachments. The copy has the same text, date, sender, labels and conversation, and a note of what was removed.
> - The original goes to Gmail's Trash. So for 30 days Gmail has both: the copy where the email was, and the original in Trash in case you want to undo. Then Gmail deletes the original for good.
> - **Attachments aren't saved to this computer.** Open any you want to keep first.
> - This frees about 1.8 GB, once Gmail deletes the originals from Trash.
> - It takes about 6 minutes and runs in the background. You can keep using the app or close this tab, but keep the app itself running. If you stop, the emails not yet cleaned stay in the Queue.
>
> Cancel · Clean 212 emails

### While it runs

- The run covers the emails queued when it was started. Emails marked meanwhile wait for the next run, and those in the run can't be marked.
- The Queue banner shows progress: "Cleaned 38 of 212. About 5 minutes left.", with **Stop**. A thin progress line under the header shows on every page.
- Emails leave the Queue as they finish.
- **Stop** finishes the email in progress and leaves the rest queued. Running the Queue again carries on, so there is no separate pause and resume.
- Scans and runs take turns, so neither sees the other's half-finished work. A run also pauses filling in thumbnails ahead.
- Closing the browser doesn't stop a run. Closing the app does.
- Starting a run clears Undo for the latest mark.
- At the end: "Cleaned 209 emails. 3 couldn't be cleaned. 1.8 GB is waiting in Trash." with **View history** and **Show failed emails**.

## Undo

From History, for one email or a whole run, while the original is in Trash:

1. Read the copy's current labels, so changes made since cleaning, such as archiving, are kept. If the copy is gone, use the labels recorded in the run.
2. Take the original out of Trash and set those labels. Gmail doesn't put it back in the Inbox by itself.
3. Read the original back and check that it is out of Trash with those labels.
4. Move the copy to Trash.

If any step fails, the copy stays. Undoing uses the same worker, pace and records as a run, so an interruption is handled the same way. The email comes back as Unreviewed at the next scan, which starts when the undo finishes.

If the original is no longer in Trash, Undo is unavailable, and the app says why.

## History

A new page in the sidebar.

- **Saved so far:** space from originals that are gone from Trash.
- **Waiting in Trash:** space from originals still there. "Gmail deletes these after 30 days. To free the space now, empty Trash in Gmail." with a link, and a warning that emptying Trash deletes everything in it and ends Undo.
- **Emails cleaned**, and the number of runs.
- **The runs,** newest first: date, emails cleaned and failed, space, and In Trash, Freed or Undone. Each opens to its emails, with sender, subject, date, the files removed, **Open in Gmail** and **Undo**.

Space is the original's size minus the copy's, from Gmail's own figures.

**Finding out what has left Trash:** after a scan, if any originals are waiting, the app lists the emails in Trash (`messages.list`, 5 units for up to 500). An original that is no longer there was deleted, so its space is freed. If the scan shows it back in the mailbox, the person restored it themselves, so it is recorded as Restored and not counted.

### Header and progress

- **Saved so far** joins the header: "1.2 GB, and 600 MB in Trash".
- **Cleaned emails count as reviewed.** They have no attachments left, so they leave the list and the index. Without this, progress would go backwards after each run. "Reviewed" and the total both include them.
- **There is no Processed choice in the Status filter,** for the same reason. Cleaned emails are in History.

## How it works

### Records

Two new tables in the account's database, which a scan or a migration must never drop:

- **Runs:** when each started and finished, and how it ended.
- **Cleaned emails:** one row per email per run, holding the step reached, the attempt's ID, the original's and the copy's Gmail IDs, the conversation, labels, sizes, files removed, what happened to the original, and any failure reason. Sender, subject and date are kept too, because the index no longer has the email.

Decisions gain the status Failed and a reason.

### Code

- **A Gmail API client** behind a small interface, as IMAP is, with the pace, the daily upload count and the pause built in, so nothing can send a request around them. It gets a new access token when the hourly one expires.
- **The rebuilder** works on bytes only and knows nothing about Gmail.
- **The runner** owns the steps for one email, the loop, stopping, and recovery.
- The IMAP reader gains a place in its line for runs: after what the person is looking at, before scans.

## Tests

- **Rebuilding:** the API test's cases, plus: kept parts are unchanged byte for byte, nested and forwarded emails, an email that is only an attachment, missing or odd character sets, and the same result whether built from the whole email or only its kept parts.
- **Running,** on a fake Gmail that keeps emails, labels, conversations and Trash:
  - stop the app before and after every request, and drop the connection before and after every write: always exactly one good email outside Trash, and the original never in Trash without a checked copy
  - each check in step 5 failing on its own
  - the original changed, trashed or deleted between scan and run
  - 429, 403 and 5xx at every step, and that no request is sent during a pause
  - the pace and the daily upload limit, with a fake clock
  - Stop, three failures in a row, an expired sign-in during a run
- **Undo and History:** the same interruptions during undo, labels changed after cleaning, a deleted copy, Trash emptied, an original restored by hand, and the totals through all of it.
- **Whole app (Playwright):** run the queue, stop and run again, fix a failure, undo an email and a run, and close the app during a run.

### With the test account

Each tool first checks that it is signed in to the test account. About 30 emails, fewer than 5,000 units and a few MB in total.

1. Clean about 20 made-up emails covering the kinds above, and compare every one with its original.
2. Undo half of them, and compare again.
3. Look at the results in Gmail on the web and on a phone.
4. Things Google doesn't document:
   - whether adding a copy of an unread Inbox email causes a notification on a phone
   - what happens to snoozed and muted emails
   - whether a reply whose Subject was changed can be added to its conversation

If a kind of email in 4 comes out wrong, the app refuses to clean that kind.

**Done: 1 and 2** (2026-12-21, `uv run pytest -m live tests/live/test_live_run.py -s`). 17 emails were cleaned and matched their originals, and 9 of them were undone and matched again, with 4,045 units and no limiting. A signed email was refused.

**Gmail sometimes puts a copy in a new conversation,** although the app names the original's: 2 of about 28 copies. The kind of email doesn't matter: the first one went to the right conversation all three times it was added again, with or without `References`. Both times the copy's ID was the original's plus one millisecond, so the cause looks to be inside Gmail; it isn't documented. The app moves such a copy to Trash and adds another, once. If that goes wrong too, the email is Failed and can be queued again.

**Notifications:** cleaning an unread Inbox email made an iPhone show a notification for the copy, for a new email and for one years old. So the app adds the copy as read, and marks it unread once it has been checked. With that, the phone stayed quiet.

**Snoozed and muted emails (4):** the copy is neither, and undo doesn't bring it back. A snoozed email would never return to the Inbox. No app can snooze or mute through the API, so the app refuses these. They aren't labels either, but the searches `in:snoozed` and `is:muted` find them.

**A reply whose Subject was changed (4)** stays in its conversation, and so does the email it answers.

## Order of work

1. The rebuilder, from kept parts only.
2. The Gmail API client with its limits, and the fake Gmail.
3. The records and the runner, with every interruption tested.
4. Run queue in the interface: See result, confirmation, progress, Failed.
5. Undo and History.
6. The checks with the test account, then enable Run queue.
