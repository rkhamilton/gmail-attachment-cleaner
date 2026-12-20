# Google API test results

Results of the [test plan](plan.md), run on 2026-12-20 with a spare personal Gmail account. In progress.

## Summary

| Test | Result |
|---|---|
| A. Personal mode allows full Gmail access, by API and IMAP | Pass. Whether Google showed an "unverified app" warning wasn't noted. |
| A. Sign-in still works after 8 days | Due 2026-12-28 |
| B. Remove attachments | Pass on 3 made-up messages and a real conversation of 3 |
| C. Downsize pictures | Pass on 1 made-up message and a real conversation of 3, after a fix for iPhone photos |
| D. Undo and permanent delete | Pass. The storage total dropped by the expected amount immediately. |
| E. Index speed | Pass: about 61,000 messages a minute over IMAP |
| E. Thumbnails from part of a photo | Pass: 30 of 30 |
| F. Image formats | JPEG, WebP and HEIC pass. AVIF fails in Gmail on the web. |

## Findings

### Setup
- Creating the Personal mode client didn't enable the Gmail API. It has to be enabled separately. Sign-in succeeds without it, and the first request then fails with a 403 error.

### Indexing

| Method | Speed | 100,000 messages |
|---|---|---|
| IMAP | 2,013 messages in 2.0 s | about 2 minutes |
| Gmail API, headers only | limited to 300 a minute | 5.5 hours |
| Gmail API, full details | limited to 100 a minute | 16.7 hours |

- IMAP returned about 0.9 KB per message. Most were small made-up messages, so expect somewhat more on a real mailbox.
- For the 200 messages compared, sender, subject, size, conversation, read state, and attachment names and sizes matched the API.
- IMAP doesn't list Gmail's categories. Searching for social, promotions, updates and forums over IMAP gave the right messages. Searching for primary also returned messages without that label, so it can't be relied on.
- IMAP dates differed from the API's by up to about 5 minutes on some messages.
- For both reasons, read the exact labels and date from the API when a message is processed, as the test scripts do.

### Thumbnails
- The first 64 KB of each iPhone photo contained a preview. It took about 0.1 s, against 0.28 s on average for the whole photo.
- 28 of the 30 previews were 160×120, which is too small for sharp medium or large thumbnails.
- iPhone photos sent by email arrived as JPEG, so real HEIC photos are untested.

### Changing messages
- iPhone photos are MPO files: a JPEG with a hidden second image for HDR or depth. Downsizing keeps only the main image. Each 1.6 to 4.0 MB photo became about 200 KB at 1,600 pixels.
- Replies often repeat the earlier attachments. Each message in a conversation of 3 carried the same 3 photos, so each was changed separately.
- A trashed original with the same Message-ID didn't stop the copy from being found by a date search.
- Restoring a message from Trash doesn't put it back in the Inbox. Undo has to add that label again.

### Image formats
Copies of a real email sent from Gmail, with its 3 photos shown in the text and a video attached. The photos were converted at about 2 megapixels, with settings meant to look about the same.

| Format | Size of the 3 photos | Gmail web (Firefox, Safari) | Gmail iOS app | Apple Mail (macOS) |
|---|---|---|---|---|
| JPEG, quality 80 | 656 KB | Shows | Shows | Shows |
| WebP, quality 80 | 395 KB | Shows | Shows | Shows |
| AVIF, quality 60 | 348 KB | Wrong: broken previews in the attachment list | Shows | Shows |
| HEIC, quality 60 | 911 KB | Shows | Shows | Shows |

- WebP is the smallest format that works everywhere tried, 40% smaller than JPEG.
- HEIC came out larger than JPEG at these settings.
- In a first attempt, the script marked the photo in the text as an attachment, which real emails don't do. Gmail's phone app then showed only thumbnails, for every format. Downsizing has to keep each picture's original placement.

### Storage total
- Before: 0.42 GB of 15 GB, with the "test 1" originals in Trash.
- At 16:05 EST, the three "test 1" originals (about 83 MB) were permanently deleted. Expected after: about 0.34 GB.
- After: 0.34 GB, shown immediately.
- So space in Trash counts toward the total, and a permanent delete frees it at once.

### Checked by eye
- In Gmail, the cleaned made-up messages and real conversations looked right, including the smaller photos.

## Still to do
- Check the sign-in on or after 2026-12-28.
