# Stage 5: Downsizing, and saving attachments

## Status

Proposed on 2026-12-22. Not agreed yet, and nothing is built.

Building stage 5 of the [roadmap](../../roadmap.md). Features are in the [feature list](../../feature-list.md) (section 9), what we learned about picture formats is in the [API test results](../google-api-test/results.md), and the steps for cleaning one email are in the [stage 4 spec](../stage-4-removing/spec.md). Where the feature list and this spec differ, this spec wins.

## Done when

A person can:

1. Mark emails **Downsize**, and compare a picture with its smaller version before anything changes.
2. Clean them, and find each email in Gmail with its pictures in the same places, smaller, and every other file as it was.
3. Tick **Save the files to this computer first** on Ready to clean, and find every file in a folder they can open.
4. See beforehand how long the downloading will take, in days if it is days.
5. Lose power, network or sign-in at any point and never lose an email, or a file they asked to save.

## Changes to the feature list

| Feature list | This spec | Why |
|---|---|---|
| Three folders by type, in Pictures, Movies and Documents | One folder, `Gmail Attachments` in the home folder, which can be changed | Everything from one email stays together, and there is one place to look or to move to another drive. macOS also asks for permission before a program may write to Documents. |
| Settings for megapixels, format and quality | One choice of two sizes, always JPEG | Few people can judge those settings. WebP came out 40% smaller in our test, but on a photo already cut from 3 MB to a few hundred KB that gains little, and a picture saved out of an email should open anywhere. |
| Videos can be made smaller | After pictures work on the test account, with a short spec of its own | It needs ffmpeg on every computer, takes minutes a video, and shares nothing with pictures except the downloading. |
| The note says where files were saved | The note says that they were saved, with the folder inside `Gmail Attachments` | A full path holds the person's user name, and would be quoted in replies. |

## Google's limits

Read on 2026-12-22 ([quotas](https://developers.google.com/workspace/gmail/api/guides/quotas), [errors](https://developers.google.com/workspace/gmail/api/guides/handle-errors), [bandwidth](https://knowledge.workspace.google.com/admin/gmail/gmail-bandwidth-limits)). The bandwidth page is written for Workspace accounts; Google publishes nothing for personal ones.

- Downloading over IMAP: 2,500 MB a day. Going over suspends the account, usually for an hour and for up to 24.
- The API's bandwidth limits are "equal to, but independent of, IMAP", and are shared by every API app the person uses. Going over returns 429 with a time to try again.
- Google publishes no hourly limit for IMAP or the API. For Gmail on the web it is 750 MB an hour.

**These downloads use the API, not IMAP.** The person's mail apps use the IMAP allowance, and so do the app's thumbnails. The API has its own, and says when to come back instead of slowing the account.

| Limit | Google's number | What the app does |
|---|---|---|
| Downloading by API, a day | 2,500 MB | At most 1,500 MB in any 24 hours |
| Downloading by API, an hour | Not published | At most 500 MB in any hour |
| Uploading by API, a day | 500 MB | At most 250 MB, as now |
| Quota units a minute | 6,000 | At most 5,000, as now |

- **Everything the API sends back in bulk is counted,** as it travels: base64 makes an email a third larger. That includes reading each copy back to check it.
- The expected size is counted before the request, and the real one after it. A download that fails counts in full.
- The counts are saved, so a restart doesn't reset them.
- **One request gets the whole email** (`messages.get`, raw, 60 units). Downsizing needs every part, because what isn't shrunk goes into the copy, and saving needs every file. So nothing is gained by fetching files one by one.
- 429 and 403 are handled as in stage 4: the run pauses, the pause is saved, and nothing can cut it short.

**Removing without saving still downloads no attachments.** Those emails are cleaned first in every run, so they never wait for a daily limit.

## Downsizing

### Which pictures

| Picture | What happens |
|---|---|
| JPEG, HEIC, TIFF, BMP, still WebP, PNG without transparency | Made smaller and saved as JPEG |
| Animated pictures, and pictures with transparency | Left as they are |
| Pictures the app can't read | Left as they are |
| Pictures that wouldn't come out at least 20% smaller | Left as they are |

- Downsize is offered only for emails with a picture over 300 KB. Below that there is little to gain, and it keeps out emails whose only picture is a signature logo.
- If nothing in an email turns out worth shrinking, nothing is changed in Gmail and the email is reported as "Its pictures are already small".

### How small

One choice, on Ready to clean when something there is marked Downsize:

- **Sharp on a big screen** (the default): up to 4 megapixels
- **Smallest:** up to 2 megapixels

The default is the larger one because this copy is the only one left after 30 days. In the API test, 2 megapixels at quality 80 took 1.6 to 4 MB photos to about 220 KB. Four should be about 450 KB, which still saves most of the space. We measure this on real photos before settling the estimate.

Kept: the date taken, camera, place, and color profile. The rotation is applied to the picture itself. Dropped: the preview and any second image hidden inside the file, such as an iPhone's HDR layer.

### In the email

- Each picture stays in its part, inline or attached as before, with the same content ID, so pictures shown in the text still show there. Its name changes only if its type does: `beach.heic` becomes `beach.jpg`.
- All other parts go into the copy byte for byte.
- The note: "[Pictures made smaller: beach.jpg (3.2 MB to 450 KB)]".

### Before and after

In the preview, an email's picture gets **See it downsized**, which switches between the original and the smaller one, with both sizes. It uses the file the preview has already downloaded and the same code as the real run.

### Afterwards

- **The copy still has attachments, so the next scan finds it as a new email.** It is recorded as Keep files when it is made, or it would come back to be decided on again. The person can still choose to remove its files later. Undo takes that record away.
- A downsized email counts once in the emails decided on, not once as cleaned and again as kept.
- The estimates in the list and on Ready to clean use the chosen size instead of "half", and keep saying "about".

## Saving files

On Ready to clean, in place of the amber warning:

> ☐ **Save the files to this computer first**
> Without this, they're gone for good once Gmail empties the Trash.

Ticked, it shows the folder with **Change**, the size to download, the space free on that disk, and how long it takes:

> 4.3 GB to download, about 3 days. The app downloads up to 1.5 GB a day, so that Google doesn't limit your account.

- Off by default, and remembered. It applies to the whole run: to every file removed, and to the original of every picture made smaller.
- **Folders:** `Gmail Attachments/<account email>/2019/03/Coach Rivera/game.mp4`. Each file's date is the email's.
- **The same file twice** (same name and contents, in the same folder) is saved once. A different file with the same name becomes `game (2).mp4`.
- Names are made safe for macOS and Windows, and long paths are shortened. Files are marked as downloaded from the internet, as opened attachments already are.
- **Change** opens the computer's own folder window.
- The run doesn't start if the disk hasn't room for the files and 1 GB to spare. If the folder goes away or the disk fills during a run, the run stops and says so. No email is marked as failed for it.
- **Cleaned** says where each email's files were saved, with **Show in folder**.

**The rule: an original goes to Trash only after its files are on the disk.** Each file is written under a temporary name, flushed to the disk, read back and compared, then renamed. Just before the original goes to Trash, the app checks that they are all still there at the right size.

## Long runs

Three days of downloading is one run that waits, as runs already do at the upload limit: "Today's 1.5 GB is downloaded. Carries on tomorrow at 9:14 am."

- The app has to be running to carry on. If it was closed or the computer restarted, the rest are still in Ready to clean, as in stage 4, and Clean carries on. The confirmation says so when a run will take more than a day.
- **Stop** works while waiting.
- The time shown comes from the units, download and upload limits together, whichever is slowest.

## How it works

- **The rebuilder** is given the whole email's parts and a new picture for each one made smaller. It still works on bytes only and knows nothing about Gmail. The email's structure still comes from the same small IMAP request as now, and what the person saw is still compared with what Gmail describes.
- **Shrinking a picture** is one function in `content.py`, used by the run and the preview. Bytes in, JPEG bytes or nothing out.
- **The finished copy is kept in a private file until its email is done.** Stage 4 rebuilds the copy after an interruption, which costs nothing when it's a few KB. Here that would download the email again, and would compare the wrong thing if the size setting had changed meanwhile. Every email uses this, so there is one way through the steps.
- **Saving** is its own module: it is given files, a folder and a date, and returns where they went.
- **Usage** in `gmail.py` counts downloads beside units and uploads.
- **Records:** each cleaned email gains what was done to it (removed or downsized), each file's size before and after, and where it was saved. Each run gains its settings, so that changing them affects only the next one.
- `runner.py` is over 900 lines. Reading and building copies moves out of it into its own module first, as a separate commit that changes nothing.

## Tests

- **Pictures:** every row of the table above, rotation, color profile, date and place kept, a damaged file, an enormous one, and that the result is never larger.
- **Rebuilding:** parts not shrunk are the same byte for byte, inline pictures still show in the text, changed names and types, nested emails.
- **Limits,** with a fake clock: a day's and an hour's downloads, read-backs counted, failed downloads counted, a restart in the middle, and no request during a pause.
- **Saving:** names unsafe on Windows, the same name twice, the same file twice, a full disk, a folder that goes away, and stopping the app between every step. An original is never in Trash without its files on the disk.
- **Running:** stage 4's interruption tests, run again for downsizing and for removing with saving. Removals that download nothing go first.
- **Scanning after a downsize:** the copy is kept, counted once, and comes back undecided after undo.
- **Whole app (Playwright):** downsize an email, compare a picture, save files and find them on the disk.

### With the test account

Asked for separately before it runs. About 15 emails, under 300 MB down and 50 MB up, and under 5,000 units.

1. Downsize emails with photos inline and attached, HEIC and PNG, some with a PDF or video beside them. Compare each copy with its original.
2. Remove files with saving on, and compare the saved files with what was sent.
3. Undo some of both.
4. Look at the results in Gmail on the web and on a phone.

## Order of work

1. Move reading and building copies out of `runner.py`.
2. The download count and limits.
3. Shrinking pictures, and rebuilding with them.
4. The runner: downsizing, the kept copy, the order of a run.
5. Turn Downsize on in the interface, with See it downsized and the size choice.
6. Saving files.
7. The checks with the test account.
8. Videos: a short spec, then the same steps.
