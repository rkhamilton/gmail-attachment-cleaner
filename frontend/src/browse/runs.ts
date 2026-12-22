/** What a run or an undo is doing, and how it ended, in words. */

import type { RunEnded, RunProgress } from "../api/client";
import { count, size, timeLeft, took, when } from "../format";
import { emails } from "./marks";

/** "Cleaned 38 of 212. About 5 minutes left." */
export function progressText(run: RunProgress): string {
  const did = run.kind === "clean" ? "Cleaned" : "Put back";
  const said = [`${did} ${count(run.done)} of ${count(run.total)}.`];
  if (run.failed) said.push(`${count(run.failed)} couldn't be.`);
  if (run.phase === "paused" && run.retry_at)
    said.push(
      `Google has asked the app to slow down. To keep your account safe, it carries on by itself ${when(run.retry_at)}.`,
    );
  else if (run.phase === "daily_limit" && run.retry_at)
    said.push(
      `The app has added as much to Gmail as it allows itself in a day, to keep your account safe. It carries on by itself ${when(run.retry_at)}.`,
    );
  else if (run.phase === "offline")
    said.push("Gmail can't be reached. The app keeps trying.");
  else if (!run.stopping && run.seconds_left != null)
    said.push(timeLeft(run.seconds_left));
  if (run.stopping)
    said.push("Finishing the email in progress, then stopping.");
  return said.join(" ");
}

/** How the latest run or undo ended, in a sentence or two. */
export function endedText(ended: RunEnded): string {
  const { kind, done, failed, left } = ended;
  const said: string[] = [];
  const time = ended.seconds ? ` in ${took(ended.seconds)}` : "";
  if (kind === "undo") {
    if (ended.ended === "problem")
      said.push("Undoing stopped early because of a problem.");
    if (done) said.push(`Put back ${emails(done)}, with attachments${time}.`);
    if (failed)
      said.push(
        `${emails(failed)} couldn't be put back. History shows where ${failed === 1 ? "it is" : "they are"} now. An email that is snoozed or muted in Gmail can be put back once it no longer is.`,
      );
    if (left) said.push(`${emails(left)} ${left === 1 ? "was" : "were"} left.`);
    return said.join(" ") || "Nothing was put back.";
  }
  if (ended.ended === "interrupted") said.push("The last run stopped early.");
  if (ended.ended === "problem")
    said.push("The run stopped early because of a problem.");
  if (done) said.push(`Cleaned ${emails(done)}${time}.`);
  if (failed)
    said.push(
      `${emails(failed)} couldn't be cleaned and ${failed === 1 ? "was" : "were"} left as ${failed === 1 ? "it was" : "they were"}.`,
    );
  if (left)
    said.push(`${emails(left)} ${left === 1 ? "is" : "are"} still queued.`);
  if (done)
    said.push(
      `${done === 1 ? "The original is" : "The originals are"} in Trash, and ${size(ended.size)} will be free once Gmail deletes ${done === 1 ? "it" : "them"}.`,
    );
  return said.join(" ") || "There was nothing left to clean.";
}
