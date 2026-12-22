import type { Choice, Mark, Row } from "../api/client";
import { downsizeText, shrinkText, whyNot } from "./marks";

const MARKS: {
  mark: Mark;
  label: string;
  key: string;
  does: (row: Row) => string;
}[] = [
  // First, because only some emails have it, and the others stay in line without it.
  {
    mark: "downsize",
    label: "Downsize",
    key: "D",
    does: (row) => `Make the ${shrinkText(row)} smaller in`,
  },
  { mark: "keep", label: "Keep", key: "K", does: () => "Keep the files in" },
  {
    mark: "remove",
    label: "Remove files",
    key: "R",
    does: () => "Remove the files from",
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
  ready: boolean; // it's ready to clean, so here it's taken out, or its Downsize settings changed
  onMark: (status: Choice) => void;
}) {
  if (ready) {
    const reason = whyNot(row, "unreviewed");
    return (
      <span className="row-marks">
        {row.downsize && (
          <button
            type="button"
            className="small-button"
            aria-label={`Change how small the ${shrinkText(row)} become in “${subject}”: ${downsizeText(row.downsize, row.shrinks)}`}
            title={`Change how small its ${shrinkText(row)} become (D)`}
            onClick={() => onMark("downsize")}
          >
            {downsizeText(row.downsize, row.shrinks)}
          </button>
        )}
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
      {MARKS.map(({ mark, label, key, does }) => {
        const reason = whyNot(row, mark);
        if (mark === "downsize" && reason) return null;
        return (
          <button
            key={mark}
            type="button"
            className={mark === "keep" ? "quiet small-button" : "small-button"}
            aria-pressed={row.status === mark}
            // Not `disabled`, so that pointing at it or reaching it by keyboard still says why.
            aria-disabled={reason !== null}
            aria-label={`${does(row)} “${subject}”`}
            title={reason ?? `${does(row)} this email (${key})`}
            onClick={() => onMark(row.status === mark ? "unreviewed" : mark)}
          >
            {mark === "remove" && row.status === "failed" ? "Try again" : label}
          </button>
        );
      })}
    </span>
  );
}
