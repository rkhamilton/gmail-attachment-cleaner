# Stage 5: Downsizing, and saving attachments

## Status

Agreed with the owner in discussion on 2026-12-22, reviewed by a fresh agent, and updated from both. Steps 1 to 7 of the order of work are built, and step 8's checks with the test account passed on 2026-12-22 (`tests/live/test_live_downsizing.py`), as did the owner's look at the results in Gmail. Step 9, videos, has its own spec and status in [videos.md](videos.md).

ExifTool compared 73 public sample photos from iPhones, Android phones and cameras with their smaller versions. Only what is meant to change did.

Not done yet: motion photos from Google and Samsung phones, for which there were no samples, and trying the folder window on Windows.

Building stage 5 of the [roadmap](../../roadmap.md). Features are in the [feature list](../../feature-list.md) (section 9), what we learned about picture formats is in the [API test results](../google-api-test/results.md), and the steps for cleaning one email are in the [stage 4 spec](../stage-4-removing/spec.md). Where the feature list and this spec differ, this spec wins.

## Done when

A person can:

1. Mark emails **Downsize**, and choose how small their pictures become.
2. Clean them, and find each email in Gmail with its pictures in the same places, smaller, with all their photo information, and every other file as it was.
3. Tick **Save the files to this computer first** on Ready to clean, and find every file in a folder they can open.
4. Save a single file from the preview.
5. See beforehand how long the downloading will take, in days if it is days.
6. Lose power, network or sign-in at any point and never lose an email, or a file they asked to save.

## What people use this for

Most attachments people clean are ones they don't care about, and those are removed without downloading anything. Downsizing is for pictures that are worth keeping but not worth their space. Saving is for the few that are worth having outside Gmail. So neither has to be fast for a whole mailbox, and removing must not become slower because of them.

Someone who wants a copy of everything first is better served by [Google Takeout](https://support.google.com/accounts/answer/3024190), which doesn't use these allowances. The app mentions it when a save would take more than a day, and says that it gives one big file that needs a mail program to open.

## Changes to the feature list

| Feature list | This spec | Why |
|---|---|---|
| Three folders by type, in Pictures, Movies and Documents | One folder, `Gmail Attachments` in the home folder, which can be changed | There is one place to look, or to move to another drive. macOS also asks for permission before a program may write to Documents. |
| `<account email>/YYYY/MM/sender/` | One folder per sender, with the date at the start of each file's name | Years, months and senders make many folders with a file or two in each. |
| JPEG or WebP | Always JPEG | WebP came out 40% smaller in our test, but a picture saved out of an email should open anywhere, and keep its photo information in every program. |
| Videos can be made smaller | After pictures work on the test account, with a short spec of its own | It needs ffmpeg on every computer, takes minutes a video, and shares nothing with pictures except the downloading. |
| The note says where files were saved | The note is the same whether or not they were saved | The owner's decision. The note says what changed in the email, not what the person did with the files or why. Cleaned shows where they are. |

## Google's limits

Read on 2026-12-22 ([quotas](https://developers.google.com/workspace/gmail/api/guides/quotas), [errors](https://developers.google.com/workspace/gmail/api/guides/handle-errors), [bandwidth](https://knowledge.workspace.google.com/admin/gmail/gmail-bandwidth-limits)).

- Downloading over IMAP: 2,500 MB a day, for Workspace accounts. Going over can suspend the account, "typically" for an hour and for up to 24. Mail apps count toward it. Google publishes nothing for personal accounts.
- That page doesn't list the API. The errors page says the API's bandwidth limits are "equal to, but independent of, IMAP", so 2,500 MB is what we infer. Going over returns 429 with a time to try again.
- Google publishes no hourly limit for IMAP or the API. For Gmail on the web it is 750 MB an hour.

**These downloads use the API, not IMAP.** The person's mail apps and the app's thumbnails use the IMAP allowance, and going over that one can lock the account. The two could be added together, but the app doesn't: it would take from the mail apps' share for a gain nobody asked for.

| Limit | Google's number | What the app does |
|---|---|---|
| Downloading by API, a day | 2,500 MB, inferred | At most 1,500 MB in any 24 hours |
| Downloading by API, an hour | Not published | At most 500 MB in any hour |
| Uploading by API, a day | 500 MB, inferred | At most 250 MB, as now |
| Quota units a minute | 6,000 | At most 5,000, as now |

- **Emails are fetched whole** (`messages.get`, raw, 60 units). Fetching their files one at a time (`messages.attachments.get`) would be about a quarter less data, but Google doesn't document how its part numbers relate to IMAP's, or whether it returns text files in their original character set, and the exact bytes matter here.
- **An email is started only if all of it fits** in what is left of the hour's and the day's allowance, downloads and upload. The download is kept on disk until its email is done, so an interruption never downloads it twice.
- **Everything the API sends back is counted as it travels,** so a 2.4 MB photo counts as about 4.4 MB. That includes reading each copy back to check it.
- The expected size is counted before the request, and the real one after it. A download that fails counts in full.
- The counts are saved, so a restart doesn't reset them.
- 429 and 403 are handled as in stage 4: the run pauses, the pause is saved, and nothing can cut it short.

At these limits the app downsizes about 300 typical phone photos a day: 4.4 MB down for each, and about 0.6 MB to read its copy back. An email that also holds a video costs far more, because the video has to be downloaded, uploaded and read back unchanged.

**Removing without saving still downloads no attachments.** Those emails are cleaned first in every run, so they never wait for a daily limit. After them come the emails that free the most space for what they download.

## Downsizing

### The settings

Pressing Downsize asks how small, for the emails it was pressed for:

> **Downsize 214 emails**
> Photos   Size: 1 MP · **2 MP** · 4 MP   Quality: 80%
> Each photo becomes about 310 KB. Cleaning these 214 frees **about 480 MB**.

- The settings belong to each email, because what is worth keeping large differs from one group of emails to the next. At first they were one choice for a whole run, on Ready to clean.
- The dialog offers the settings used last, and Enter accepts them, so by keyboard it is D, then Enter. Keep and Remove ask nothing.
- Ready to clean shows each email's settings. Pressing them, or Downsize again with emails selected, changes them. That counts as deciding again: a clean that carries on the next day leaves those emails for the person to confirm.
- The size per photo changes with the settings. Measured on one 12 megapixel, 2.4 MB iPhone photo, at quality 80: 190 KB at 1 MP, 310 KB at 2 MP and 530 KB at 4 MP. More photos are measured before settling the estimates.

There is no before and after comparison: at 2 MP a photo is still about as large as the preview, so the two would look the same.

### Which pictures

| Picture | What happens |
|---|---|
| JPEG and HEIC, the formats phones and cameras use | Made smaller and saved as JPEG |
| Every other format: PNG, WebP, TIFF, BMP, GIF, camera raw and so on | Left as they are |
| A JPEG or HEIC that is damaged, CMYK, or holds several separate pictures | Left as they are |

**Only what can be shrunk simply and reliably is touched.** Others were considered: a TIFF can hold many pages, and its photo information can't be copied reliably; most PNGs are screenshots, whose text JPEG blurs. A format is one entry in a table, with a function that reads it, so another can be added without changing the rest. PNG would be next, if the owner's mailbox shows that it matters (see "What is recorded").

- **The app goes by what a file contains, not its label,** because older mail programs mislabel photos. iPhone photos are JPEGs with a second, hidden picture (MPO). Pillow calls those animated, so they need their own check.
- **Photos with a short video hidden inside** (motion photos, from some Android phones) become ordinary photos. The settings say so. A video sent as a file of its own is never touched.

Downsize is offered only for emails with a JPEG or HEIC over 150 KB (or a video, see [videos.md](videos.md)), by the index. The lowest settings make photos of about 120 KB, so below that no setting helps, and it keeps out most emails whose only picture is a signature logo. It was 300 KB at first, which hid the photo settings for photos that 1 MP could still halve. When an email's pictures or videos can't be made smaller, the dialog says so.

### How a picture is made smaller

1. **Shrink it** to the chosen number of megapixels, keeping its shape, with Pillow's Lanczos filter. A picture that is already that size or smaller keeps its dimensions: nothing is ever enlarged.
2. **Save it as JPEG** at the chosen quality.
3. **Put the original's photo information back** (see below).
4. **Compare the file sizes,** photo information included. Unless the new file is at least 20% smaller, the original is kept, byte for byte. So a picture is never replaced by a larger file.

**If no picture in an email comes out smaller, nothing is changed in Gmail.** The email becomes Keep files, so that it isn't downloaded again by every clean, and the run's result says how many there were and why: "Its pictures are already small", or "Its pictures couldn't be made smaller". It isn't counted as a failure.

### Photo information

**Everything the original says about the photo is kept:** date, place, camera, lens, exposure, the camera maker's own notes, captions, keywords, ratings, copyright, and the color profile.

- For a JPEG, its information blocks (EXIF, XMP, IPTC, ICC, comments and any a camera added) are copied into the new file byte for byte, not read and written again. Rewriting loses what a library doesn't understand, such as the maker's notes.
- **The picture isn't rotated.** Its stored direction and its orientation tag both stay as they were, so they still agree, and so does the small preview inside the EXIF.
- Only the tags giving the width and height in pixels are changed, in place, to the new ones: in EXIF, and in XMP if they are there too.
- For a HEIC, the same blocks are taken from the file and written as JPEG holds them. pillow-heif turns the picture upright and sets the orientation tag to match.
- **Left out:** a second picture or a video hidden in the file, such as an iPhone's HDR layer, and only the entries that point to it. The result is an ordinary, non-HDR photo.
- **If any of the information can't be carried over** (a block too large for a JPEG, say), the picture is left as it is.

For the builder: copy every block except a fixed list, such as the index of hidden pictures and Apple's `AROT`. It was first the other way round, but cameras from before about 2000 keep their date and settings in blocks of their own, which were lost. Never copy Adobe's APP14, which describes how the old file stored its colors and can make them wrong in the new one. Pillow writes the comment by itself, so don't add it twice.

### In the email

- Each picture stays in its part, inline or attached as before, with the same content ID, so pictures shown in the text still show there. Its name changes only if its type does: `beach.heic` becomes `beach.jpg`.
- Every other file is as it was, byte for byte.
- The note: "[Pictures made smaller: beach.jpg (3.2 MB to 310 KB)]".

### Afterwards

- **The copy still has attachments, so the next scan finds it as a new email.** It is recorded as Keep files when it is made, or it would come back to be decided on again. The person can still choose to remove its files later. Undo takes that record away.
- **An email changed twice is undone latest first.** If a downsized email's files are later removed, undoing the downsize would bring the original back beside the newest copy. So Undo on the earlier change says to undo the later one first. Undoing a whole run skips such emails and says how many.
- A downsized email counts once in the emails decided on, not once as cleaned and again as kept, however many times it was changed.
- The estimates in the list and on Ready to clean use the settings instead of "half", and keep saying "about".

## Saving files

### Before cleaning

On Ready to clean, in place of the amber warning:

> ☐ **Save the files to this computer first**
> Without this, they're gone for good once Gmail empties the Trash.

Ticked:

> ☑ **Save the files to this computer first**
> They go in the **Gmail Attachments** folder in your home folder, in a folder for each sender. Each file's name starts with its email's date, for example: Mom › 2019-03-14 dog.jpg
> **Open folder** · **Change folder**
> 4.3 GB to download, about 4 days. The app downloads up to 1.5 GB a day, so that Google doesn't limit your account. If you only want a backup, Google Takeout can give you all your email, in one big file that needs a mail program to open.

- Off by default, and remembered. It applies to the whole run: to every file removed, and to the original of every picture made smaller.
- The run doesn't start if the disk hasn't room for the files and 1 GB to spare. If the folder goes away or the disk fills during a run, the run stops and says so. No email is marked as failed for it.
- **Cleaned** repeats where the files are, with **Open folder**.

### Folders and names

```
Gmail Attachments/
  Mom/
    2019-03-14 dog.jpg
    2019-03-14 dog (2).jpg
    2019-04-02 garden.jpg
  Sent by me/
    2020-06-01 roof.pdf
```

- One layout, with no settings for it. If people ask, a choice of "by sender" or "by year" comes before anything more flexible.
- **Every sender gets a folder,** even for one file. It is their name, or their address if they have none. Two addresses with the same name share a folder.
- **The same contents twice in one folder** are saved once, under the first name, whatever the dates. So a logo in every email from someone is one file. A different file with the same name becomes `(2)`.
- **A file is never written over.** Choosing a name and taking it happen under one lock, shared by the run and the preview, and the rename fails if the name has been taken meanwhile.
- Names are made safe for macOS and Windows, and long ones are shortened. Each file's own date is set to the email's. Files are marked as downloaded from the internet, as opened attachments already are.
- **Change folder** opens the computer's own folder window.

**The rule: an original goes to Trash only after its files are on the disk.** Each file is written under a temporary name, flushed to the disk, read back and compared, then renamed. Just before the original goes to Trash, the app checks that they are all still there at the right size. One that has gone is saved again from the kept download.

### One file, from the preview

The preview gets **Save**, which puts the file shown into the same folder and says where. It is for keeping one or two from a batch that is about to be removed. It uses the file the preview has already downloaded, and saves the original: a HEIC is shown as a JPEG, but saved as the HEIC it was.

## Long runs

**A run ends when the day's allowance is used.** The rest go back to Ready to clean, and a new run starts by itself when there is allowance again:

> **400 emails cleaned.** 600 carry on tomorrow at 9:14 am, if the app is open. **Don't carry on**

Stage 4 waits inside the run instead. For days, that would block starting another clean, undoing, and changing a decision, all while nothing happens. The upload limit now works this way too.

- The next run cleans what is in Ready to clean then, with the same settings. What was taken out stays out. Emails added meanwhile weren't confirmed, so they wait for the person to press Clean.
- "Carry on at" is saved. If the app is opened after that time, it asks before carrying on, because opening the app shouldn't change Gmail by itself.
- The computer has to be awake. The confirmation says this, and how many days it will take, when it is more than one.
- Reaching the hour's allowance is a wait inside the run, as it is short.
- The time shown comes from the units, download and upload limits together, whichever is slowest, and from whole emails, not only their pictures.

## What is recorded

**The owner's mailbox can be downloaded only so fast, so the first pass over it has to leave behind what is needed to improve the app.** Today it wouldn't: once an email is cleaned only its files' names and sizes are left, nothing says what a downloaded picture turned out to be, and the log keeps its latest 4 MB.

This comes before any other part of stage 5, and before the app is used on a real mailbox.

**For every file of every email cleaned, kept for good:** its type as labelled, size, whether it was inline, and what was done to it.

**For every picture read, also:** the format it really is, width and height, whether it hides a second picture or a video, and which kinds of photo information it has (not what they say). Thumbnails already read the first 64 KB of most photos, which holds nearly all of this, so it costs no extra downloads.

**For every picture downsized, or not** (added with step 5): the settings, the size after, how long it took, and if it was left alone, why.

**For the limits, by day and by hour:** what was downloaded and uploaded, over IMAP and over the API, and for what (scanning, thumbnails, previews, cleaning, saving). For every pause Google asked for: when, its answer, and how much had been used in the hour and the 24 hours before.

- It is kept in the account's database, which a scan never drops, and not in the log.
- It stays on the computer, like everything else.
- It is always on, with no setting: if it had to be turned on first, what wasn't recorded couldn't be found out later.
- **A developer command prints a report** (`uv run --project backend report`) of counts and sizes only, with no names, addresses, subjects or file names, so it can be discussed without showing anyone's email.

Questions it has to be able to answer:

- How much space does each format take, and would shrinking PNGs be worth building?
- How much do repeated files take? (On the [roadmap](../../roadmap.md).)
- How good are the size and time estimates, at each setting?
- Which pictures were left alone, and why?
- How much of each day's allowance goes on what, and what came before Google slowed the account, if it ever does?
- How much space do videos take, before building anything for them?

## How it works

- **The rebuilder** is given the parts being kept and a new picture for each one made smaller. It still works on bytes only and knows nothing about Gmail. The email's structure still comes from the same small IMAP request as now, and what the person saw is still compared with what Gmail describes.
- **Shrinking a picture** is its own module: bytes and settings in, JPEG bytes or nothing out.
- **The downloaded email is kept in a private file until it is done,** and its copy is built from that again whenever it's needed, always the same. So an interruption doesn't download anything twice, and the files are still there to save again if a saved one goes missing. Emails that download nothing are rebuilt as in stage 4.
- **Saving** is its own module: it is given files, a folder and a date, and returns where they went. A run and the preview both use it.
- **Usage** in `gmail.py` counts downloads beside units and uploads.
- **Records:** each cleaned email gains what was done to it (removed, or downsized and with which settings), each file's size before and after, and where it was saved. Each run gains its choice about saving files, so that changing them affects only the next one. "What is recorded" says what else is kept.
- Reading, building and checking copies is in `copies.py`, apart from the steps of a run in `runner.py`.

## Tests

- **Pictures:** every row of the table above, each orientation, a photo with the wrong label, a photo smaller than the target, one that would come out larger, a damaged file and an enormous one.
- **Photo information,** on real files from an iPhone, an Android phone and a camera, and motion photos from Google and Samsung phones: every tag in the original is in the result with the same value, apart from the ones listed. Compared with ExifTool while developing, and by block in the tests that stay.
- **Rebuilding:** files not shrunk have the same contents, inline pictures still show in the text, changed names and types, an attached email, and a text file that isn't UTF-8.
- **Limits,** with a fake clock: a day's and an hour's downloads, read-backs counted, failed downloads counted, a restart in the middle, no file downloaded twice after an interruption, and no request during a pause.
- **Long runs:** the day's allowance ends a run, the next carries on with only what was confirmed, "Don't carry on", undo and another clean in between, and opening the app late.
- **Undo:** an email changed twice, by itself and in a whole run.
- **Records:** every question above can be answered after a run, a scan and an undo, and the report contains nothing personal.
- **Saving:** names unsafe on Windows, the same name twice, the same file twice, saving from the preview during a run, a saved file deleted before the original goes, a full disk, a folder that goes away, and stopping the app between every step. An original is never in Trash without its files on the disk.
- **Running:** stage 4's interruption tests, run again for downsizing and for removing with saving. Removals that download nothing go first.
- **Scanning after a downsize:** the copy is kept, counted once, and comes back undecided after undo.
- **Whole app (Playwright):** downsize an email, save files and find them on the disk, save one from the preview.

### With the test account

Asked for separately before it runs. About 15 emails, under 300 MB down and 50 MB up, and under 5,000 units.

1. Downsize emails with JPEG and HEIC photos, inline and attached, some beside a PNG, a PDF, a video, an attached email or a text file that isn't UTF-8. Compare each copy with its original, photo information included.
2. Remove files with saving on, and compare the saved files with what was sent.
3. Undo some of both.
4. Look at the results in Gmail on the web and on a phone.

## Order of work

1. What is recorded, and the report.
2. Move reading and building copies out of `runner.py`.
3. The download count and limits, and runs that carry on the next day.
4. Shrinking pictures with their photo information, and rebuilding with them.
5. The runner: downsizing, the kept files, the order of a run, undoing latest first.
6. Turn Downsize on in the interface, with its settings.
7. Saving files, in a run and from the preview.
8. The checks with the test account.
9. Videos: a short spec, then the same steps.
