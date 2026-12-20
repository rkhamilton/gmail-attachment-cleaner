# Gmail Attachment Cleaner

Free up Google storage by removing or shrinking old email attachments, while keeping the emails themselves.

> **Status: in development.** The app isn't ready to use yet. The Google setup steps below have been tried and work, and the rest will be filled in as the app is built.

## What it will do

- Show your emails that have attachments, biggest first, with previews of the photos, videos and files.
- Let you choose what to do with each one: keep it, remove the attachments, or make the pictures smaller.
- Keep each email's text, date, sender, labels and place in its conversation.
- Save the attachments to your computer first, and move the original emails to Trash so you can undo.

It runs on your own computer (Mac or Windows). Your email goes only between your computer and Google.

## Setup

### 1. Connect the app to your Gmail

The app needs its own key to your Gmail, called an OAuth client. You create it once, it's free, and it works only for your account.

1. In your web browser, sign in to Google with **the Gmail account you want to clean up**. If you have several accounts, check the picture in the top right corner, because the key works only for the account that creates it.
2. Open [Google's personal setup page](https://console.cloud.google.com/auth/overview/personal).
3. For the application type, choose **Desktop app**. Accept the terms and click **Continue**.
4. Click **Download JSON** and keep the file somewhere you can find it. Google shows this only once. Keep it private.
5. Open the [Gmail API page](https://console.cloud.google.com/apis/library/gmail.googleapis.com). Check that the project named at the top is the one you just created, then click **Enable**. Without this step, signing in seems to work but the app can't read your email.

### 2. Install and start the app

Not available yet.

### 3. Sign in

Not available yet.

## For AI assistants

To work on the code, read [CLAUDE.md](CLAUDE.md) and the [roadmap](docs/roadmap.md).
