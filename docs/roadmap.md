# Roadmap

The big-picture steps, in order. The app's features are listed in [feature-list.md](feature-list.md). Details for each step go in their own specs.

## Planning

### 1. Test the risky Google parts
Use small throwaway scripts and a spare Gmail account to find out:
- whether a Personal mode OAuth client allows every Gmail permission the app needs, including permanent delete
- whether a rebuilt message keeps its date, conversation, labels and read state, and still appears in date searches
- the fastest way to index a large mailbox
- how long thumbnails take, and whether videos need a plain tile until they are played

Plan: [plans/google-api-test/plan.md](plans/google-api-test/plan.md)

**Status:** done, apart from checking on or after 2026-12-28 that the sign-in still works. Findings: [results.md](plans/google-api-test/results.md).

### 2. Finish the design
Starting point: the [main screen mockup](https://claude.ai/artifact/VNR1ASzcCbvatUNVBgZnkY).
- Design the missing screens: first-run setup, sign-in, account menu, scan progress, run progress and results, dry-run results, undo, and settings.
- Settle the places where the mockup and the feature list differ:
  - The timeline has no month view and no dragging to select a range.
  - The run confirmation has saving attachments ticked. It should be off by default.
- Add what the feature list gained after the mockup: Downsize settings.

### 3. Choose the architecture
Pick the language, local database, image and video tools, and install method. Simple installation on macOS and Windows drives these choices.

**Status:** done. Decisions: [architecture.md](architecture.md).

## Building

Each stage ends with something usable and gets a short spec before work starts. In stages 1 to 3, the app never changes anything in Gmail.

1. **Setup, sign-in and scanning:** connect an account and build the local index. Includes a developer tool that fills a spare Gmail account with realistic test messages. Spec: [plans/stage-1-setup-and-scanning/spec.md](plans/stage-1-setup-and-scanning/spec.md).
   **Status:** built, and scanning passed on the real test account. Next: the checks on other computers, listed in the spec under "To check during this stage".
2. **Browsing:** message list, filters, search, previews and thumbnails. Spec: [plans/stage-2-browsing/spec.md](plans/stage-2-browsing/spec.md).
   **Status:** built and tested with fakes, including a fake mailbox of 3,000 emails. Thumbnails passed on the real test account. Next: what is left in the spec under "Remaining".
3. **Marking:** review statuses, selection, keyboard controls and the queue. Spec: [plans/stage-3-marking/spec.md](plans/stage-3-marking/spec.md).
   **Status:** built and tested with fakes.
4. **Removing attachments:** run the queue, with a preview of the result, history and undo. Spec: [plans/stage-4-removing/spec.md](plans/stage-4-removing/spec.md).
   **Status:** built, and cleaning and undo passed on the real test account. Cleaning is on.
   The interface was then redesigned, which replaces the layout and names in the specs of stages 2 to 4. Spec and mockup: [plans/interface-polish/spec.md](plans/interface-polish/spec.md). **Next: stage 5.**
5. **Downsizing, and saving attachments to the computer:** the two features that download whole attachments, within a daily limit. Pictures first, then videos. Spec: [plans/stage-5-downsizing-and-saving/spec.md](plans/stage-5-downsizing-and-saving/spec.md).
   **Status:** pictures, saving and videos are built, and passed on the real test account. What is left to look at is in the status of the spec and of [videos.md](plans/stage-5-downsizing-and-saving/videos.md).
6. **Multiple accounts.** Permanent delete was dropped: the app never permanently deletes an email, and people who want the space sooner empty Trash in Gmail. Spec: [plans/stage-6-accounts/spec.md](plans/stage-6-accounts/spec.md).
   **Status:** built and tested with fakes. Next: the checks with a second real account, listed in the spec. **Then stage 7.**
7. **Release:** finish the README with screenshots, and test installing on macOS and Windows, including the window for choosing a folder on Windows. Setup steps are added to the README as we learn them.

## To check on a real mailbox

`uv run --project backend report` answers both, from what the app records (step 1 of stage 5).

- **Whether shrinking PNGs is worth building,** from how much space each format takes in the index. Stage 5 starts with JPEG and HEIC only.
- **Whether repeated files are worth a feature of their own.** Once the owner's mailbox is scanned, measure from the index alone (no requests to Google) how much space goes on files that an earlier email in the same conversation also has, by name and size, and how much of that is in emails where every file is a repeat. At several percent of attachment storage, plan a "Repeated files" filter for those emails, which must never let the last copy of a file be removed. Under 1%, keep only the badge.
