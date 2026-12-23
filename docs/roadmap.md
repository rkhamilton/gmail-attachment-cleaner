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

Measured on the owner's mailbox on 2026-12-22, from the index alone: 8,269 emails with attachments, 12.8 GB.

- **Repeated files: worth it, and built** as a filter. In 1,452 emails (2.2 GB, 17%), every file is in an earlier email of the same conversation.
- **The same small picture in many emails, such as a logo: not worth it for space.** Small files repeated across conversations take 7 MB.
- **Shrinking PNGs: possible, but skipped for now.** PNGs over 0.5 MB take 1.2 GB, or 0.7 GB without repeats. Of 30 random ones, 18 were photos (41 of 53 MB), 3 were screenshots containing photos, and 9 were text, maps, charts or drawings. Converting only those where under 60% of pixels equal their left neighbour picked 18, taking 40 MB down to 4 MB at 2 MP, and none of the 9. The cutoff was set on the same 30, so it needs checking on others. It would free about 0.4 GB in this mailbox. Three were really JPEGs labelled PNG.