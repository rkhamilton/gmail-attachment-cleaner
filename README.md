# Gmail Attachment Cleaner

Free up Google storage by removing or shrinking old email attachments, while keeping the emails themselves.

> **Status: in development.** The app isn't ready for everyday use yet. It can find your emails with attachments, remove the files from the ones you choose or make their photos and videos smaller, save the files to your computer first, and undo it all for 30 days. All of this has been tried only on a test Gmail account. Using several accounts hasn't been tried with real ones yet. The Google setup steps below have been tried and work. The install steps have been tried only on a Mac.

## What it will do

- Show your emails that have attachments, biggest first, with previews of the photos, videos and files.
- Let you choose what to do with each one: keep it, remove the attachments, or make the pictures smaller.
- Keep each email's text, date, sender, labels and place in its conversation.
- Move the original emails to Trash so you can undo.

It runs on your own computer (Mac or Windows). Your email goes only between your computer and Google.

## Setup

### 1. Connect the app to your Gmail

The app needs its own key to your Gmail, called an OAuth client. You create it once, it's free, and it works only for your account.

1. In your web browser, sign in to Google with **the Gmail account you want to clean up**. If you have several accounts, check the picture in the top right corner, because the key works only for the account that creates it.
2. Open [Google's personal setup page](https://console.cloud.google.com/auth/overview/personal).
3. For the application type, choose **Desktop app**. Accept the terms and click **Continue**.
4. Click **Download JSON** and keep the file somewhere you can find it. Google shows this only once. Keep it private.
5. Open the [Gmail API page](https://console.cloud.google.com/apis/library/gmail.googleapis.com). Check that the project named at the top is the one you just created, then click **Enable**. Without this step, signing in seems to work but the app can't read your email.
6. Optional: give the app a clearer name. When you sign in, Google says that "personal-mode-app" wants access to your account, because that is the name it gave your project. To change it, open the [Branding page](https://console.cloud.google.com/auth/branding), set **App name** to something you'll recognize, such as `attachment-cleaner-app`, and save.

### 2. Install and start the app

The app needs three free tools: **git** (to download the app), **uv** and **fnm** (to set up what the app runs on). Type these commands in Terminal on a Mac, or PowerShell on Windows.

1. Install the tools, skipping any you already have:

   | Tool | Mac | Windows |
   |---|---|---|
   | git | `xcode-select --install` | `winget install --id Git.Git -e` |
   | uv | `curl -LsSf https://astral.sh/uv/install.sh \| sh` | `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 \| iex"` |
   | fnm | `curl -fsSL https://fnm.vercel.app/install \| bash` | `winget install Schniz.fnm` |

   Then close the window and open a new one, so it finds the new tools.
2. Download the app: `git clone` followed by this repository's address. This makes a folder called `gmail-attachment-cleaner`.
3. Go into that folder (`cd gmail-attachment-cleaner`) and start the app:

   ```
   uv run --project backend start
   ```

   The first time takes a few minutes while it sets itself up. Then the app opens in your web browser.
4. Keep the window open while you use the app. To stop the app, press Ctrl+C in that window. To start it again later, run the same command in the same folder. If the app is already running, the command just opens it in the browser again.

### 3. Sign in

The app's setup page walks you through this:

1. **Add your Google key:** click **Choose file** and pick the file you downloaded in part 1. Its name starts with `client_secret`.
2. **Sign in to Google:** click **Sign in with Google** and sign in with the Gmail account you want to clean up. Google asks to let the app read, change and delete your email. Allow all of it: the app needs this to clean up attachments, and it changes nothing until you choose to.
3. The app then finds your emails with attachments. This takes a few minutes for a large mailbox. If you close the app before it finishes, it resumes the next time you open it.

If Google signs the app out later, the app asks you to sign in again. Nothing is lost.

### Adding another account

Click your account in the top right corner, then **Add another account**. Each account needs its own key, so follow part 1 again, signed in to Google with the other account. The app keeps each account's emails, choices and history separate. To switch between accounts, use the same menu.

## Google's limits

Google limits how much email any app can download or upload in a day, and slows down or briefly locks an account that goes over. The published numbers are on Google's [Gmail bandwidth limits](https://knowledge.workspace.google.com/admin/gmail/gmail-bandwidth-limits) page, which is written for paid Workspace accounts; we haven't found any for personal ones. The app stays well below them, and waits if Google asks it to. Removing attachments doesn't download them, so it uses very little. Making photos and videos smaller, or saving files to your computer first, does download them. The app downloads up to 1.5 GB a day for this, and resumes the next day if there is more. If you want a copy of all your email, [Google Takeout](https://takeout.google.com/) is a better way.

## Making photos and videos smaller

You choose the size and quality each time you press Downsize, for the emails you selected. The app never enlarges anything, and leaves a file as it is unless the new one is at least 20% smaller. Making a file smaller always loses some detail, so save the originals to your computer first if you may want them later.

**Photos** (JPEG and HEIC) become JPEGs of 1, **2** or 4 megapixels, at 60, 70, **80** or 90% quality. The date, place, camera and other information about the photo is kept. HDR, and the video inside a motion photo, are not.

**Videos** (MP4, MOV, M4V and 3GP, over 1 MB) keep their name and kind of file. Others, such as AVI and WMV, are left as they are. Each can take a few minutes. You choose:

- **Size:** same size, **1080p** or 720p.
- **Quality:** best quality, **balanced** or smaller file.

The rest is chosen for you:

| Setting | What the app uses |
|---|---|
| Video format | H.265 stays H.265, with its HDR. Everything else is H.264. |
| Encoder | x265 or x264, at the medium preset |
| Frame rate and colors | Same as the original |
| Sound | AAC, 128 kbps in stereo or 80 kbps in mono. Copied if it's AAC at about that rate or lower already. |
| Date, place and camera | Kept |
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

For example, a 5-second 4K HDR video from an iPhone 17 Pro Max went from 23.5 MB to 6.3 MB at the same size and balanced quality, and to 3.2 MB at 1080p.

## What the app keeps on your computer

The app keeps a list of your emails with attachments, small pictures of your photos, and a record of what it cleaned and how much it downloaded. The record helps to improve the app. All of it stays on your computer, and nobody else gets it unless you choose to share it.

For developers: `uv run --project backend report` prints counts and sizes from that record, with no names, addresses, subjects or file names.

## For AI assistants

To help someone set up the app, follow the steps above one at a time, and tell them exactly what to click. The app keeps its data and a log file (`logs/app.log`) in the system's app-data folder: on a Mac, `~/Library/Application Support/Gmail Attachment Cleaner`.

To work on the code, read [CLAUDE.md](CLAUDE.md) and the [roadmap](docs/roadmap.md).
