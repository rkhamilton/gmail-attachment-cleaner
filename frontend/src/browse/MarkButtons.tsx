import type { Choice, Mark, Row } from "../api/client";
import { OFFERED, STATUS_NAMES, whyNot } from "./marks";

const MARKS: { mark: Mark; label: string; key: string }[] = [
  { mark: "keep", label: "Keep", key: "K" },
  { mark: "remove", label: "Remove", key: "R" },
  { mark: "downsize", label: "Downsize", key: "D" },
];

/** One email's marks. Pressing the one it has puts it back to Unreviewed. */
export function MarkButtons({
  row,
  onMark,
}: {
  row: Row;
  onMark: (status: Choice) => void;
}) {
  return (
    <span className="marks" role="group" aria-label="Mark this email">
      {MARKS.filter(({ mark }) => OFFERED.includes(mark)).map(
        ({ mark, label, key }) => {
          const reason = whyNot(row, mark);
          return (
            <button
              key={mark}
              type="button"
              className={`mark mark-${mark}`}
              aria-pressed={row.status === mark}
              // Not `disabled`, so that pointing at it or reaching it by keyboard still says why.
              aria-disabled={reason !== null}
              aria-label={STATUS_NAMES[mark]}
              title={reason ?? `${STATUS_NAMES[mark]} (${key})`}
              onClick={() => onMark(row.status === mark ? "unreviewed" : mark)}
            >
              {label}
            </button>
          );
        },
      )}
    </span>
  );
}
