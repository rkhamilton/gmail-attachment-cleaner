import type { Choice, Mark, Row } from "../api/client";
import { OFFERED, whyNot } from "./marks";

const MARKS: { mark: Mark; label: string; key: string; does: string }[] = [
  { mark: "keep", label: "Keep", key: "K", does: "Keep the files in" },
  { mark: "downsize", label: "Downsize", key: "D", does: "Downsize" },
  {
    mark: "remove",
    label: "Remove files",
    key: "R",
    does: "Remove the files from",
  },
];

/** What can be done with one email. Pressing the choice it has takes it back. */
export function MarkButtons({
  row,
  subject,
  ready,
  onMark,
}: {
  row: Row;
  subject: string;
  ready: boolean; // it's ready to clean, so the only thing to do here is take it out
  onMark: (status: Choice) => void;
}) {
  if (ready) {
    const reason = whyNot(row, "unreviewed");
    return (
      <span className="row-marks">
        <button
          type="button"
          className="small-button"
          aria-disabled={reason !== null}
          title={reason ?? "Its files stay, and it goes back to Choose emails"}
          aria-label={`Take out “${subject}”`}
          onClick={() => onMark("unreviewed")}
        >
          Take out
        </button>
      </span>
    );
  }
  return (
    <span className="row-marks">
      {MARKS.filter(({ mark }) => OFFERED.includes(mark)).map(
        ({ mark, label, key, does }) => {
          const reason = whyNot(row, mark);
          return (
            <button
              key={mark}
              type="button"
              className={
                mark === "keep" ? "quiet small-button" : "small-button"
              }
              aria-pressed={row.status === mark}
              // Not `disabled`, so that pointing at it or reaching it by keyboard still says why.
              aria-disabled={reason !== null}
              aria-label={`${does} “${subject}”`}
              title={reason ?? `${does} this email (${key})`}
              onClick={() => onMark(row.status === mark ? "unreviewed" : mark)}
            >
              {mark === "remove" && row.status === "failed"
                ? "Try again"
                : label}
            </button>
          );
        },
      )}
    </span>
  );
}
