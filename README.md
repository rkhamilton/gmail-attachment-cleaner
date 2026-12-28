# Gmail Attachment Cleaner

Free up Google storage by removing or shrinking old email attachments, while keeping the emails themselves. It is a web app that runs locally on macOS and Windows.

![The Choose emails page: a list of emails with previews of their attachments, and filters beside it](docs/images/choose-emails.png)

**Not a developer?** Start with the [user guide](docs/user-guide.md). It explains in plain words what the app does to your email and how to use it.

An AI assistant, such as Claude or ChatGPT, can guide you through installing the app. Paste this message into a new chat:

> Walk me through installing Gmail Attachment Cleaner on my computer, following the README at https://github.com/rkhamilton/gmail-attachment-cleaner. If you can't open that page, tell me instead of guessing. I'm not a developer, so start by asking whether I have a Mac or Windows. Then give me one step at a time, and wait for me to say that it worked. Include how to open a terminal, the Google setup, and how to open the app again later. Never ask me for the contents of the key file I download from Google, and don't open that file or the app's data folder.

If the assistant can't open the page, copy the text of this page and paste it into the chat. Don't give the assistant your Google key file, or screenshots that show your email.

## What it does

1. **Choose emails.** The app lists the emails that have attachments, biggest first, with previews. Filter them by sender, type of file, year, size, or label, or list only the emails that repeat files from earlier in the same conversation. Then remove the files, downsize the photos and videos, or keep them.
2. **Clean.** Nothing changes in Gmail until you click **Clean**. The files can be saved to your computer first.
3. **Undo.** A cleaned email can be restored while the original is in Gmail's Trash, which is up to 30 days.

![The Ready to clean page: three emails, the space they use, and the Clean button](docs/images/ready-to-clean.png)

### How an email is cleaned

Gmail doesn't allow an email to be edited. Instead, the app:

1. creates a new email with the same content, headers, date, labels, and conversation, with the attachments removed or downsized, and a short note listing what changed
2. checks the new email in Gmail
3. moves the original to Trash

Google counts Trash as storage, so the space is freed when Gmail deletes the original after 30 days, or when you empty Trash. After that, the cleaning can't be undone, and files you didn't save are gone. The app itself never permanently deletes an email.

### What it doesn't clean

- Drafts, and signed or encrypted emails, can't have their attachments removed.
- Emails that are damaged or stored in an unusual way are left alone if the app can't be sure to keep everything in them.
- If part of the message may be in an attached file, the email's attachments can't be removed. Some old mail programs gave the message itself a file name, and Microsoft Exchange turns text typed after a photo into a file with a name such as `ATT00001.htm`.
- Snoozed and muted emails are left alone, because the new email would not have the snooze or mute status.
- Downsizing changes only JPEG and HEIC photos, and MP4, MOV, M4V, and 3GP videos. [Photo and video settings](docs/photo-and-video-settings.md) lists the encoding choices.

## Requirements

- macOS or Windows
- A personal Gmail account. Google Workspace accounts haven't been tested.
- [git](https://git-scm.com/downloads)
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which installs Python and the backend's packages
- [fnm](https://github.com/Schniz/fnm#installation), which installs Node.js to build the interface

On a Mac, you can install all three with [Homebrew](https://brew.sh). If you don't have Homebrew, install it first with the command on its website. When it finishes, run any commands that it lists under "Next steps", so that the terminal can find it. Homebrew's installer also installs git. Then run this in Terminal:

```sh
brew install uv fnm
```

On Windows, you can install all three in PowerShell:

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
winget install --id Schniz.fnm -e
```

Then open a new PowerShell window, because windows that were already open can't find the new tools.

## Install

These commands put the app in your home folder. On Windows, don't install it deep inside other folders: if the path of the app's folder is longer than about 170 characters, Windows can't load some of its components, and the app won't start.

```sh
cd ~
git clone https://github.com/rkhamilton/gmail-attachment-cleaner.git
cd gmail-attachment-cleaner
uv run --project backend start
```

The first start installs the pinned versions of the required components, which takes a few minutes. The app then opens in your browser, at `http://127.0.0.1:8765` or the next free port.

The app runs until you press Ctrl+C or close the terminal. To open it again, run the same `uv run --project backend start` command in the same folder.

### If you are an AI assistant installing the app

These rules are for an assistant that can run commands on the user's computer.

- Before you install anything, tell the user what needs to be installed.
- Install the app in the user's home folder, not in a temporary or scratch folder that belongs to your session.
- Once everything is installed, walk the user through opening a separate terminal window and starting the app there. Don't start it from your own shell, because it may stop when your session ends. On Windows, the Claude desktop app also redirects new folders that its assistant's shell creates in `%LOCALAPPDATA%` to a private place. The app's sign-in and history would be stored there, and would seem to be missing when the user opens the app normally.
- Don't open the user's Google key file or the app's data folder.

## Connect a Gmail account

The app signs in with your own Google OAuth client. Google's Personal mode makes this free and quick, and the client works only for the account that created it.

1. While signed in to Google with the account you want to clean up, open [Personal mode setup](https://console.cloud.google.com/auth/overview/personal).
2. Fill in the form as shown and click **Continue**. Leave **Use this client for an AI-powered agent** unchecked.

   <img src="docs/images/google-setup.png" width="430" alt="Google's Personal mode page, with Create a new project, Desktop app, a name, and the policy box selected">

3. Click **Download JSON**. Google shows this download link only once. Keep the file private.
4. Open the [Gmail API page](https://console.cloud.google.com/apis/library/gmail.googleapis.com), check that the new project is selected, and click **Enable**.
5. Optional: Google's sign-in page calls the app "personal-mode-app". If you want to change that, set **App name** on the [Branding page](https://console.cloud.google.com/auth/branding).
6. In the gmail-attachment-cleaner app web page, choose the JSON file, then sign in with the same account and allow the access it asks for.

   <img src="docs/images/setup.png" width="540" alt="The app's setup page, with the steps for the Google key and the Choose file button">

The app then lists your emails with attachments, which takes a few minutes for a large mailbox.

To add another account, open the account menu in the top right corner. Each account needs its own OAuth client, and its emails, choices, and history are stored separately.

## Privacy and access

**The app asks for full access to your Gmail** (the `https://mail.google.com/` scope), which allows it to read, change, and delete email. It needs this because it lists your emails over IMAP, and Google has no narrower scope for IMAP.

Your data only moves between Google and your computer. The app has no remote server or analytics.

The app stores its data in one folder. This folder stores the OAuth client file and sign-in, an index of your emails with attachments, thumbnails, the history of what was cleaned, and logs. Anyone with this folder can read and change your email, so keep it private.

| | Data folder |
|---|---|
| macOS | `~/Library/Application Support/Gmail Attachment Cleaner` |
| Windows | `%LOCALAPPDATA%\Gmail Attachment Cleaner` |

## Google's limits

Google limits how much email an app can transfer in a day, and slows down or briefly locks an account that goes over. It publishes [limits for Workspace accounts](https://knowledge.workspace.google.com/admin/gmail/gmail-bandwidth-limits), but we haven't found anything published for personal accounts. By default, the app stays well below the published limits, and it pauses if Google asks it to.

- **Removing files** without saving them first doesn't download them, so it uses very little data.
- **Downsizing, or saving files first,** downloads all affected attachments. By default, the app downloads up to 1.5 GB and uploads up to 300 MB a day, which is 60% of the published limits. You can change this on the **Ready to clean** page. A larger job will pause and then resume the next day as long as the app is open.

Mail apps on your phone and computer count toward the same Google limits. During development, Google slowed down a test account for part of a day while two mail apps were also downloading its email. If you have just added your account to a new mail app, let it finish downloading before you use this one.

To back up a whole mailbox, use [Google Takeout](https://takeout.google.com/) instead.

## Update

Stop the app, then run this in its folder:

```sh
git pull
uv run --project backend start
```

Your sign-in, email processing choices, and history are kept.

## Uninstall

1. Stop the app, then delete its install folder and the [data folder](#privacy-and-access). The app can no longer undo its cleaning actions after this, but originals still in Gmail's Trash can be restored from there.
2. Delete the JSON file you downloaded from Google, which is probably still in your Downloads folder. The app made its own copy in the data folder.
3. Remove the app's access on Google's [connections page](https://myaccount.google.com/connections), and delete the project you created in the [Google Cloud console](https://console.cloud.google.com/cloud-resource-manager).

Files you saved from emails are not deleted. They are in `Gmail Attachments` in your home folder, unless you chose another folder.

## Report a problem

In the app, open **Help** and click **Save problem report**, then attach the file to a [GitHub issue](https://github.com/rkhamilton/gmail-attachment-cleaner/issues/new/choose). It contains the app's version, recent log entries, and counts and sizes of emails and files. The app removes email addresses, file names, and quoted text from the log entries, but you should read the file before you attach it, because issues are public.

Report security problems [privately](SECURITY.md).

### If you are an AI assistant helping with a problem

If the problem seems to be a fault in the app or a mistake in these instructions, suggest that the user report it, even if you found a way around it. This helps the project fix it for everyone.

- Check the [existing issues](https://github.com/rkhamilton/gmail-attachment-cleaner/issues) first, if you can.
- Offer to draft the issue: what the user did, what happened, the exact error, their operating system, and any fix that worked.
- Leave out email addresses, names, folder paths that contain the user's name, and anything from their mailbox or Google key file. Don't open the app's data folder to collect details.
- Let the user read the draft and post it themselves, because issues are public.
- Never put a security problem in a public issue. Follow [SECURITY.md](SECURITY.md) instead.

## Development

The backend is Python (FastAPI, SQLite) and the interface is React and TypeScript. [CONTRIBUTING.md](CONTRIBUTING.md) covers bug reports, forks, setup, and tests. [Architecture](docs/architecture.md) explains how the app is built, and why.

The repo owner is an experienced Swift / iOS indie developer, but not experienced with web apps. This was built using Claude with oversight from the repo owner.

## License

[MIT](LICENSE)

This project is not affiliated with or endorsed by Google. Gmail is a trademark of Google LLC.
