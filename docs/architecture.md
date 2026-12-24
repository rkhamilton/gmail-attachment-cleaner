# Architecture

Read this before you change the code. It explains why the app is built the way it is, the rules that a change must not break, and what we learned about Gmail that Google doesn't document. What the app does is in the [feature list](feature-list.md).

These words have a specific meaning here:

- **Account:** a Gmail account that the user has added to the app. The user can add several, and chooses which one to work on from the app's account menu.
- **Scan:** the app reads the mailbox and builds its list of the emails that have attachments.
- **Mark:** the user chooses what to do with an email: keep its files, remove them, or **downsize** them, which means making its photos and videos smaller.
- **Clean:** the app goes through the marked emails. For each one, it adds a **copy** to Gmail with the files removed or downsized, and moves the **original** to Trash. The user can choose to save the files to the computer first.
- **Undo:** the app takes the original out of Trash and moves the copy to Trash.

## Accounts and data

- **Scans, cleans, and other long jobs run in the local server, not in the browser,** so closing the web page doesn't stop them. They save their progress in the database, so they can resume after the app is closed or the connection is lost.
- **Only one account is open at a time.** The user can't switch accounts while the app is cleaning. If a clean is only waiting, for example for the internet connection, the user can switch, and that ends the clean. The next time the account is opened, the app finishes any email that was partly done. The other emails stay marked. Before it opens another account, the app waits until the last Gmail request for the previous one has ended. Otherwise, a user could switch away and quickly back while Gmail was still adding a copy. The app would see an email that was only partly done, and could add a second copy.
- **Every request from the web page includes a session ID.** The server creates a new ID each time it opens an account, and refuses requests that have an old one. For example, a user has the app open in two browser tabs, and switches from account A to account B in the first tab. The second tab may still show account A. Each account has its own database, and its attachments are numbered from 1, so both accounts have an attachment 5. Without the session ID, clicking attachment 5 of account A in the second tab would open attachment 5 of account B.
- **The app ignores a Google sign-in that the user has given up on.** To add an account, the user signs in on Google's website. The user might leave that page open, go back to the app in another tab, and click **Cancel**. If the user later finishes signing in on Google's page, the app doesn't add the account. Otherwise, the app would add and open an account that the user had decided not to add.
- **The user's marks are stored in a separate table from the list of emails.** A scan can delete and rebuild the list, because everything in it can be read from Gmail again. The marks exist only in the app, and can't be recovered if they are lost. A scan never touches them. If you write a database migration, make sure that it keeps them.
- **The app keeps a permanent record of the files it has read or cleaned, and of how much it has downloaded.** For each file, this includes the type and size, and the new size if it was downsized. The record stays on the user's computer. A developer can print totals from their own copy with `uv run --project backend report`, to check the size estimates or investigate a problem with Gmail's limits.

## Reading Gmail

**The app must never cause Google to throttle, limit, or block an account.** The user could lose access to their email. This rule comes before speed and features.

### Why the app uses both IMAP and the Gmail API

**The app reads over IMAP because it is much faster.** IMAP returns the details of thousands of emails in one request, and can download part of an email. With the Gmail API, reading the details of one email costs 60 units of a [quota](https://developers.google.com/workspace/gmail/api/guides/quotas) of 6,000 units a minute. That is 100 emails a minute, so listing a large mailbox would take hours.

**The app makes changes through the API,** because the API lets it choose which conversation the copy goes in. IMAP doesn't.

**The app also reads an email's labels and date from the API just before it cleans that email.** The copy must have the same labels and date as the original. IMAP doesn't list Gmail's categories, such as Promotions, and its dates can be wrong by a few minutes.

### Limits on IMAP

Google publishes [limits for Workspace accounts](https://knowledge.workspace.google.com/admin/gmail/gmail-bandwidth-limits): 2,500 MB of downloads and 500 MB of uploads a day. We found no published limits for personal accounts. When an account goes over its limit, Gmail adds `[THROTTLED]` to its replies and slows the account down for an hour to a day, or longer if requests continue.

The user's mail apps count toward the same limit, so an account can be throttled even when this app downloads very little. Our test account was throttled once, when this app and two mail apps were all downloading email from it. We don't know which one caused it.

- **The app uses one IMAP connection for each account, and sends one request at a time.** Requests for the emails on the screen go first.
- **The app makes a few large requests instead of many small ones.** After the first scan, it asks only for what has changed.
- **The app loads thumbnails only for emails on or near the screen, not for the whole mailbox.** It downloads at most 1,500 MB for this in any 24 hours, which leaves room for scans and the user's mail apps. After that, a thumbnail loads only when the user clicks its picture.
- **The app usually downloads only the first 64 KB of a photo to make its thumbnail,** because cameras and phones store a small preview there. If there is no preview, the app has to download the whole picture. It does this right away for pictures up to 1 MB. For a larger one, it waits until the picture is on the screen and the user has stopped scrolling, or until the user clicks it.
- **If Gmail throttles the account, the app stops all IMAP requests.** Scans, thumbnails, and cleaning all wait. The first pause is 1 hour, and later ones grow to 12 hours if throttling continues. The pause is saved, so restarting the app doesn't end it. The user can stop a clean that is waiting, unless an email is partly done, but can't shorten the pause. Don't add a way to do that.

### Limits on the Gmail API

Google also has a daily limit on how much an app can download and upload through the API. It says that this limit is [equal to the one for IMAP, but counted separately](https://developers.google.com/workspace/gmail/api/guides/handle-errors).

- **The app adds up the quota cost of its requests before sending them,** and stays under 5,000 of the 6,000 units a minute.
- **The app downloads at most 1,500 MB and uploads at most 250 MB in any 24 hours.** It also downloads at most 500 MB in an hour. A clean that reaches the hourly limit waits, and then continues.
- **A clean that reaches the 24-hour limit ends, and the app starts a new clean later for the emails that are left.** Only one clean or undo can run at a time, so a clean that waited all day would prevent the user from undoing anything. If the app was closed when the new clean was due, the app asks the user before starting it.
- **The app chooses when to start the new clean by estimating how much the remaining emails will download.** It waits until the 24-hour limit has room for all of them, or for nearly a full day's downloads if there are more. If the estimate is too low, the new clean soon reaches the limit again. The app always waits at least 15 minutes between these cleans, so a bad estimate can't make it start one after another without a break.

### What the app downloads to clean an email

- **When the app removes files, it doesn't download them.** It downloads only the parts of the email that it keeps, such as the text, the small header of each file, which gives its name and type, and the first 16 KB of the email, which contain its header. It does this over IMAP, and it is usually less than 30 KB. If a file starts within those 16 KB, the app ignores that piece of it.
- **When the app downsizes or saves files, it downloads the whole email through the API.** Downloading only the files would use about a quarter less data, but neither way of doing that is good enough:
  - Over IMAP, the downloads would count toward the limit that the user's mail apps share.
  - Through the API, the app couldn't be sure that it had the right file. It identifies files by their IMAP part numbers, and Google doesn't document how those match the numbers that the API uses. Replacing the wrong part would damage the email.

## Changing emails

- **An interruption never loses an email.** The app records each step (`cleanings.py`) before it starts the next one (`cleaner.py`). After it adds the copy to Gmail, it downloads that copy from Gmail, and checks that it is the same as the one it built. Only then does it move the original to Trash. If the user chose to save the files, the app first checks that the saved files are there.
- **The app checks that it is changing the right mailbox.** Before its first change after opening an account, it asks Gmail which address the saved sign-in belongs to. If that isn't the address of the open account, it stops. This should never happen, but if a bug ever mixed up two sign-ins, the app would change the wrong person's email.
- **The app copies the original's header lines, such as From, Subject, and Date, without changing a byte.** Don't write them with Python's email library, which can change their line breaks and encoding. Only the headers that describe the email's contents, such as Content-Type, may be different in the copy. The app also adds one header of its own, `X-Gmail-Attachment-Cleaner`, so that it can recognize its copies.
- **To get an email's header over IMAP, the app downloads the first 16 KB of the email and takes the header from that.** IMAP has a simpler request for just the header, `BODY[HEADER]`, but don't use it to build a copy. Some emails, often old ones, contain letters such as ü in their header without the encoding that email requires, and Gmail changes those lines when it is asked for the header alone. It may replace each letter with `�`, or encode the whole line, including the email addresses in it. The copy would then have a damaged subject or damaged recipients, and the original would go to Trash. We tested this in December 2026: `RFC822.HEADER` and `BODY[HEADER.FIELDS]` have the same problem, but the start of the whole email comes exactly as it is stored.
  - The header ends with an empty line, so the app can tell whether it has all of it. If the header is longer than 16 KB, the app asks for more.
  - The parts inside an email, such as its text, have small headers of their own. The app can't get those in the same way, because a part may come after a large attachment. If one of them shows signs of this problem, the app leaves the email as it was.
- **The app leaves an email alone if a copy of it could lose something** (`safety.py`). For example, it doesn't change signed emails, because any change would break the signature. The reasons are in one ordered list, and the user sees the first one that applies. If you find a new kind of email that the app can't copy safely, add it to that list.
- **When the app removes files, it checks that Gmail's description accounts for the whole email.** The app doesn't download the files, so it relies on Gmail's list of the email's parts. If that list lacked a part, the copy would lack it too, and nobody would be told. This is rare, but one of our sample emails has six files, and Gmail lists only two. So the app adds up the sizes of all the parts, their headers, and the dividers between them, and compares the sum with the size of the email. If more than 100 bytes are missing from the sum, it leaves the email as it was.
  - Many old mail programs wrote a line such as "This is a message in MIME format" before the first part. The app leaves that out of the comparison if it is within the first 16 KB of the email. A long text after the last part still counts, so a few healthy emails are left alone.
  - The sum is not exact, because Gmail changes the line breaks in the headers of parts when it sends them. A left-out text that is very short could be missed.
- **The app and Gmail must agree on the divider between an email's parts.** The header of an email names a line that separates its parts. If the app can't read that name, or reads it differently from Gmail, it leaves the email as it was, because it could cut the email in the wrong places.
- **Meeting invitations are never touched.** An invitation can be beside the text, attached as a file, or both, as Google sends it. The app recognizes one by its type, or by a name that ends in `.ics`. It does this in one place, `_parts` in `imap.py`, where it turns Gmail's description of an email into texts and files. An invitation is neither, so it isn't listed and never gets the app's note. The app downloads it with the text, and checks that the copy has it byte for byte. If you change this rule, also write a database migration, because the list of emails was built with the old one.
- **The app compares the copy with the original before it adds the copy to Gmail** (`compare.py`). The later check, of the copy that Gmail stored, can't notice a mistake that the app made while building the copy, because it compares the copy with the app's own version. The first check looks at the original instead: the headers must be the same, the parts that the app didn't change must be identical, and the text must say the same thing apart from the app's notes. The header of each part that the app changed must also say everything that it said before, apart from how the part is stored and, for a file, its name and size.
- **Files that look repeated are checked again just before they are removed** (`repeats.py`). The list of repeated files goes by name and size, because comparing contents would mean downloading them. That isn't proof. For example, two versions of a form can have the same size, or the user may have deleted the earlier email since. So before the app cleans an email that was chosen from that list, it asks Gmail whether the earlier email is still there, and compares the files. It reads files up to 24 KB completely, and the first, middle, and last 8 KB of larger ones, which is about 50 KB for each pair. A difference elsewhere in a large file could be missed.
- **The app never guesses what a file or a text contains.** Emails store files as text, and that text can be damaged. For example, some old mailing lists added a line after the end of a file. Python's decoders often return wrong bytes for such data without an error. So the app uses its own strict decoder, `decode_exactly`, for everything that is saved, downsized, or changed. If the decoder isn't sure, the app leaves the file or the email as it was. Use the forgiving decoder, `decode`, only to show a preview.
- **The app checks that every download is as long as Gmail says it should be.** A text that was cut short can look like a complete one, so the app would otherwise build a copy without the end of it. If the size is wrong, the app leaves the email as it was, and the user can try again.
- **The app never changes the character set of the user's text,** unless the text is plain English letters, which are the same in both. Old programs often named the wrong character set, so converting the text could garble it. If the note contains a character that the text's character set doesn't have, the app writes a similar one, or a question mark.
- **When the app downloads a whole email, it keeps the download on disk until that email is done.** After an interruption, it doesn't have to download the email again. It doesn't keep the copy that it builds, because it can build an identical one from the download at any time. It does keep any videos that it made smaller, because making them again can take minutes.

### Photos and videos

- **The app makes only JPEG and HEIC photos smaller,** because other picture formats are harder to shrink reliably, including preservation of metadata.
- **The app copies a photo's metadata without interpreting it.** An image library would drop anything that it doesn't recognize. If some metadata can't be kept, the app does not modify the photo at all.
- **Before the app replaces a photo, ffmpeg reads all of the original** (`shrink.py`). The libraries that read photos fill in what is missing from a damaged one without an error. For example, an iPhone photo that was cut in half came out half green. If ffmpeg reports anything, or can't be run, the photo stays as it is. This doesn't catch all damage, such as most single wrong bytes in a JPEG.
- **An H.265 video stays H.265, and everything else becomes H.264.** HDR videos from phones use H.265. Converting them to H.264 would mean removing the HDR, and the colors looked wrong when we tried it.
- **The app copies a video's date, place, and camera from the original file with its own code** (`mp4.py`). ffmpeg can write this information too, but it stores it in a way that Apple's software doesn't read.
- **The app decodes each new video from start to end** to check that it isn't damaged. It also checks that the length and number of frames match the original closely, and that all of the sound is still there.

### Undocumented Gmail behavior

We found these with a test account:

- **Gmail sometimes puts the copy in a new conversation,** even when the app gives the ID of the correct conversation. The app moves that copy to Trash and tries once more. If it happens again, the app reports that the email couldn't be cleaned.
- **Phones show a notification when an unread email is added,** even if the email is years old. The app adds every copy flagged as read. If the original was unread the app then marks the copy as unread as a second step after checking it. This flow prevents any notifications on mobile devices.
- **The copy of a snoozed or muted email isn't snoozed or muted,** and the API has no way to change those flags. The app finds these emails with the searches `in:snoozed` and `is:muted`, and doesn't clean them.
- **The sizes that Gmail gives are exact, with one exception over IMAP.** Some emails are stored with a bare line feed at the end of each line, instead of a carriage return and a line feed. Over IMAP, Gmail sends each of those lines with both characters, so the part is one byte per line longer than the size it gives. Through the API, the size is always exact.
- **After an undo, Gmail may answer with the wrong number for an email.** IMAP identifies each email by a number, its UID, and an email gets a new one when it comes back from Trash. If the app read that email earlier on the same IMAP connection, Gmail may return it under its old number. The app never guesses which email such an answer belongs to. It opens a new connection and asks again, because a new connection gets the right number.
- **Taking an email out of Trash doesn't put it back in the Inbox.** During an undo, the app gives the original the same labels that the copy has at that moment. This also keeps any changes that the user made after the clean. For example, if the user archived the copy, the original comes back archived.

## The list of emails

- **The interface calculates the height of every row before it loads any thumbnails or text,** so the list doesn't jump as they arrive. The heights are calculated in `display.ts`, and `rows.css` must match them.
- **The interface keeps the IDs of all the emails in the list, in order, and asks the server for rows by ID, not by position.** The list normally shows only emails that aren't marked yet. When the user marks one, the server no longer counts it in that list, and every email after it moves up one position. If the interface asked for rows 101 to 200 at that point, it would miss the email that had just moved from 101 to 100.

## Security

Any website that the user visits could try to send requests to the local server, and any email could contain a harmful file.

- **The server accepts connections only from the user's own computer.** It also checks the `Host` header of every request. Without that check, another website could point its own domain name at 127.0.0.1 and reach the server.
- **The start command opens the app with a secret token in the address,** and the server replaces the token with a cookie. Every API request needs the cookie. A request that changes something must also have the app's own address in its `Origin` header.
- **The app connects only to a server that proves it is Google's.** Antivirus software and some networks answer in Google's place, so that they can read or change what passes. When the app only removes files, the text of the copy comes over IMAP, so a change made on the way would end up in the copy. Python's IMAP library accepts any server unless it is told otherwise, so the app gives it the same list of trusted certificate authorities (`certifi`) that the API requests use. If the server's certificate is refused, the app sends nothing, tells the user why, and tries again later, as it does when the connection is lost.
- **When Google sends the user back to the app after a sign-in, the browser doesn't include the cookie,** because the request comes from another website. Instead, the server checks the OAuth `state` value. This is a random value that the app created when the sign-in started, and that Google sends back, so it proves that the app started this sign-in.
- **Only pictures, videos, and sounds open inside the app's web page.** When the user clicks any other attachment, such as a PDF or an Office document, the app downloads it and opens it in the computer's default program for that type of file. This is because some files, such as web pages and SVG pictures, can contain code. If one opened inside the app's web page, its code could use the app to read and change the user's email. The app marks the files that it opens in other programs as downloaded from the internet, so macOS and Windows check them before running anything.
- **The app tells ffmpeg which format each file is, whatever it looks like.** ffmpeg reads videos and HEIC photos as MP4 or MOV files, and a JPEG photo as a single JPEG picture. Some other formats contain a list of more files to open. Without this rule, a harmful file that pretended to be a video or a photo could make ffmpeg read other files on the computer.
- **The app stores the token that Google gives it after a sign-in in a file that only the user can read,** instead of the system keychain. macOS asks for a password when a different program reads a keychain item, and it treats Python as a different program every time uv updates it.
