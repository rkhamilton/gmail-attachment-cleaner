import type {
  DownsizeSettings,
  Mark,
  Marked,
  Queue,
  Reason,
  Row,
  Status,
} from "../api/client";
import { count, size } from "../format";

export const STATUS_NAMES: Record<Status, string> = {
  unreviewed: "Undecided",
  keep: "Keep files",
  remove: "Remove files",
  downsize: "Downsize",
  failed: "Couldn't be cleaned",
};

/** Why the app couldn't clean an email, or didn't change it. */
export const PROBLEMS: Record<Reason, string> = {
  signed:
    "This email is signed or encrypted. Changing it would make it invalid.",
  draft: "This email is a draft. Finish or delete it in Gmail.",
  snoozed:
    "This email is snoozed or muted in Gmail. Unsnooze or unmute it, then try again.",
  nothing: "This email has no attachments to remove.",
  only_text:
    "Some or all of this email's message may be in an attached file. Removing the file could lose what the person wrote.",
  last_copy:
    "You chose this email from Repeated files, but the app couldn't confirm that an earlier email still has the same files. To remove them anyway, turn off the Repeated files filter and choose Remove files again.",
  changed: "This email has changed in Gmail since the app last checked it.",
  date: "This email's date doesn't match the date Gmail received it, so the cleaned copy would appear in the wrong place.",
  unreadable: "Gmail didn't return all of this email.",
  damaged:
    "This email is damaged or stored in an unusual way. The app can't be sure to keep everything in it, so it left the email alone.",
  refused: "Gmail didn't accept the change.",
  check:
    "The cleaned copy didn't match the original, so the copy was discarded.",
  deleted:
    "The original or the cleaned copy was deleted or moved to Spam in Gmail before cleaning finished.",
  unexpected: "An unexpected error occurred.",
  small: "Downsizing would save too little space.",
  unshrinkable: "The pictures or videos can't be downsized.",
};

const CANNOT = {
  draft: PROBLEMS.draft,
  signed: PROBLEMS.signed,
  running: "This email is being cleaned now.",
};

/** Why a mark can't apply to an email, or null if it can. */
export function whyNot(row: Row, status: Status): string | null {
  if (
    (status === "unreviewed" && row.cannot !== "running") ||
    row.marks.includes(status as Mark)
  )
    return null;
  return row.cannot
    ? CANNOT[row.cannot]
    : "This email has no photos or videos that can be downsized.";
}

export function emails(n: number): string {
  return `${count(n)} ${n === 1 ? "email" : "emails"}`;
}

export const VIDEO_SIZES: [DownsizeSettings["video_size"], string][] = [
  ["same", "Same size"],
  ["1080p", "1080p"],
  ["720p", "720p"],
];
export const VIDEO_QUALITIES: [DownsizeSettings["video_quality"], string][] = [
  ["best", "Best quality"],
  ["balanced", "Balanced"],
  ["smaller", "Smaller file"],
];

/** How small an email's files become, in a few words: "2 MP, 80%", "720p, balanced" or "2 MP and 720p". */
export function downsizeText(
  settings: DownsizeSettings,
  shrinks: Row["shrinks"],
): string {
  const size = new Map(VIDEO_SIZES).get(settings.video_size)!;
  if (!shrinks.includes("video"))
    return `${settings.megapixels} MP, ${settings.quality}%`;
  if (shrinks.includes("photo"))
    return `${settings.megapixels} MP and ${size.toLowerCase()}`;
  return `${size}, ${settings.video_quality}`;
}

/** What Downsize makes smaller in an email: "pictures", "videos", or "pictures and videos". */
export function shrinkText({ shrinks }: Row): string {
  return shrinks
    .map((kind) => (kind === "photo" ? "pictures" : "videos"))
    .join(" and ");
}

/** What a mark did, in a sentence or two. */
export function markedText(
  status: Status,
  result: Marked,
  where: { ready: boolean; cleaning: boolean }, // on Ready to clean, and during a clean
): string {
  const { marked, queue } = result;
  const said: string[] = [];
  const total = `Total: ${emails(queued(queue))}, ${size(queue.frees)}.`;
  if (marked === 0 || (where.ready && result.undo == null))
    said.push("No changes were made.");
  else if (where.ready && status === "unreviewed")
    said.push(
      `${emails(marked)} removed from the list. ${marked === 1 ? "It" : "They"} will not be cleaned.`,
    );
  else if (where.ready && (status === "remove" || status === "downsize"))
    said.push(`${emails(marked)} changed. ${total}`);
  else if (where.cleaning && (status === "remove" || status === "downsize"))
    said.push(`${emails(marked)} added to the next cleaning. ${total}`);
  else if (status === "remove" || status === "downsize")
    said.push(`${emails(marked)} added to Ready to clean. ${total}`);
  else if (status === "keep")
    said.push(
      `${emails(marked)} will keep ${marked === 1 ? "its" : "their"} files.`,
    );
  else said.push(`${emails(marked)} marked as undecided.`);
  const skipped = (n: number, why: string) => {
    if (n)
      said.push(
        `${count(n)} ${n === 1 ? why.replace("have", "has").replace("are", "is") : why} and ${n === 1 ? "was" : "were"} not changed.`,
      );
  };
  skipped(
    result.nothing_to_downsize,
    "have no photos or videos that can be downsized",
  );
  skipped(result.drafts, "are in Drafts");
  skipped(result.signed, "are signed or encrypted");
  skipped(result.running, "are being cleaned now");
  return said.join(" ");
}

export function queued(queue: Queue): number {
  return queue.remove + queue.downsize;
}
