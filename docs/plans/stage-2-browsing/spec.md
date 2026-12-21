# Stage 2: Browsing

## Status

Built and tested with fakes (backend tests, interface tests, and whole-app tests on a fake mailbox of 3,000 emails, received and sent). How it was built is in the [architecture](../../architecture.md); this spec is kept as the plan it was built to. Decisions made while building:

- **A short gap for rows off screen:** the rows on screen are fetched at once; batches for the screens ahead and behind are half a second apart (the owner chose this over a daily download cap, to be revisited once the live test measures a screen's downloads).
- **Warm-up is bounded:** it fills in the next 200 rows past the window, one batch of 10 messages every 2 seconds, starting 3 seconds after scrolling stops. The spec left the limit open; an unbounded warm-up could read a whole mailbox's photos and risk throttling.
- **The whole message's text**, once shown, is kept with the downloaded files (same limits), so showing it again doesn't ask Gmail.
- **"Who sent it: Me"** counts emails from the account's own address and those labelled Sent or Draft.
- **"All years"** goes back to the year bars and keeps the chosen year, so Shift-click can then extend it to a range of years. Choosing a chosen month again goes back to its whole year.
- **Sizes** in the list, the Size filter and the sort are the whole email's size, as Gmail counts it. The header's Attachment storage is the attachments' total.
- **Only pictures, videos and sounds** are shown inside the app. Any other file, including HTML and SVG, opens in the computer's app, because a page could run code in the app.
- **Thumbnails** are kept at up to 384 px a side, so Large tiles stay sharp on high-density screens when made from a whole picture.

Remaining, in order:

1. The stage 1 checks with the test account (stage 1 spec), starting with whether Gmail still throttles it.
2. **Done: a screen of thumbnails on the test account** (2026-12-21, `uv run pytest -m live tests/live/test_live_previews.py -s`). Ten rows and the twenty after them, with 74 pictures, took 16 MB and 10 seconds, with no throttling. The starts of the pictures were about 6.5 MB of that. The other 10 MB was 14 pictures with no camera preview, fetched whole because they are under 1 MB. **Open:** a daily limit on thumbnail downloads, and fetching whole pictures only for rows on screen. At this rate, about 4,700 rows would use the 2,500 MB a day Google gives Workspace accounts.
3. The two checks under "To check during this stage", below.

Building stage 2 of the [roadmap](../../roadmap.md). Features are in the [feature list](../../feature-list.md) (sections 3 to 6), the layout is in the [main screen mockup](https://claude.ai/artifact/VNR1ASzcCbvatUNVBgZnkY), and the technical choices are in the [architecture](../../architecture.md).

## Done when

A person whose mailbox has been scanned can:

1. Page through every email with attachments in one list, biggest first, sorted another way if they like, with thousands of rows scrolling smoothly.
2. See for each email who sent it, the subject, the date, its size and the start of its text, with a strip of its attachments: a thumbnail for each picture and a tile with the name and size for everything else.
3. Narrow the list with the filter panels and the search box, see what each filter would show before choosing it, and clear filters one by one or all at once.
4. Open a picture full size, play a video, open a document in their computer's app, and open the email in Gmail.
5. Close the app and come back to the same filters, sort order and place in the list.

All of it reads Gmail only, and only when the person asks for something on screen. Nothing in Gmail changes.

## Not in this stage

| What | When |
|---|---|
| Review statuses, selecting rows, marking, the Status filter, the Queue | Stage 3 |
| Keyboard controls, apart from those inside the preview | Stage 3 |
| "Reviewed" and "Saved so far" in the header, and History | Stages 3 and 4 |
| Searching Gmail itself (Gmail's search syntax) | Later, if needed. The search box searches the local index |
| Gmail's categories (Social, Promotions and so on) in the Labels filter | Not planned: IMAP doesn't show them, and the API would cost 20 quota units per message |

## Protecting the account

The first rule of the architecture applies to everything here: the app must never get the person's account throttled, limited or blocked. Stage 2 is the first time the app reads Gmail while the person browses, so:

- **The index answers everything it can.** The list, the counts, the filters, the search and every tile's name and size come from the local index, with no Gmail request.
- **Gmail is read for what the person is about to see**, not for the whole mailbox at once: see Smooth scrolling.
- **Everything read is kept** on the computer, so nothing is fetched from Gmail twice.
- **One IMAP connection per account, shared.** Scans and on-screen fetches go through one Gmail reader, one request at a time, with what the person is looking at going first. The connection closes after 5 minutes unused.
- **Few, large requests.** The visible rows' needs are gathered into one IMAP command per part number (most messages keep their text and attachments at the same few part numbers).
- **The pause applies to all of it.** At the first `[THROTTLED]` reply everything stops: the scan and the on-screen fetches. Tiles stay as names and sizes, and the screen says when the app will try again.
- **Downloads of whole files happen only when the person asks**: opening a picture full size, playing a video, opening a document.

## Smooth scrolling

Scrolling must feel like a local app, at any speed, while Gmail is read at a pace that keeps the account safe. The two fit together because everything the list needs to lay itself out is local, and only pictures and the start of the text come from Gmail.

- **Rows never jump.** Every row has its height from the start, and every attachment tile shows its name, size and type icon at once. A thumbnail or the start of the text fills its place when it arrives, without moving anything.
- **Fetch ahead, not just what's visible.** The app fetches for the rows on screen first, then the next two screens in the direction of scrolling, then the screen behind. The window moves as the person scrolls, with no wait for scrolling to stop.
- **Fast scrolling doesn't waste requests.** A queued fetch for rows the window has already left is dropped before it is sent. A request already sent finishes and is kept.
- **Warm up while idle.** When the person isn't scrolling, the app keeps filling in thumbnails and text for the rows that come next in the current list, a batch at a time, so a long scroll later finds them ready. It stops when the person scrolls (the window comes first), at the first `[THROTTLED]` reply, and when the app closes. It picks up where it stopped.
- **Caches.** Thumbnails and the start of the text are kept on disk (see Cache policy), and the interface keeps the ones it has shown in memory, so scrolling back is instant. Thumbnails are served with long-lived cache headers, so the browser doesn't ask twice either.
- **Opening the app is instant** for anything seen before, and the first screen of a new filter or sort is fetched before anything else.

## Sent messages

Emails the person sent are often the best ones to clean: they already have the originals. They're in All Mail with the Sent label, so the scan already finds them.

- **The row shows who it went to**, not the person's own name: "To: Pat Doe" or "To: Pat Doe and 2 others", with a **Sent** badge.
- **A "Who sent it" filter:** Others or Me, with counts and sizes like every other filter. With Me chosen, the Senders panel becomes **Sent to** and lists the recipients.
- **Search** matches recipients too.
- **Drafts** with attachments show a **Draft** badge. Whether they can be cleaned is for stage 4.
- For stage 4: a cleaned sent email must keep its Sent label and must never be sent again. The API test showed inserted copies keep the Sent label.

This needs each message's recipients (To and Cc) in the index. They come in the same reply the scan already fetches (the envelope), so they cost nothing, but adding them later would mean fetching every message again. **This is the first piece of work in stage 2**, a change to the stage 1 scan made before anything else.

## Screens

The layout follows the mockup: a header, a sidebar of filter panels, and the message list. Until stage 3 there is no navigation in the sidebar (Review, Queue and History come with the things they show).

### Header

The app's name, the search box, **Attachment storage** (the total for the whole account), the thumbnail size setting, and the account menu with Sign out. The scan's progress, problems and pause, now shown on the Finished screen, move to a line under the header.

### Message list

One row per email, as in the mockup:

- Sender (name, or address if there's no name), or for a sent email "To:" and its recipients with a **Sent** badge; subject, the start of the message text, date and total size.
- An **Open in Gmail** link, which opens the conversation in Gmail on the web in the person's browser.
- A **Show the whole message** button that expands the text inside the row. The text is shown as plain text: an email's HTML is never shown as a web page inside the app, because it could run code or load trackers.
- The **attachment strip** across the full width, scrolling sideways when it doesn't fit. Each attachment is a tile with its name and size and a type icon, and pictures get a thumbnail on top when one is ready. An attachment with no name shows its type: "Picture, 240 KB".
- A **repeat** marker on an attachment that an earlier email in the same conversation also carries (same name and size): "Also in an earlier message".
- Above the list: how many emails the filters show and their total size, the sort menu (Biggest first, Newest first, Oldest first, Sender A–Z) and the active filters as removable chips with **Clear all**.
- With no emails to show: "No emails match these filters." and a **Clear all filters** button.

### Filter panels

As in the feature list, section 5, apart from Status (stage 3). Each value shows how many emails it would match and their size, counting the other active filters. Ctrl or Cmd-click chooses several values in one panel.

- **Senders:** biggest first, a People / Domains switch, a type-to-find box, and the first 10 with **Show more**.
- **Timeline:** a bar for each year, its height the storage of that year. Clicking a year narrows the list to it and shows that year's months instead, with a **All years** link back. To choose a range, drag across bars or Shift-click the end of the range. By keyboard: arrow keys move between bars, Enter chooses one, Shift and an arrow extend the range. (This settles the mockup's missing month view and drag.)
- **File type:** Pictures, Videos, Documents, Other.
- **Size:** over 25 MB, 10–25 MB, 5–10 MB, 1–5 MB, under 1 MB.
- **Labels:** the account's Gmail labels, with Inbox, Sent, Starred and Important named as in Gmail.
- **Saved views:** **Save current filters** asks for a name; each saved view restores its filters in one click; a view can be renamed or deleted.

### Search

The search box matches the sender's and recipients' names and addresses, the subject and attachment names, as the person types. It appears as a chip like any filter. It doesn't search the message text, which the index doesn't hold.

### Preview

Clicking a tile opens a preview over the list, as in the mockup:

- **Pictures** full size, downloaded when opened. HEIC and other pictures a browser can't show are converted to JPEG on the computer.
- **Videos** in a player. The video downloads only when Play is pressed: "Press play to watch. The full video (48 MB) downloads only when you play it." A format the browser can't play offers **Open in my computer's app**.
- **Documents and other files:** **Open in my computer's app** downloads the file and opens it there.
- Previous and next buttons step through the email's attachments, as do ← and →. Esc closes it.
- While a download runs, the preview says so; if the app is paused, it says when it will try again.

### Remembering where the person was

Filters, sort order, thumbnail size and the first email on screen are saved as they change, and restored when the app opens.

## How it works

### Getting the start of the text and thumbnails

Both are fetched together through the Gmail reader, in the order Smooth scrolling describes, and kept.

- **Start of the text:** the first 2 KB of the plain text part, or of the HTML part if there is no plain one, decoded with the part's encoding and character set, with HTML reduced to text. The first 200 characters are kept per message.
- **Thumbnails:** the first 64 KB of each picture. Phone cameras put a small preview (about 160×120) in that first part of a JPEG, and the app uses it. A picture with no preview there gets one made from the whole file if it is under 1 MB; bigger ones keep their tile until opened, after which the full picture makes the thumbnail. Thumbnails are stored as small JPEGs in the account's app-data folder, at the size of Large, and scaled down for Small and Medium.
- **A trade-off:** previews from phone cameras are small, so Large thumbnails of large photos look soft. Making sharp ones would mean downloading every photo whole, megabytes each, which the account protection above rules out. The full picture is one click away.
- **Videos** keep a tile with a play symbol and the length if known, as the feature list says.

### Whole files

Downloaded through the Gmail reader with `BODY.PEEK` on the attachment's part and decoded with its encoding. A file opened in the computer's app goes to the temporary folder.

### Cache policy

Everything fetched from Gmail is kept only as long as it is useful, and the disk it takes is bounded:

| What | Where | Removed when |
|---|---|---|
| Start of the text (200 characters) | The account's database | Its email leaves the index: deleted in Gmail, or cleaned in stage 4 |
| Thumbnails (small JPEGs, about 15 KB each) | `accounts/<address>/thumbnails/` | Its attachment or email leaves the index; and, past 500 MB in all, those viewed least recently first |
| Whole files (previews) | `accounts/<address>/files/` | Its email leaves the index; not opened for 7 days; past 1 GB in all, those opened least recently first |
| Files opened in the computer's app | The system's temporary folder, in the app's own subfolder | When the app next starts |
| All of an account's caches | | The account is removed from the app (stage 6) |

The limits are checked when the app starts and after each scan. Removing a cached item never touches Gmail. A thumbnail removed only for space is fetched again if its row comes back into view.

### The list

- The server answers list queries from the index: filters, search and sort in, a page of rows and the totals out. The interface asks for rows as they scroll into view (TanStack Virtual), so thousands of rows cost nothing.
- Filter counts come from the same query with one filter left out at a time, so each panel shows what choosing a value would give.
- The interface's state that is remembered goes in a small table in the account's database.

### Data added

- Each message: the start of its text, once fetched.
- Each attachment: whether its thumbnail exists, or that it has none.
- Saved views, and the remembered state.
- The test mailbox tool's photos gain an embedded preview, as phone cameras make, and a few keep none, so both paths are tested.

## Tests

- **Server:** list queries (each filter, combinations, search, sort, counts with one filter left out), the repeat marker, decoding the start of the text (encodings, character sets, HTML), finding the preview in the start of a JPEG, the Gmail reader's order (window first, then idle warm-up) and its pause, dropping queued fetches for rows the window has left, and the Who sent it filter.
- **Interface (Vitest):** the list, chips, each filter panel including the timeline by mouse and keyboard, the preview, and the empty state.
- **Whole app (Playwright):** browsing a fake mailbox of a few thousand emails, received and sent, with fake thumbnails: filter, search, sort, open a preview, restart and come back to the same place. Scrolling fast through the whole list keeps every row's height and never shows an empty row.
- **Against the test account:** thumbnails and the start of the text for the test mailbox tool's messages, checking how many bytes each screen downloads, after the stage 1 live tests and only once a check shows the account isn't throttled.

## To check during this stage

- How many bytes a screen of thumbnails downloads on the test account, and whether 64 KB finds the preview in every phone photo the test account has. Adjust before going on if it's much more than expected.
- That the Open in Gmail link opens the right conversation for the signed-in account when several Google accounts are signed in to the browser.
