import type { Choice } from "../api/client";
import { count as number, size as bytes } from "../format";
import { OFFERED, STATUS_NAMES } from "./marks";

/** Marks everything selected. It takes the place of the list's head while anything is selected. */
export function SelectionBar({
  count,
  size,
  onMark,
  onClear,
}: {
  count: number;
  size: number;
  onMark: (status: Choice) => void;
  onClear: () => void;
}) {
  return (
    <section className="selection-bar" aria-label="Selection">
      <span className="selection-count" aria-live="polite">
        {number(count)} selected, {bytes(size)}
      </span>
      {OFFERED.map((status) => (
        <button key={status} type="button" onClick={() => onMark(status)}>
          {STATUS_NAMES[status]}
        </button>
      ))}
      <button
        type="button"
        className="selection-clear"
        aria-label="Clear selection"
        onClick={onClear}
      >
        Clear
      </button>
    </section>
  );
}
