/** Numbers, sizes and times in plain words. */

export function count(value: number): string {
  return value.toLocaleString();
}

export function size(bytes: number): string {
  const units = [
    [1e12, "TB"],
    [1e9, "GB"],
    [1e6, "MB"],
    [1e3, "KB"],
  ] as const;
  for (const [unit, name] of units) {
    if (bytes >= unit) {
      return `${(bytes / unit).toLocaleString(undefined, { maximumFractionDigits: 1 })} ${name}`;
    }
  }
  return `${bytes.toLocaleString()} bytes`;
}

/** "about 6 minutes" */
export function duration(seconds: number): string {
  if (seconds < 60) return "less than a minute";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60)
    return `about ${minutes} ${minutes === 1 ? "minute" : "minutes"}`;
  const hours = Math.round(minutes / 60);
  return `about ${hours} ${hours === 1 ? "hour" : "hours"}`;
}

/** How long something took: "19 seconds", "12 minutes" or "1 hour 5 minutes". */
export function took(seconds: number): string {
  const some = (n: number, unit: string) => `${n} ${unit}${n === 1 ? "" : "s"}`;
  if (seconds < 60) return some(seconds, "second");
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return some(minutes, "minute");
  const hours = some(Math.floor(minutes / 60), "hour");
  return minutes % 60 ? `${hours} ${some(minutes % 60, "minute")}` : hours;
}

export function timeLeft(seconds: number): string {
  const time = duration(seconds);
  return `${time.charAt(0).toUpperCase()}${time.slice(1)} left.`;
}

/** "today at 3:14 pm", "yesterday at 9:02 am", "tomorrow at 9:14 am" or "on 14 December at 3:14 pm". */
export function when(iso: string, now: Date = new Date()): string {
  const date = new Date(iso);
  const time = date.toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
  });
  const days = Math.round((startOfDay(now) - startOfDay(date)) / 86_400_000);
  if (days === 0) return `today at ${time}`;
  if (days === 1) return `yesterday at ${time}`;
  if (days === -1) return `tomorrow at ${time}`;
  const day = date.toLocaleDateString(undefined, {
    day: "numeric",
    month: "long",
    year: date.getFullYear() === now.getFullYear() ? undefined : "numeric",
  });
  return `on ${day} at ${time}`;
}

/** A message's date in the list: "3:14 pm" today, "14 Dec" this year, "14 Dec 2019" before. */
export function shortDate(iso: string, now: Date = new Date()): string {
  const date = new Date(iso);
  if (startOfDay(date) === startOfDay(now)) {
    return date.toLocaleTimeString(undefined, {
      hour: "numeric",
      minute: "2-digit",
    });
  }
  return date.toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: date.getFullYear() === now.getFullYear() ? undefined : "numeric",
  });
}

/** A day some weeks away: "Jan 20", with the year if it isn't this one or the next few months. */
export function day(iso: string | Date): string {
  const date = new Date(iso);
  const far = Math.abs(date.getTime() - Date.now()) > 200 * 86_400_000;
  return date.toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: far ? "numeric" : undefined,
  });
}

/** "3:14 pm" today, or "14 December at 3:14 pm". */
export function clockTime(iso: string, now: Date = new Date()): string {
  const date = new Date(iso);
  const time = date.toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
  });
  if (startOfDay(date) === startOfDay(now)) return time;
  const day = date.toLocaleDateString(undefined, {
    day: "numeric",
    month: "long",
  });
  return `${day} at ${time}`;
}

function startOfDay(date: Date): number {
  return new Date(
    date.getFullYear(),
    date.getMonth(),
    date.getDate(),
  ).getTime();
}
