import type { Mark, Marked, Queue, Row, Status } from "../api/client";
import { count, size } from "../format";

export const STATUS_NAMES: Record<Status, string> = {
  unreviewed: "Unreviewed",
  keep: "Keep",
  remove: "Remove attachments",
  downsize: "Downsize",
};

/** Why a mark can't apply to an email, or null if it can. */
export function whyNot(row: Row, status: Status): string | null {
  if (status === "unreviewed" || row.marks.includes(status as Mark))
    return null;
  return row.draft
    ? "Drafts can only be marked Keep for now."
    : "This email has no pictures or videos to downsize.";
}

export function emails(n: number): string {
  return `${count(n)} ${n === 1 ? "email" : "emails"}`;
}

/** "1.8 GB to free", with "about" once anything is an estimate. */
export function toFree(queue: Queue): string {
  if (queue.frees === 0 && queue.downsize > 0)
    return "space depends on video settings";
  return `${queue.downsize > 0 ? "about " : ""}${size(queue.frees)} to free`;
}

/** What a queued row frees. */
export function rowFrees(row: Row): string | null {
  if (row.frees === null) return null;
  if (row.status === "remove") return `Frees ${size(row.frees)}`;
  return row.frees === 0
    ? "Depends on video settings"
    : `Frees about ${size(row.frees)}`;
}

/** What a mark did, in a sentence or two. */
export function markedText(status: Status, result: Marked): string {
  const { marked, queue } = result;
  const said: string[] = [];
  if (marked === 0) said.push("Nothing was marked.");
  else if (status === "remove" || status === "downsize") {
    said.push(
      marked === 1
        ? `Added to the queue: ${STATUS_NAMES[status]}.`
        : `Added ${emails(marked)} to the queue: ${STATUS_NAMES[status]}.`,
      `The queue has ${emails(queue.remove + queue.downsize)}, ${toFree(queue)}.`,
    );
  } else
    said.push(
      marked === 1
        ? `Marked ${STATUS_NAMES[status]}.`
        : `Marked ${emails(marked)} ${STATUS_NAMES[status]}.`,
    );
  const skipped = (n: number, why: string) => {
    if (n)
      said.push(
        `${count(n)} ${n === 1 ? why.replace("have", "has").replace("are", "is") : why} and ${n === 1 ? "was" : "were"} left as ${n === 1 ? "it was" : "they were"}.`,
      );
  };
  skipped(result.nothing_to_downsize, "have no pictures or videos");
  skipped(result.drafts, "are in Drafts");
  return said.join(" ");
}
