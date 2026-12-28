# Google's limits

Google limits how much an app can download from a Gmail account and upload to it. This page lists Google's limits, how much of them the app uses, and why. It is for developers who want to change one of these numbers. [Architecture](architecture.md) explains what the app does when it reaches a limit.

## What Google allows

We last checked these numbers on December 28, 2026.

| Limit | Google's number | Source |
|---|---|---|
| Downloads over IMAP | 2,500 MB a day | [Gmail bandwidth limits](https://knowledge.workspace.google.com/admin/gmail/gmail-bandwidth-limits) |
| Uploads over IMAP | 500 MB a day | [Gmail bandwidth limits](https://knowledge.workspace.google.com/admin/gmail/gmail-bandwidth-limits) |
| Downloads through the Gmail API | Equal to the limit for downloads over IMAP, which makes it 2,500 MB a day. Google counts the two separately. | [Gmail API errors](https://developers.google.com/workspace/gmail/api/guides/handle-errors) |
| Uploads through the Gmail API | Equal to the limit for uploads over IMAP, which makes it 500 MB a day. Google counts the two separately. | [Gmail API errors](https://developers.google.com/workspace/gmail/api/guides/handle-errors) |
| Requests to the Gmail API | 6,000 quota units a minute for each user. Each kind of request costs a set number of units. | [Gmail API quotas](https://developers.google.com/workspace/gmail/api/guides/quotas) |

- **Google publishes the daily limits for Workspace accounts, which businesses use.** We found no published limits for personal accounts, so the app assumes that personal accounts have the same limits.
- **For IMAP, Google counts a day as any 24 hours in a row,** not as a calendar day ([Gmail IMAP documentation](https://developers.google.com/workspace/gmail/imap/imap-smtp)). The app assumes the same for the Gmail API.
- **If an account goes over a daily limit, Google can suspend it,** usually for 1 hour, and for up to 24 hours ([Gmail bandwidth limits](https://knowledge.workspace.google.com/admin/gmail/gmail-bandwidth-limits)).

## What the app uses of the Gmail API

Cleaning an email means adding a copy of it to Gmail whose files are removed or made smaller, and moving the original to Trash. The app uploads each copy through the Gmail API, and downloads it again to check it. If the app makes files smaller, or saves them to the computer first, it also downloads the whole original through the Gmail API. If it only removes files, it reads the text of the original over IMAP instead.

The user chooses how much of Google's daily limits for the Gmail API the app may use. The app calls this the **daily transfer limit**. It is one percentage, which applies to downloads and to uploads.

| Limit in the app | Value | Reason |
|---|---|---|
| Default daily transfer limit | 60% of Google's daily limits: 1,500 MB of downloads and 300 MB of uploads | To stay well within Google's limits |
| Daily transfer limits that the user can choose | 10% to 100% | Google's limits are the most that the app may use. |
| Daily transfer limit above which the app warns the user | 80% | Little is left for other apps that use the Gmail API. |
| Percentage of Google's daily limits at which cleaning stops if the user chose 100% | 99% | The last 1% is for small requests that the app still sends, such as moving an email to Trash. |
| Shortest time between reaching the daily transfer limit and cleaning again | 15 minutes | The app estimates when there will be room for the remaining emails. If the estimate is too early, cleaning soon reaches the limit again, and without a pause, the app could start one short cleaning after another. |
| Quota units in a minute | 5,000 | To stay below Google's 6,000 |

## What the app uses of IMAP

The app uses IMAP to scan the mailbox, show the list of emails, open files, and read the text of emails to clean. The user's mail apps count toward the same limit.

| Limit in the app | Value | Reason |
|---|---|---|
| Downloads in 24 hours for the list of emails: the thumbnails, and the first words of each email. When they reach this limit, the app stops loading thumbnails. | 1,500 MB | To leave 1,000 MB of Google's limit for the app's other downloads over IMAP, and for the user's mail apps |
| Connections to an account | 1 | So that the app can stop everything at once if Gmail slows the account down |
| Emails in one request when the app scans the mailbox | 2,000 | So that a scan needs few requests |

## How long the app waits when Google refuses a request

If Google still refuses after the last wait in a row, the app repeats that wait.

| What Google says | How long the app waits | Reason |
|---|---|---|
| The account is over one of its limits. | 1 hour, then 2, 4, 8, and 12 hours. If the Gmail API asks for a longer wait, the app follows it. | A suspension usually lasts 1 hour, but can last up to 24. |
| The app's IMAP sign-in is refused during cleaning. | 1 minute, then 5, 15, and 60 minutes | Many sign-ins in a short time could look like an attack. |
