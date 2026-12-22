/** What a run or an undo is doing, and how it ended, in words. */

import type { PastRun, RunEnded, RunProgress } from "../api/client";
import { count, day, size, timeLeft, took, when } from "../format";
import { emails } from "./marks";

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
  else if (run.phase === "daily_limit" && run.retry_at)
    said.push(
      `The app has added as much to Gmail as it allows itself in a day, to keep your account safe. It carries on by itself ${when(run.retry_at)}.`,
    );
  else if (run.phase === "offline")
    said.push("Gmail can't be reached. The app keeps trying.");
  else if (run.seconds_left != null) said.push(timeLeft(run.seconds_left));
  return said.join(" ");
}

/** "Cleaning emails", or what it is waiting for. */
export function progressTitle(run: RunProgress): string {
  if (run.stopping) return "Stopping…";
  if (run.phase !== "working")
    return run.kind === "clean" ? "Cleaning is waiting" : "Undo is waiting";
  return run.kind === "clean" ? "Cleaning emails" : "Putting emails back";
}

export interface Ending {
  title: string;
  text: string;
  warn: boolean; // something needs looking at
}

/** How the latest run or undo ended. */
export function ending(run: RunEnded): Ending {
  return run.kind === "undo" ? undoEnding(run) : cleanEnding(run);
}

function cleanEnding({ ended, done, failed, left, ...run }: RunEnded): Ending {
  const early = ended === "problem" || ended === "interrupted";
  const said: string[] = [];
  if (early)
    said.push(
      ended === "problem"
        ? "Cleaning stopped early because of a problem."
        : "Cleaning stopped early because the app was closed.",
    );
  if (failed) {
    said.push(
      `${failed === 1 ? "It's" : "They're"} unchanged in Gmail.`,
      ...(done
        ? [`The other ${count(done)} ${done === 1 ? "was" : "were"} cleaned.`]
        : []),
    );
  }
  if (left)
    said.push(
      `${emails(left)} ${left === 1 ? "is" : "are"} still in Ready to clean.`,
    );
  if (done) said.push(comesBack(run.size, run.freed_by ?? null));
  const title = failed
    ? `${emails(failed)} couldn't be cleaned`
    : done
      ? `${emails(done)} cleaned`
      : "Nothing was cleaned";
  return { title, text: said.join(" "), warn: failed > 0 || early };
}

function undoEnding({ ended, done, failed, left }: RunEnded): Ending {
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
