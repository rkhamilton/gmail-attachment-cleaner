# Gmail Attachment Cleaner

Free up Google storage by removing or shrinking old email attachments, while keeping the emails themselves. It is a web app that runs locally on macOS and Windows.

![The Choose emails page: a list of emails with previews of their attachments, and filters beside it](docs/images/choose-emails.png)

> **Status: in development.** Cleaning and undo have been tested on one Gmail account, on macOS. Installing on Windows and on Intel Macs hasn't been tested yet.

## What it does

1. **Choose emails.** The app lists the emails that have attachments, biggest first, with previews. Filter them by sender, type of file, year, size or label, or list only the emails that repeat files from earlier in the same conversation. Then remove the files, downsize the photos and videos, or keep them.
2. **Clean.** Nothing changes in Gmail until you click **Clean**. The files can be saved to your computer first.
3. **Undo.** A cleaned email can be restored while the original is in Gmail's Trash, which is up to 30 days.

![The Ready to clean page: three emails, the space they use, and the Clean button](docs/images/ready-to-clean.png)

### How an email is cleaned

Gmail doesn't allow an email to be edited. Instead, the app:

1. creates a new email with the same content, headers, date, labels and conversation, with the attachments removed or downsized, and a short note listing what changed
2. checks the new email in Gmail
3. moves the original to Trash

Google counts Trash as storage, so the space is freed when Gmail deletes the original after 30 days, or when you empty Trash. After that, the cleaning can't be undone, and files you didn't save are gone. The app itself never permanently deletes an email.

## Requirements

- macOS or Windows
- [git](https://git-scm.com/downloads)
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which installs Python and the backend's packages
- [fnm](https://github.com/Schniz/fnm#installation), which installs Node.js to build the interface

## Install

```sh
git clone https://github.com/rkhamilton/gmail-attachment-cleaner.git
cd gmail-attachment-cleaner
uv run --project backend start
```

The first start installs the pinned versions of everything else, which takes a few minutes. The app then opens in your browser, at `http://127.0.0.1:8765` or the next free port. If the app is already running, the same command opens it again. Press Ctrl+C to stop it.

## Connect a Gmail account

The app signs in with your own Google OAuth client, so there is no shared service between you and Google. Google's Personal mode makes this free and quick, and the client works only for the account that created it.

1. Signed in to Google with the account you want to clean up, open [Personal mode setup](https://console.cloud.google.com/auth/overview/personal).
2. Fill in the form as shown and click **Continue**. Leave **Use this client for an AI-powered agent** unchecked.

   <img src="docs/images/google-setup.png" width="430" alt="Google's Personal mode page, with Create a new project, Desktop app, a name, and the policy box selected">

3. Click **Download JSON**. Google shows this only once. Keep the file private.
4. Open the [Gmail API page](https://console.cloud.google.com/apis/library/gmail.googleapis.com), check that the new project is selected, and click **Enable**.
5. Optional: Google's sign-in page calls the app "personal-mode-app". To change that, set **App name** on the [Branding page](https://console.cloud.google.com/auth/branding).
6. In the app, choose the JSON file, then sign in with the same account.

   <img src="docs/images/setup.png" width="540" alt="The app's setup page, with the steps for the Google key and the Choose file button">

The app then lists your emails with attachments, which takes a few minutes for a large mailbox.

To add another account, open the account menu in the top right corner. Each account needs its own OAuth client, and its emails, choices and history are kept separately.

## Privacy

Your email goes only between your computer and Google. The app has no server of its own and sends nothing to its developers.

The app keeps its data in one folder: the OAuth client and sign-in, an index of your emails with attachments, thumbnails, the history of what was cleaned, and logs. Anyone with this folder can read and change your email, so keep it private.

| | Data folder |
|---|---|
| macOS | `~/Library/Application Support/Gmail Attachment Cleaner` |
| Windows | `%LOCALAPPDATA%\Gmail Attachment Cleaner` |

## Google's limits

Google limits how much email an app can transfer in a day, and slows down or briefly locks an account that goes over. It publishes [limits for Workspace accounts](https://knowledge.workspace.google.com/admin/gmail/gmail-bandwidth-limits), but we haven't found any for personal accounts. The app stays well below the published ones, and pauses if Google asks it to.

- **Removing files** without saving them doesn't download them, so it uses very little.
- **Downsizing, or saving files first,** downloads them. The app downloads up to 1.5 GB and uploads up to 250 MB a day. A larger job continues the next day, while the app is open.

To back up a whole mailbox, use [Google Takeout](https://takeout.google.com/) instead.

## Photo and video settings

Size and quality are chosen each time you click **Downsize**. The app never enlarges a file, and leaves it unchanged unless the new one is at least 20% smaller.

| | Photos | Videos |
|---|---|---|
| Files | JPEG and HEIC | MP4, MOV, M4V and 3GP, over 1 MB |
| Size | 1, **2** or 4 megapixels | Same size, **1080p** or 720p |
| Quality | 60, 70, **80** or 90% | Best quality, **balanced** or smaller file |
| Result | JPEG | The same name and kind of file |
| Kept | Date, place, camera and other metadata | Date, place and camera |
| Not kept | HDR, and the video inside a motion photo | See the details below |

**Bold** is the default. Other files, such as PNG pictures and AVI videos, are not changed.

For example, a 5-second 4K HDR video from an iPhone 17 Pro Max went from 23.5 MB to 6.3 MB at the same size and balanced quality, and to 3.2 MB at 1080p.

<details>
<summary>Video encoding details</summary>

| Setting | What the app uses |
|---|---|
| Video format | H.265 stays H.265, with its HDR. Everything else is H.264. |
| Encoder | x265 or x264, at the medium preset |
| Frame rate and colors | Same as the original |
| Sound | AAC, 128 kbps in stereo or 80 kbps in mono. Copied if it's AAC at about that rate or lower already. |
| Not kept | Dolby Vision's extra data (the video stays HDR), a second sound track such as an iPhone's spatial sound, and an iPhone's notes about each moment |

The quality number (CRF) depends on the size of the new video, because each pixel of a larger one matters less. Lower means better quality and a larger file.

| New video | Best quality | Balanced | Smaller file |
|---|---|---|---|
| H.265, 4K | 26 | 29 | 32 |
| H.265, 1080p | 24 | 27 | 30 |
| H.265, 720p | 23 | 26 | 29 |
| H.265, below 720p | 22 | 25 | 28 |
| H.264, 4K | 25 | 28 | 31 |
| H.264, 1080p | 22 | 25 | 28 |
| H.264, 720p | 21 | 24 | 27 |
| H.264, below 720p | 20 | 23 | 26 |

</details>

## Reporting a problem

In the app, open **Help** and click **Save problem report**, then attach the file to a GitHub issue. It contains the app's version, recent log entries, and counts and sizes of emails and files. The app removes email addresses, file names and quoted text from the log entries, but read the file before you attach it, because issues are public.

## Development

The backend is Python (FastAPI, SQLite) in `backend/`, and the interface is React and TypeScript in `frontend/`.

- [CLAUDE.md](CLAUDE.md): the project's rules, including those about Google's limits and real mailboxes. Read it first.
- [Architecture](docs/architecture.md): how the app is built, and why.
- [Feature list](docs/feature-list.md) and [roadmap](docs/roadmap.md).

```sh
cd backend
uv run pytest        # never contacts Google
uv run ruff check .
uv run report        # counts and sizes from the local data, with no names, addresses or subjects
```

```sh
cd frontend
fnm use
npm ci
npm test
npm run lint
```

## License

[MIT](LICENSE)
