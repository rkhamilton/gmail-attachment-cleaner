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
  unreviewed: "Not decided yet",
  keep: "Keep files",
  remove: "Remove files",
  downsize: "Downsize",
  failed: "Couldn't be cleaned",
};

/** Why the app couldn't clean an email, or left it as it was. */
export const PROBLEMS: Record<Reason, string> = {
  signed: "It's signed or encrypted, and changing it would break that.",
  draft: "It's a draft. Finish or delete it in Gmail.",
  snoozed:
    "It's snoozed or muted in Gmail, and cleaning it would undo that. Unsnooze or unmute it there first.",
  nothing: "It has no attachments to remove.",
  changed: "It isn't as it was when the app last checked your email.",
  date: "Its date doesn't match when Gmail says it arrived, so the cleaned copy would end up in the wrong place.",
  unreadable: "Gmail didn't return its text.",
  refused: "Gmail wouldn't accept the change.",
  check: "The cleaned copy didn't match the original, so it was thrown away.",
  deleted:
    "It, or its cleaned copy, was deleted in Gmail before the app had finished.",
  unexpected: "Something went wrong in the app.",
  small: "Downsizing would hardly make it smaller.",
  unshrinkable: "Its pictures or videos couldn't be made smaller.",
};

const CANNOT = {
  draft: "A draft's files can't be changed. Finish or delete it in Gmail.",
  signed:
    "This email is signed or encrypted, and changing its files would break that.",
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
    : "This email has no large photos or videos that can be made smaller.";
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
  if (marked === 0 || (where.ready && result.undo == null))
    said.push("Nothing changed.");
  else if (where.ready && status === "unreviewed")
    said.push(
      marked === 1
        ? "Taken out. The files stay."
        : `${emails(marked)} taken out. The files stay.`,
    );
  else if (where.ready && (status === "remove" || status === "downsize"))
    said.push(
      `${emails(marked)} changed. Ready to clean now has ${emails(queued(queue))}, ${size(queue.frees)}.`,
    );
  else if (where.cleaning && (status === "remove" || status === "downsize"))
    said.push(
      `${emails(marked)} marked for next time${marked === queued(queue) ? "" : `, now ${emails(queued(queue))}`}, ${size(queue.frees)}.`,
    );
  else if (status === "remove" || status === "downsize")
    said.push(
      `${emails(marked)} added to Ready to clean, now ${emails(queued(queue))}, ${size(queue.frees)}.`,
    );
  else if (status === "keep")
    said.push(
      marked === 1
        ? "Keeping the files."
        : `Keeping the files in ${emails(marked)}.`,
    );
  else
    said.push(
      marked === 1
        ? "Not decided yet. The files stay."
        : `${emails(marked)} not decided yet. The files stay.`,
    );
  const skipped = (n: number, why: string) => {
    if (n)
      said.push(
        `${count(n)} ${n === 1 ? why.replace("have", "has").replace("are", "is") : why} and ${n === 1 ? "was" : "were"} left as ${n === 1 ? "it was" : "they were"}.`,
      );
  };
  skipped(result.nothing_to_downsize, "have no large photos or videos");
  skipped(result.drafts, "are in Drafts");
  skipped(result.signed, "are signed or encrypted");
  skipped(result.running, "are being cleaned now");
  return said.join(" ");
}

export function queued(queue: Queue): number {
  return queue.remove + queue.downsize;
}
