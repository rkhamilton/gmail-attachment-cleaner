import { useRef, useState } from "react";
import type { Count, Period } from "../api/client";
import { count, size } from "../format";
import { monthName, periodLabel } from "./filters";

/**
 * Storage by year, or by month within a chosen year. Click a bar to choose it; Shift-click or drag
 * for a range. By keyboard: arrow keys move between bars, Enter chooses, Shift and an arrow extends.
 */
export function Timeline({
  years,
  months,
  year,
  period,
  onChoose,
  onAllYears,
}: {
  years: Count[];
  months: Count[];
  year: string | null; // the year whose months are shown, if any
  period: Period | null;
  onChoose: (period: Period | null, zoomYear: string | null) => void;
  onAllYears: () => void;
}) {
  const bars = year ? allMonths(year, months) : years;
  const [focus, setFocus] = useState(0);
  const anchor = useRef<string | null>(null);
  const dragging = useRef(false);
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);
  const biggest = Math.max(1, ...bars.map((bar) => bar.size));

  const chosen = (value: string) => {
    if (!period) return false;
    const [start, end] = [period.start, period.end].sort();
    // A year is chosen when the period covers it, a month when it falls inside the period.
    return (
      value.slice(0, start.length) >= start && value.slice(0, end.length) <= end
    );
  };

  const chooseOne = (value: string) => {
    anchor.current = value;
    const only = period && period.start === value && period.end === value;
    if (only) {
      // Choosing it again goes back: from a month to its whole year, from a year to all of them.
      onChoose(year ? { start: year, end: year } : null, year);
    } else {
      onChoose({ start: value, end: value }, year ?? value);
    }
  };

  const chooseRange = (value: string) => {
    const from = anchor.current ?? value;
    const [start, end] = [from, value].sort();
    onChoose({ start, end }, year);
  };

  const onKeyDown = (event: React.KeyboardEvent, index: number) => {
    const step =
      event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (step) {
      event.preventDefault();
      const next = Math.min(bars.length - 1, Math.max(0, index + step));
      setFocus(next);
      buttons.current[next]?.focus();
      if (event.shiftKey) {
        anchor.current ??= bars[index].value;
        chooseRange(bars[next].value);
      }
    } else if (event.key === "Home" || event.key === "End") {
      event.preventDefault();
      const next = event.key === "Home" ? 0 : bars.length - 1;
      setFocus(next);
      buttons.current[next]?.focus();
    }
  };

  if (bars.length === 0) return null;
  const label = (bar: Count) =>
    bar.value.length === 4 ? bar.value : monthName(bar.value);
  const summary = period ? periodLabel(period) : (year ?? "All years");

  return (
    <section className="panel" aria-labelledby="timeline-title">
      <div className="panel-head">
        <h2 id="timeline-title">Timeline</h2>
        {year ? (
          <button
            type="button"
            className="link-button small"
            onClick={onAllYears}
          >
            All years
          </button>
        ) : (
          <span className="panel-hint">Shift-click or drag for a range</span>
        )}
      </div>
      <div
        className="timeline"
        role="group"
        aria-label={`Storage by ${year ? "month" : "year"}. ${summary}`}
        onPointerUp={() => (dragging.current = false)}
        onPointerLeave={() => (dragging.current = false)}
      >
        {bars.map((bar, index) => (
          <button
            key={bar.value}
            ref={(element) => {
              buttons.current[index] = element;
            }}
            type="button"
            className="bar"
            tabIndex={index === Math.min(focus, bars.length - 1) ? 0 : -1}
            aria-pressed={chosen(bar.value)}
            aria-label={`${year ? `${monthName(bar.value)} ${year}` : bar.value}: ${size(bar.size)} in ${count(bar.messages)} ${bar.messages === 1 ? "email" : "emails"}`}
            title={`${label(bar)}: ${size(bar.size)}`}
            onPointerDown={(event) => {
              if (event.button !== 0) return;
              dragging.current = true;
              if (!event.shiftKey) anchor.current = bar.value;
            }}
            onPointerEnter={() => {
              if (
                dragging.current &&
                anchor.current &&
                anchor.current !== bar.value
              ) {
                chooseRange(bar.value);
              }
            }}
            onClick={(event) => {
              // A drag that ends on another bar sends no click to a bar: it chose its range as it went.
              setFocus(index);
              if (event.shiftKey && anchor.current) chooseRange(bar.value);
              else chooseOne(bar.value);
            }}
            onKeyDown={(event) => onKeyDown(event, index)}
          >
            <span
              className="bar-fill"
              style={{ height: `${Math.max(3, (bar.size / biggest) * 100)}%` }}
            />
          </button>
        ))}
      </div>
      <div className="timeline-axis" aria-hidden="true">
        <span>{label(bars[0])}</span>
        <span>{summary}</span>
        <span>{label(bars[bars.length - 1])}</span>
      </div>
    </section>
  );
}

function allMonths(year: string, months: Count[]): Count[] {
  const found = new Map(months.map((m) => [m.value, m]));
  return Array.from({ length: 12 }, (_, i) => {
    const value = `${year}-${String(i + 1).padStart(2, "0")}`;
    return found.get(value) ?? { value, label: value, messages: 0, size: 0 };
  });
}
