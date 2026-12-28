/** What a run or an undo is doing, and how it ended, in words. */

import {
  type AppState,
  type CarryOn,
  INTERCEPTED,
  type Limits,
  type PastRun,
  type Queue,
  RequestFailed,
  type RunEnded,
  type RunProgress,
} from "../api/client";
import { count, day, duration, size, timeLeft, took, when } from "../format";
import { emails } from "./marks";

/** How long something is expected to take. The seconds count only if it's done within a day. */
export type Time = Pick<Queue, "seconds" | "days">;

/** "about 6 minutes", or "about 4 days" if it is spread over several. */
export function takes({ seconds, days }: Time): string {
  return days > 1 ? `about ${count(days)} days` : duration(seconds);
}

/** Whether to warn about how long it takes. */
export function isLong({ seconds, days }: Time): boolean {
  return days > 1 || seconds > 3600;
}

/** What a percentage of Google's daily limits allows, worked out as in the backend's options.py. */
export function limitsAt(percent: number): Limits {
  const share = Math.min(percent, 99) / 100;
  return { percent, downloads: 2.5e9 * share, uploads: 5e8 * share };
}

/** "downloads up to 1.5 GB and uploads up to 300 MB" */
export function upTo({ downloads, uploads }: Limits): string {
  return `downloads up to ${size(downloads)} and uploads up to ${size(uploads)}`;
}

/** How many emails a run is through with, whatever became of them. */
export function through(run: RunProgress): number {
  return run.done + run.skipped + run.failed;
}

/** Whether a run waits because Google slowed down what the daily transfer limit is about. */
export function slowed(run: RunProgress, state: AppState): boolean {
  // `paused_until` is about reading, which has its own limits.
  return run.phase === "paused" && !!state.slowed_at && !state.paused_until;
}

/** "86 of 206. 2 skipped. About 3 minutes left." `suggest` a lower limit, if Google slowed the app down. */
export function progressText(run: RunProgress, suggest = false): string {
  const said = [`${count(through(run))} of ${count(run.total)}.`];
  if (run.skipped) said.push(`${count(run.skipped)} skipped.`);
  if (run.failed) said.push(`${count(run.failed)} failed.`);
  if (run.stopping) said.push("Finishing the current email, then stopping.");
  else if (run.phase === "paused" && run.retry_at)
    said.push(
      `Google asked the app to slow down. To protect your account, the app will resume automatically ${when(run.retry_at)}.${suggest ? " Consider choosing a lower daily transfer limit on Ready to clean." : ""}`,
    );
  else if (
    (run.phase === "daily_limit" || run.phase === "hour_limit") &&
    run.retry_at
  )
    said.push(
      `The app has reached its ${run.phase === "daily_limit" ? "daily" : "hourly"} transfer limit, which protects your account. It will resume automatically ${when(run.retry_at)}.`,
    );
  else if (run.phase === "offline")
    said.push("Can't connect to Gmail. Retrying automatically.");
  else if (run.phase === "intercepted")
    said.push(`${INTERCEPTED} Retrying automatically.`);
  else {
    if (run.making_video)
      said.push("Downsizing a video. This can take a few minutes.");
    if (run.days_left)
      said.push(
        `About ${count(run.days_left)} days left, because of Google's daily transfer limit.`,
      );
    else if (run.seconds_left != null) said.push(timeLeft(run.seconds_left));
  }
  return said.join(" ");
}

/** "Cleaning emails", or that it has paused. */
export function progressTitle(run: RunProgress): string {
  if (run.stopping) return "Stopping…";
  if (run.phase !== "working")
    return run.kind === "clean" ? "Cleaning paused" : "Undo paused";
  return run.kind === "clean" ? "Cleaning emails" : "Restoring emails";
}

/** "Cleaning will resume tomorrow at 9:14 am if the app is open. 600 emails remaining." */
export function carryOnText({ at, emails: n }: CarryOn): string {
  return `Cleaning will resume ${when(at)} if the app is open. ${emails(n)} remaining.`;
}

/**
 * What is left of a clean that closing the app cut short, or that couldn't resume because it was closed.
 * `ended` says how it went, if that was just now: "319 emails cleaned, 3 skipped, 1,121 remaining."
 */
export function remainingText(
  { emails: n }: CarryOn,
  ended: RunEnded | null,
): string {
  if (!ended)
    return `The last cleaning didn't finish because the app was closed. ${emails(n)} ${n === 1 ? "remains" : "remain"}.`;
  const parts = [
    `${emails(ended.done)} cleaned`,
    ended.skipped && `${count(ended.skipped)} skipped`,
    ended.failed && `${count(ended.failed)} couldn't be cleaned`,
    `${count(n)} remaining`,
  ];
  return `Cleaning stopped because the app was closed. ${parts.filter(Boolean).join(", ")}.`;
}

export interface Ending {
  title: string;
  text: string;
  warn: boolean; // something needs looking at
}

/** How the latest run or undo ended, and what resumes later. */
export function ending(run: RunEnded, carryOn: CarryOn | null): Ending {
  return run.kind === "undo" ? undoEnding(run) : cleanEnding(run, carryOn);
}

const NO_FOLDER =
  "The folder for saved files can't be found. If it's on an external drive, connect the drive, or choose another folder.";
const EARLY: Partial<Record<RunEnded["ended"], string>> = {
  problem: "Cleaning stopped because of an unexpected error.",
  interrupted: "Cleaning stopped because the app was closed.",
  disk_full:
    "Cleaning stopped because this computer doesn't have enough space for the files. Free up space, or choose another folder.",
  no_room:
    "Cleaning stopped because this computer doesn't have enough space to download the emails. Free up space, then clean again.",
  folder_gone: `Cleaning stopped. ${NO_FOLDER}`,
};

function cleanEnding(
  { ended, done, failed, skipped, left, ...run }: RunEnded,
  carryOn: CarryOn | null,
): Ending {
  const onlySkipped = skipped > 0 && !done && !failed;
  const early = EARLY[ended];
  const said: string[] = early ? [early] : [];
  if (failed) {
    said.push(
      failed === 1
        ? "The email was not changed in Gmail."
        : "These emails were not changed in Gmail.",
      ...(done
        ? [`The other ${count(done)} ${done === 1 ? "was" : "were"} cleaned.`]
        : []),
    );
  }
  if (onlySkipped)
    said.push(
      skipped === 1
        ? "The email was not changed in Gmail."
        : "These emails were not changed in Gmail.",
    );
  else if (skipped)
    said.push(
      `${emails(skipped)} ${skipped === 1 ? "was" : "were"} skipped and not changed.`,
    );
  if (run.small)
    said.push(
      `${emails(run.small)} ${run.small === 1 ? "was" : "were"} not changed because downsizing would save too little space.`,
    );
  if (run.unshrinkable)
    said.push(
      `${emails(run.unshrinkable)} ${run.unshrinkable === 1 ? "was not changed because its" : "were not changed because their"} pictures or videos can't be downsized.`,
    );
  if (ended === "daily_limit" && carryOn) said.push(carryOnText(carryOn));
  else if (left)
    said.push(
      `${emails(left)} ${left === 1 ? "remains" : "remain"} in Ready to clean.`,
    );
  if (done) said.push(willBeFreed(run.size, run.freed_by ?? null));
  const title = failed
    ? `${emails(failed)} couldn't be cleaned`
    : done
      ? `${emails(done)} cleaned`
      : onlySkipped
        ? `${emails(skipped)} skipped`
        : "No emails were cleaned";
  return {
    title,
    text: said.join(" "),
    warn: failed > 0 || early !== undefined,
  };
}

function undoEnding({ ended, done, failed, left, skipped }: RunEnded): Ending {
  const said: string[] = [];
  if (ended === "problem")
    said.push("Undo stopped because of an unexpected error.");
  if (failed) {
    if (done)
      said.push(
        `The other ${count(done)} ${done === 1 ? "was" : "were"} restored.`,
      );
    said.push(
      "See the Cleaned page for details. If an email is in Spam, snoozed, or muted in Gmail, change that first, then try again.",
    );
  } else if (done)
    said.push(
      done === 1
        ? "The original email is back in Gmail with its files."
        : "The original emails are back in Gmail with their files.",
    );
  if (skipped)
    said.push(
      `${emails(skipped)} ${skipped === 1 ? "was" : "were"} cleaned again later. Undo the later cleaning first.`,
    );
  if (left)
    said.push(
      `${emails(left)} ${left === 1 ? "was" : "were"} not restored because the undo was stopped.`,
    );
  const title = failed
    ? `${emails(failed)} couldn't be restored`
    : done
      ? `${emails(done)} restored`
      : "No emails were restored";
  return {
    title,
    text: said.join(" "),
    warn: failed > 0 || ended === "problem",
  };
}

function willBeFreed(bytes: number, by: string | null): string {
  return `${size(bytes)} will be freed${by ? ` by ${day(by)},` : ""} when Gmail permanently deletes the originals from Trash.`;
}

/** Why files can't be saved, if that's what a request failed on. */
export function diskProblem(error: unknown): string | null {
  if (!(error instanceof RequestFailed) || error.status !== 507) return null;
  return error.detail === "disk_full"
    ? "This computer doesn't have enough space for the files. Free up space, or choose another folder."
    : NO_FOLDER;
}

/** "Took 5 minutes", if that's known. */
export function tookText(seconds: number | null | undefined): string | null {
  return seconds == null ? null : `Took ${took(seconds)}`;
}

/** "3.1 GB by Jan 8 and 5.5 GB by Jan 20, when Gmail permanently deletes the originals." */
export function returnText(runs: PastRun[]): string | null {
  const days = new Map<string, number>(); // the space freed on each, soonest first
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
    all.length > 2 ? `${all[0]} and the rest by ${last}` : all.join(" and ");
  return `${text}, when Gmail permanently deletes the originals.`;
}
