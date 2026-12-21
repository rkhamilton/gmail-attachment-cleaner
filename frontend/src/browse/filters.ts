import type { Filters, Kind, Period, SizeRange, Who } from "../api/client";

/** What the list shows to begin with, and after Clear all: every email still to review. */
export const noFilters: Filters = {
  status: "unreviewed",
  who: [],
  people: [],
  period: null,
  kinds: [],
  sizes: [],
  labels: [],
  search: "",
};

export type ListKey = "who" | "people" | "kinds" | "sizes" | "labels";

/**
 * Choose a value in a panel. A plain click chooses only it (or clears it, if it was the only one);
 * Ctrl or Cmd-click adds it to the others or takes it out.
 */
export function choose(
  filters: Filters,
  key: ListKey,
  value: string,
  several: boolean,
): Filters {
  const current = (filters[key] ?? []) as string[];
  const chosen = current.includes(value);
  let next: string[];
  if (several) {
    next = chosen ? current.filter((v) => v !== value) : [...current, value];
  } else {
    next = chosen && current.length === 1 ? [] : [value];
  }
  return { ...filters, [key]: next };
}

/** Whether people chosen are the recipients of the person's own emails: only "Me" is chosen. */
export function sentTo(filters: Filters): boolean {
  return filters.who?.length === 1 && filters.who[0] === "me";
}

export function isActive(filters: Filters): boolean {
  return chips(filters, {}).length > 0;
}

const KINDS: Record<Kind, string> = {
  picture: "Pictures",
  video: "Videos",
  document: "Documents",
  other: "Other files",
};

export const SIZES: Record<SizeRange, string> = {
  over_25: "Over 25 MB",
  "10_25": "10–25 MB",
  "5_10": "5–10 MB",
  "1_5": "1–5 MB",
  under_1: "Under 1 MB",
};

const WHO: Record<Who, string> = { others: "Sent by others", me: "Sent by me" };

export interface Chip {
  key: string;
  label: string;
  remove: (filters: Filters) => Filters;
}

/** The active filters as removable chips. `names` gives people's and labels' names to show. */
export function chips(filters: Filters, names: Record<string, string>): Chip[] {
  const without =
    (key: ListKey, value: string) =>
    (f: Filters): Filters => ({
      ...f,
      [key]: ((f[key] ?? []) as string[]).filter((v) => v !== value),
    });
  const result: Chip[] = [];
  if (filters.status !== "unreviewed")
    result.push({
      key: "status",
      label: { keep: "Marked Keep", failed: "Failed", all: "Any status" }[
        filters.status ?? "all"
      ],
      remove: (f) => ({ ...f, status: "unreviewed" }),
    });
  for (const who of filters.who ?? [])
    result.push({
      key: `who:${who}`,
      label: WHO[who],
      remove: without("who", who),
    });
  for (const person of filters.people ?? [])
    result.push({
      key: `people:${person}`,
      label: names[person] ?? person,
      remove: without("people", person),
    });
  if (filters.period) {
    result.push({
      key: "period",
      label: periodLabel(filters.period),
      remove: (f) => ({ ...f, period: null }),
    });
  }
  for (const kind of filters.kinds ?? [])
    result.push({
      key: `kinds:${kind}`,
      label: KINDS[kind],
      remove: without("kinds", kind),
    });
  for (const size of filters.sizes ?? [])
    result.push({
      key: `sizes:${size}`,
      label: SIZES[size],
      remove: without("sizes", size),
    });
  for (const label of filters.labels ?? [])
    result.push({
      key: `labels:${label}`,
      label: `Label: ${names[label] ?? label}`,
      remove: without("labels", label),
    });
  if (filters.search?.trim()) {
    result.push({
      key: "search",
      label: `Search: “${filters.search.trim()}”`,
      remove: (f) => ({ ...f, search: "" }),
    });
  }
  return result;
}

/** "2019", "March 2019", "2017 – 2019" or "March – June 2019". */
export function periodLabel(period: Period): string {
  const [start, end] = [period.start, period.end].sort();
  if (start === end) return monthOrYear(start);
  if (
    start.length === 7 &&
    end.length === 7 &&
    start.slice(0, 4) === end.slice(0, 4)
  ) {
    return `${monthName(start)} – ${monthName(end)} ${start.slice(0, 4)}`;
  }
  return `${monthOrYear(start)} – ${monthOrYear(end)}`;
}

function monthOrYear(value: string): string {
  return value.length === 4
    ? value
    : `${monthName(value)} ${value.slice(0, 4)}`;
}

export function monthName(
  value: string,
  style: "long" | "short" = "long",
): string {
  const month = Number(value.slice(5, 7));
  return new Date(2000, month - 1, 1).toLocaleDateString(undefined, {
    month: style,
  });
}
