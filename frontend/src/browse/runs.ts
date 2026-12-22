/** What a run or an undo is doing, and how it ended, in words. */

import {
  type CarryOn,
  type PastRun,
  type Queue,
  RequestFailed,
  type RunEnded,
  type RunProgress,
} from "../api/client";
import { count, day, duration, size, timeLeft, took, when } from "../format";
import { emails } from "./marks";

/** How long cleaning takes: "about 6 minutes", or "about 4 days" if it is spread over several. */
export function takes(queue: Queue): string {
  return queue.days > 1
    ? `about ${count(queue.days)} days`
    : duration(queue.seconds);
}

/** "86 of 206. About 3 minutes left." */
export function progressText(run: RunProgress): string {
  const said = [`${count(run.done)} of ${count(run.total)}.`];
  if (run.failed) said.push(`${count(run.failed)} couldn't be done.`);
  if (run.stopping)
    said.push("Finishing the email in progress, then stopping.");
  else if (run.phase === "paused" && run.retry_at)
    said.push(
      `Google has asked the app to slow down. To keep your account safe, it carries on by itself ${when(run.retry_at)}.`,
    );
  else if (
    (run.phase === "daily_limit" || run.phase === "hour_limit") &&
    run.retry_at
  )
    said.push(
      `The app has moved as much to and from Gmail as it allows itself in ${run.phase === "daily_limit" ? "a day" : "an hour"}, to keep your account safe. It carries on by itself ${when(run.retry_at)}.`,
    );
  else if (run.phase === "offline")
    said.push("Gmail can't be reached. The app keeps trying.");
  else {
    if (run.making_video)
      said.push("Making a video smaller, which can take a few minutes.");
    if (run.seconds_left != null) said.push(timeLeft(run.seconds_left));
  }
  return said.join(" ");
}

/** "Cleaning emails", or what it is waiting for. */
export function progressTitle(run: RunProgress): string {
  if (run.stopping) return "Stopping…";
  if (run.phase !== "working")
    return run.kind === "clean" ? "Cleaning is waiting" : "Undo is waiting";
  return run.kind === "clean" ? "Cleaning emails" : "Putting emails back";
}

/** "600 emails carry on tomorrow at 9:14 am, if the app is open." */
export function carryOnText({ at, emails: n }: CarryOn): string {
  return `${emails(n)} ${n === 1 ? "carries" : "carry"} on ${when(at)}, if the app is open.`;
}

export interface Ending {
  title: string;
  text: string;
  warn: boolean; // something needs looking at
}

/** How the latest run or undo ended, and what carries on from it. */
export function ending(run: RunEnded, carryOn: CarryOn | null): Ending {
  return run.kind === "undo" ? undoEnding(run) : cleanEnding(run, carryOn);
}

const EARLY: Partial<Record<RunEnded["ended"], string>> = {
  problem: "Cleaning stopped early because of a problem.",
  interrupted: "Cleaning stopped early because the app was closed.",
  disk_full:
    "Cleaning stopped because this computer has no space left for the files. Free some up, or choose another folder.",
  no_room:
    "Cleaning stopped because this computer has no space left for the emails it has to download. Free some up, then clean again.",
  folder_gone:
    "Cleaning stopped because the folder for saved files isn't there. If it's on another drive, connect it, or choose another folder.",
};

function cleanEnding(
  { ended, done, failed, left, ...run }: RunEnded,
  carryOn: CarryOn | null,
): Ending {
  const early = EARLY[ended];
  const said: string[] = early ? [early] : [];
  if (failed) {
    said.push(
      `${failed === 1 ? "It's" : "They're"} unchanged in Gmail.`,
      ...(done
        ? [`The other ${count(done)} ${done === 1 ? "was" : "were"} cleaned.`]
        : []),
    );
  }
  if (run.small)
    said.push(
      `${emails(run.small)} stayed as ${run.small === 1 ? "it was" : "they were"}, because downsizing would hardly make ${run.small === 1 ? "it" : "them"} smaller.`,
    );
  if (run.unshrinkable)
    said.push(
      `${emails(run.unshrinkable)} stayed as ${run.unshrinkable === 1 ? "it was, because its" : "they were, because their"} pictures or videos couldn't be made smaller.`,
    );
  if (ended === "daily_limit" && carryOn) said.push(carryOnText(carryOn));
  else if (left)
    said.push(
      `${emails(left)} ${left === 1 ? "is" : "are"} still in Ready to clean.`,
    );
  if (done) said.push(comesBack(run.size, run.freed_by ?? null));
  const title = failed
    ? `${emails(failed)} couldn't be cleaned`
    : done
      ? `${emails(done)} cleaned`
      : "Nothing was cleaned";
  return {
    title,
    text: said.join(" "),
    warn: failed > 0 || early !== undefined,
  };
}

function undoEnding({ ended, done, failed, left, skipped }: RunEnded): Ending {
  const said: string[] = [];
  if (ended === "problem")
    said.push("Undo stopped early because of a problem.");
  if (failed) {
    if (done)
      said.push(
        `The other ${count(done)} ${done === 1 ? "has" : "have"} files again.`,
      );
    said.push(
      `Cleaned shows where ${failed === 1 ? "it is" : "they are"} now. An email that is snoozed or muted in Gmail can be put back once it no longer is.`,
    );
  } else if (done)
    said.push(`${done === 1 ? "It has its" : "They have their"} files again.`);
  if (skipped)
    said.push(
      `${emails(skipped)} ${skipped === 1 ? "was" : "were"} cleaned again later. Undo the later clean first.`,
    );
  if (left) said.push(`${emails(left)} ${left === 1 ? "was" : "were"} left.`);
  const title = failed
    ? `${emails(failed)} couldn't be put back`
    : done
      ? `${emails(done)} put back`
      : "Nothing was put back";
  return {
    title,
    text: said.join(" "),
    warn: failed > 0 || ended === "problem",
  };
}

function comesBack(bytes: number, by: string | null): string {
  return `${size(bytes)} comes back${by ? ` by ${day(by)},` : ""} when Gmail deletes the originals from Trash.`;
}

/** Why files can't be saved, if that's what a request failed on. */
export function diskProblem(error: unknown): string | null {
  if (!(error instanceof RequestFailed) || error.status !== 507) return null;
  return error.detail === "disk_full"
    ? "This computer doesn't have enough space for the files. Free some up, or choose another folder."
    : "The folder for saved files isn't there. If it's on another drive, connect it, or choose another folder.";
}

/** "Took 5 minutes", if that's known. */
export function tookText(seconds: number | null | undefined): string | null {
  return seconds == null ? null : `Took ${took(seconds)}`;
}

/** "3.1 GB by Jan 8, and 5.5 GB by Jan 20, when Gmail deletes the originals." */
export function returnText(runs: PastRun[]): string | null {
  const days = new Map<string, number>(); // the space that comes back on each, soonest first
  for (const run of runs
    .filter((run) => run.freed_by)
    .sort((a, b) => a.freed_by!.localeCompare(b.freed_by!))) {
    const on = day(run.freed_by!);
    days.set(on, (days.get(on) ?? 0) + run.waiting);
  }
  const all = [...days].map(([on, bytes]) => `${size(bytes)} by ${on}`);
  if (all.length === 0) return null;
  const last = [...days.keys()].at(-1);
  const text =
    all.length > 2 ? `${all[0]}, and the rest by ${last}` : all.join(", and ");
  return `${text}, when Gmail deletes the originals.`;
}
