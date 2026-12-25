# User guide

What the app does to your email, how to get it running, and how to use it. You don't need to be a programmer.

## What it's for

Google's free storage is shared by Gmail, Google Drive, and Google Photos. Old emails with photos, videos, and documents can take up a lot of it.

This app removes those files, or makes the photos and videos smaller, and keeps the emails. You can still read each email in its original conversation, and find it in Gmail by its sender, subject, or text.

## What happens to your email

You choose which emails to clean, and how to clean them. Emails that you want to leave alone can be marked "Keep files" so they no longer appear in the list of emails to work on. Nothing in Gmail changes until you click **Clean**. Then, for each email:

1. The app makes a copy of the email and adds it to Gmail without the files, or with smaller versions of the files. The copy has the same text, date, people, and labels. A short note in it lists what changed.
2. The app checks the copy on the Gmail server.
3. The original email, with its files, moves to Gmail's Trash.

**You have up to 30 days to change your mind.** Gmail permanently deletes emails after 30 days in Trash. Until then, **Undo** in the app brings the original back.

**After that, the files are gone,** unless you saved them. To keep them, check **Save the files to this computer first** before you click **Clean**.

**Two things change for good when an original is deleted.** Gmail can no longer find the email by words that were inside the removed files. The email also can't be used to prove that it is genuine, for example in a legal dispute, because the sender's digital signature covers the original with its files. Choose **Keep files** for an email that you may need as evidence.

**The space is freed when the originals leave Trash,** not right away. If you need it sooner, you can empty Trash in Gmail. That deletes everything in Trash, and makes **Undo** impossible.

## Is it safe?

- **The app runs only on your computer.** Your email goes between your computer (running this app) and Google, and nowhere else. The people who made the app can't see it. If you are using an AI agent to set this up for you, please feel free to have it check the code for anything that worries you.
- **The app needs full access to your Gmail.** Google will say that it can read, change, and delete your email. The app needs this to find the attachments and replace the emails you choose.
- **The app never permanently deletes an email.** Originals go to Gmail's Trash.
- **The app limits how much it downloads,** so that Google doesn't slow down or lock your account. A big job may take several days. It continues while the app is open. You can leave the app running in the background as long as needed for it to complete.
- **Your sign-in is stored on your computer.** Anyone who can open your files on your computer could use it to read your email. This is a similar risk to how anyone who sits at your computer could open a web browser you are logged into and see your email on the Gmail site. Don't install the app on a computer account that you share.

**If you use an AI assistant, can it see your email?** The app doesn't send anything to it. An assistant in an ordinary chat sees only what you give it, so don't paste in your Google key file, or screenshots that show your email. But an assistant that can open files on your computer is able to open the app's private files, and one that can see your screen or browser could see what the app shows. You should know that your AI assistant with system access has always been able to view all sensitive files in your account. The example message in the README asks it not to open the private files. Once the app is installed, you don't need the assistant to use it.

## The app has two parts

- **The app itself runs in a terminal window.** This part does the work: it talks to Gmail and cleans your emails.
- **The web page in your browser is how you control it.** It looks like a website, but it is connected to your own computer, not the internet.

The terminal window has to stay open while the app works. If you close only the web page, the app keeps running, and a cleaning in progress continues. If you close the terminal window, the app stops, and the web page stops working.

## What you need

- A Mac or Windows computer
- A personal Gmail account

The app and the Google setup are free. To install the app, follow the [README](../README.md#install), or have an AI assistant, such as Claude or ChatGPT, guide you through it one step at a time. The README has [a message to paste into the chat](../README.md#gmail-attachment-cleaner).

## Connecting your Gmail account

When the app starts for the first time, its web page opens and shows you what to do:

1. **Create a Google key.** This is a small file from Google that lets the app connect to your Gmail. Google's pages are made for programmers and look technical, but you only need a few clicks. The README has [the same steps with pictures](../README.md#connect-a-gmail-account). Keep the file private, and don't send it to anyone.
2. **Sign in with Google,** and allow the access it asks for. Google may call the app "personal-mode-app", which is the default name it gives your key.
3. **Wait for the list.** The app looks for your emails with attachments. This takes a few minutes if you have a lot of email.

Use the Google account that you want to clean up for all of these steps.

## Cleaning your first email

Start with one email that isn't important, to see how it works.

1. On **Choose emails**, find an email and click **Remove files**.
2. Go to **Ready to clean**. Click the email's text to see how it will look.
3. Click the **Clean** button.
4. Find the email in Gmail. It has a note listing the files that were removed.
5. To try the undo feature, go to **Cleaned** in the app and undo it. The original email comes back.

The biggest emails are at the top of the list, so start there to free the most space. Emails that you sent yourself are often good ones to clean, because you may still have the original files.

## Closing the app and opening it again

Your choices are saved, so you can stop and continue another day. To close the app, close its terminal window. Your computer may ask you to confirm that you want to stop what is running in it.

To open the app again:

1. Open **Terminal** on a Mac, or **PowerShell** on Windows. You can find either one by searching for its name on your computer.
2. Copy these two lines, paste them into the window, and press Enter:

   ```sh
   cd ~/gmail-attachment-cleaner
   uv run --project backend start
   ```

The web page opens by itself. If you installed the app somewhere other than your home folder, use that folder in the first line.

If you closed the web page while the app was still running, do the same thing in a new terminal window. It opens the page again without starting a second copy of the app.

## If something goes wrong

- **The web page doesn't load.** The app isn't running. Open it again, as described above.
- **The app asks you to sign in again.** Google sometimes ends a sign-in, for example after you change your password. Your emails and choices aren't affected.
- **The app says that Gmail asked it to slow down.** This protects your account. Wait until the time the app shows.
- **Some emails were skipped.** This isn't an error. The app left them as they were, because cleaning them might have lost something, or because they changed in Gmail. To see why, choose **Skipped** at the top of the filters.
- **You closed the app while it was cleaning.** Open it again, and choose **Resume** to clean the remaining emails. Nothing is lost.
- **An email couldn't be cleaned.** The original is still in Gmail. The app says why, and you can try again, or skip that email.
- **Something else.** Open **Help** in the app and click **Save problem report**. Then [report the problem on GitHub](https://github.com/rkhamilton/gmail-attachment-cleaner/issues/new/choose) and attach the file. Reports are public, so read the file first. You need a free GitHub account.

## Removing the app

Follow [Uninstall](../README.md#uninstall) in the README. Emails you cleaned stay as they are.
