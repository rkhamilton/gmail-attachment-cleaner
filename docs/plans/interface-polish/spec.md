# Interface polish

## Status

Agreed on 2026-12-21, not started.

The design is in [mockup.html](mockup.html): open it in a browser and use the dark strip at the top to switch screens. Screens 1 to 7 are the design. Screen 8 is the sidebar layout that wasn't chosen. Its pictures are drawn stand-ins and its numbers are made up. Where the mockup and this page differ, this page wins.

It came from a designer who reviewed the app without being told how it works. This page replaces the layout and names in the specs of stages 2 to 4. What the app does to Gmail doesn't change.

## What was wrong

- One job had four names: Remove, Remove attachments, Run queue and Clean.
- Pages and filters shared the sidebar, and it wasn't clear which page was open or how to get back.
- Messages stacked up in strips and pushed the page down. A run with failures looked like a success.
- After a run, History led with "0 bytes".
- Clearing out one sender left an empty list that looked broken, even on the next visit.
- The warning that attachments aren't saved came after everything was marked.
- Only three emails fit on a laptop screen.

## The design

**Three steps across the top:** Choose emails, Ready to clean, Cleaned. They replace Review, Queue and History. The sidebar holds only filters and appears only on Choose emails.

**One name for the job:** "Remove files" on emails, "Clean" for doing it. In the preview the button says how many files it covers, such as "Remove all 5 files", because it always applies to the whole email.

**Three kinds of message, none of which moves the page:**

| Kind | Where |
|---|---|
| A run or an undo in progress | A card in the bottom right corner on every page, with progress, time left and Stop. It can be made small, with Stop still showing. It says when the run is waiting, offline or stopping. When the run ends it becomes the result, and stays until dismissed. On Ready to clean, progress shows in the page instead, so there is only one Stop. |
| A quick confirmation, with Undo | Bottom left. It leaves by itself. |
| Something that needs the person, or a limit | One slim banner under the header. This is the only one that takes up space. |

A result with failures is amber and leads with the number that failed.

**Storage is always described one way:** still in your email, waiting in Trash, freed. Cleaned leads with what is on its way back and when. A run's date is 30 days after it was cleaned. With more than two dates, show the next one and the last one.

**Trash is explained with the same two panels** in the confirmation and on Cleaned: "The email stays in its conversation" and "The original waits in Gmail's Trash".

**The confirmation** keeps stopping and getting the space back as separate points:

> - You can undo this for 30 days, from the Cleaned page.
> - **The files aren't saved to this computer.** After 30 days they're gone for good.
> - It takes about 5 minutes. You can stop at any time: emails already cleaned stay cleaned, and the rest stay in Ready to clean.
> - When all 206 emails are cleaned, 5.5 GB is on its way back. You get the space by Jan 20, when Gmail deletes the originals from Trash.

**After a whole filtered set is marked,** the list is replaced by what was done and two next steps: go to Ready to clean, or show all emails. Returning to a filter with nothing left says so, and offers all emails. Filters, sort and position are still remembered between visits.

## Different from the mockup

- **Filters show the number of emails as well as the size,** because most people choose whole groups.
- **Failures show the app's real reasons** (`PROBLEMS` in `marks.ts`), not the mockup's.
- **Setup, the first scan and signing in again** get the same style. The Google key steps, now only in the README, are also shown on the setup page.
- **Everything the app does today stays,** including See result, the preview, conversations, saved views, labels, the timeline and the keyboard shortcuts, even where the mockup leaves it out. Less used filters go under "More filters".
- **The banner about Google slowing the account down can't be dismissed.** It leaves when the limit ends.

## Room for stage 5

- Downsize becomes a third button between Keep and Remove files, on rows and in the bar for selected emails.
- Saving files to the computer replaces the amber warning on Ready to clean with a checkbox and a folder.

## Building it

Each step leaves the app working and ends with every local test passing and a commit.

1. **Foundations:** one set of sizes, spacing, colors, buttons and icons in the stylesheet, replacing the ones there now.
2. **Navigation and header:** the three steps, the filters alone in the sidebar, "Checked today" and refresh by the list title. Removes the Back to Review button and the header's figures. Fixes the timeline drawn over its heading.
3. **Messages:** the corner card, the quick confirmation and the banner. Removes the strips.
4. **Choose emails:** shorter rows, marked rows folded to one line, filters as checkboxes, the empty states.
5. **Ready to clean and Cleaned:** the summaries, the confirmation, the dates.
6. **Setup, scanning, sign-in and the preview.**
7. **Check:** the original designer uses the finished app and compares it with the mockup, at 1024, 1440 and 1920 wide and by keyboard. Then the feature list, the architecture and the README are brought up to date.

`index.css` is one file of 1,650 lines. Split it by screen as each step rewrites its part, so no old rules are left behind.

The server needs few changes: when each run's originals leave Trash. No new requests go to Google.
