# Gmail Attachment Cleaner

Free up Google storage by removing or shrinking old email attachments, while keeping the emails themselves. The app runs on your own Mac or Windows computer.

![The Ready to clean page, listing three emails, the space they use, and the Clean button](docs/images/ready-to-clean.png)

> **Status: in development.** The app isn't ready for everyday use yet. The features below work, but have been tried only on a test Gmail account, and only on a Mac. Using several accounts hasn't been tried with real accounts yet.

**Contents:** [What it does](#what-it-does) · [Setup](#setup) · [Updating and removing the app](#updating-and-removing-the-app) · [Privacy](#privacy) · [Google's limits](#googles-limits) · [Photo and video settings](#photo-and-video-settings) · [For AI assistants](#for-ai-assistants) · [For developers](#for-developers)

## What it does

1. **Choose emails.** The app lists your emails that have attachments, biggest first, with previews. For each one, or for many at once, you choose to remove the files, downsize the photos and videos, or keep the files.
2. **Clean them.** Nothing changes in Gmail until you click **Clean**. The app then replaces each original email with a cleaned copy that has the same text, date, sender, labels and place in its conversation. A short note in the copy lists what changed. You can save the files to your computer first.
3. **Undo, if you need to.** The originals go to Gmail's Trash. You can undo while they are there, which is up to 30 days.

**When the space is freed:** Google counts emails in Trash as storage, so the space is freed when Gmail deletes the originals after 30 days, or sooner if you empty Trash in Gmail. After that, you can't undo, and files you didn't save are permanently deleted. The app itself never permanently deletes an email.

## Setup

You need a Mac or Windows computer and a Gmail account. You can follow these steps yourself, or ask an AI assistant that can run commands on your computer, such as Claude Code, to "set this up and run it for me" and give it this page.

### 1. Create your Google key

The app needs its own key to your Gmail, called an OAuth client. You create it once, it's free, and it works only for the account that creates it.

1. In your web browser, sign in to Google with **the Gmail account you want to clean up**. If you have several accounts, check the picture in the top right corner.
2. Open [Google's personal setup page](https://console.cloud.google.com/auth/overview/personal).
3. Fill in the page as shown here, then click **Continue**:
   - **Select Project:** keep **Create a new project**.
   - **Application type:** choose **Desktop app**.
   - **Name:** anything you'll recognize, such as `attachment-cleaner-app`.
   - **Use this client for an AI-powered agent:** leave this unchecked.
   - **I agree to the Google API Services: User Data Policy:** check this.

   <img src="docs/images/google-setup.png" width="430" alt="Google's Personal mode onboarding page, with Create a new project, Desktop app, a name, and the policy box selected">

4. When Google shows **OAuth client created**, click **Download JSON** and keep the file somewhere you can find it. Google shows this only once. Keep the file private, and don't share a picture of this page, because it shows the client secret.
5. Open the [Gmail API page](https://console.cloud.google.com/apis/library/gmail.googleapis.com). Check that the project named at the top is the one you just created, then click **Enable**. Without this step, the app can't read your email.
6. Optional: change the name Google shows when you sign in, which is "personal-mode-app" whatever you entered in step 3. To change it, open the [Branding page](https://console.cloud.google.com/auth/branding), set **App name** to something you'll recognize, such as `attachment-cleaner-app`, and save.

### 2. Install and start the app

Type the commands in Terminal on a Mac, or PowerShell on Windows.

1. Install these three free tools, skipping any you already have. **git** downloads the app. **uv** and **fnm** install what it runs on.

   On a Mac:

   ```sh
   xcode-select --install
   curl -LsSf https://astral.sh/uv/install.sh | sh
   curl -fsSL https://fnm.vercel.app/install | bash -s -- --force-no-brew
   ```

   The first command installs git. It opens a window: click **Install** and wait until it finishes before you run the other two.

   On Windows:

   ```powershell
   winget install --id Git.Git -e
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   winget install --id Schniz.fnm -e
   ```

2. Close the window and open a new one, so that it finds the new tools.
3. Download the app. On this repository's GitHub page, click **Code** and copy the HTTPS address, then use it here in place of `ADDRESS`:

   ```sh
   git clone ADDRESS gmail-attachment-cleaner
   cd gmail-attachment-cleaner
   ```

4. Start the app:

   ```sh
   uv run --project backend start
   ```

   The first time takes a few minutes. Then the app opens in your web browser.

Keep the window open while you use the app. To stop the app, press Ctrl+C in that window. To start it again, open a new window, go to the same folder with `cd gmail-attachment-cleaner`, and run the start command.

### 3. Sign in

The app's setup page shows these steps:

1. **Add your Google key:** click **Choose file** and pick the file you downloaded in part 1. Its name starts with `client_secret`.
2. **Sign in to Google:** click **Sign in with Google** and use the same Gmail account. Google asks to let the app read, change and delete your email. Allow all of it. The app needs this to replace emails with cleaned copies.
3. The app then finds your emails with attachments. This takes a few minutes for a large mailbox. If you close the app before it finishes, it resumes the next time you open it.

For your first time, clean a few emails, look at them in Gmail, and try **Undo** on the Cleaned page.

### Adding another account

Click your account in the top right corner, then **Add another account**. Each account needs its own key, so follow part 1 again, signed in to Google with the other account. The app keeps each account's emails, choices and history separate.

### If something goes wrong

| Problem | What to do |
|---|---|
| `git`, `uv` or `fnm` is "not found" or "not recognized" | Open a new window and try again. If that doesn't help, install that tool again. |
| The app says the Gmail API isn't enabled | Do step 5 of part 1, wait a few minutes, then try again in the app. |
| You closed the browser page | Run the start command again in a new window. It opens the running app. |
| The app asks you to sign in again | Sign in with the same account. Your choices and history are kept. |
| Anything else | Look at the end of the log file, `logs/app.log`, in the app's [data folder](#privacy). |

## Updating and removing the app

**To update:** stop the app, run `git pull` in its folder, then start it again.

**To remove it:** stop the app, then delete its folder and its [data folder](#privacy). Deleting the data folder also deletes the app's history, so you can no longer undo in the app. To cancel its access to your Gmail, remove it from [your Google Account's connections](https://myaccount.google.com/connections). Files you saved are in `Gmail Attachments` in your home folder, unless you chose another one, and are not deleted.

## Privacy

Your email goes only between your computer and Google. The app has no server of its own and sends nothing to its developers.

It keeps these in a data folder on your computer: your Google key and sign-in, a list of your emails with attachments, small pictures of your photos, and a record of what it cleaned and how much it downloaded.

| | Data folder |
|---|---|
| Mac | `~/Library/Application Support/Gmail Attachment Cleaner` |
| Windows | `%LOCALAPPDATA%\Gmail Attachment Cleaner` |

Keep this folder private. Anyone who has the key and sign-in from it can read and change your email.

## Google's limits

Google limits how much email any app can download or upload in a day, and slows down or briefly locks an account that goes over. Google publishes [limits for paid Workspace accounts](https://knowledge.workspace.google.com/admin/gmail/gmail-bandwidth-limits). We haven't found any for personal accounts. The app stays well below the published ones, and waits if Google asks it to.

- **Removing files** without saving them doesn't download them, so it uses very little.
- **Downsizing, or saving files first,** does download them. The app downloads up to 1.5 GB a day and uploads up to 250 MB a day. If there is more, it resumes when the limit allows, while the app is open.

If you want a copy of all your email, use [Google Takeout](https://takeout.google.com/) instead.

## Photo and video settings

You choose the size and quality each time you click **Downsize**. The app never enlarges anything, and leaves a file as it is unless the new one is at least 20% smaller. Downsizing always loses some detail, so save the originals first if you may want them later.

| | Photos | Videos |
|---|---|---|
| Files | JPEG and HEIC | MP4, MOV, M4V and 3GP, over 1 MB |
| Size | 1, **2** or 4 megapixels | Same size, **1080p** or 720p |
| Quality | 60, 70, **80** or 90% | Best quality, **balanced** or smaller file |
| Result | JPEG | The same name and kind of file |
| Kept | Date, place, camera and other information | Date, place and camera |
| Not kept | HDR, and the video inside a motion photo | See the details below |

**Bold** is what the app offers the first time. Other files, such as PNG pictures and AVI videos, are left as they are. Each video can take a few minutes.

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

## For AI assistants

This section is for helping someone install and use the app. To change its code, go to [For developers](#for-developers).

**Division of work.** You can check and install the tools, download the app and start it. The person does everything in the browser: creating the key, signing in to Google, choosing emails and clicking **Clean**. Give them one step at a time and say exactly what to click.

**Commands**

- Check the tools first with `git --version`, `uv --version` and `fnm --version`, and install only what is missing. After installing, use a new shell, or the tools won't be found.
- On a Mac, `xcode-select --install` opens a window that the person must answer. Wait for it to finish.
- Don't install Python, Node or any libraries yourself. The start command installs the right versions.
- Run `uv run --project backend start` from the repository's folder. It keeps running until the app is stopped, so run it in the background. The first start takes a few minutes.
- It has started when it prints `Gmail Attachment Cleaner is running at http://127.0.0.1:8765`. The port is different if 8765 is taken. It opens the browser itself, already connected. If the page doesn't open, run the same command again: it opens the running app.
- For problems, read `logs/app.log` in the [data folder](#privacy).

**Rules**

- Don't open, print, copy or upload the `client_secret` file, or `key.json` and `sign-in.json` in the data folder. They give access to the person's email.
- Don't click **Clean** or empty Gmail's Trash for the person. Make sure they know that files they don't save are permanently deleted once the originals leave Trash.
- Don't edit or delete anything in the data folder unless the person asks to remove the app. It holds the history that undo needs.

## For developers

Python (FastAPI, SQLite) in `backend/`, and React with TypeScript in `frontend/`. uv and fnm install the pinned versions.

- [CLAUDE.md](CLAUDE.md): the rules for working on this project, for people and AI agents. Read it first, especially the rules about Google's limits and real mailboxes.
- [Architecture](docs/architecture.md): how the app is built, and why.
- [Feature list](docs/feature-list.md) and [roadmap](docs/roadmap.md): what the app does and what is next.

```sh
uv run --project backend report    # counts and sizes from the app's record, with no names, addresses or subjects
cd backend && uv run pytest        # backend tests, which never contact Google
```

For the interface, run `fnm use` in `frontend/`, then `npm ci`, `npm test` and `npm run lint`.

## License

[MIT](LICENSE)
