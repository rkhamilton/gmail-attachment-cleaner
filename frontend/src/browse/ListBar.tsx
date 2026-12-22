import { useEffect, useRef } from "react";
import type { Choice, Sort, Status, ThumbnailSize } from "../api/client";
import { Icon } from "../components/Icon";
import { count as number, size as bytes } from "../format";
import type { EmailListStore } from "./list";
import { OFFERED, emails } from "./marks";

const SORTS: { value: Sort; label: string }[] = [
  { value: "biggest", label: "Biggest first" },
  { value: "newest", label: "Newest first" },
  { value: "oldest", label: "Oldest first" },
  { value: "sender", label: "Sender A to Z" },
];

/** Stays above the emails as they scroll: selecting them all, how they're shown, and what to do with those selected. */
export function ListBar({
  store,
  from,
  filtered,
  sort,
  thumbnailSize,
  onSort,
  onThumbnailSize,
  onMark,
  onClear,
}: {
  store: EmailListStore;
  from: string | null; // the one person all the emails are from
  filtered: boolean;
  sort: Sort;
  thumbnailSize: ThumbnailSize;
  onSort: (sort: Sort) => void;
  onThumbnailSize: (size: ThumbnailSize) => void;
  onMark: (status: Choice) => void;
  onClear: () => void;
}) {
  const selected = store.selected.size;
  const selectable = store.selectable();
  const all = selected > 0 && selected === selectable;
  const name =
    selectable === 1 ? "Select this email" : `Select all ${number(selectable)}`;
  const box = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (box.current) box.current.indeterminate = selected > 0 && !all;
  });
  const checkbox = (
    <input
      ref={box}
      type="checkbox"
      checked={all}
      disabled={selectable === 0}
      aria-label={name}
      onChange={() => (all ? onClear() : store.selectAll())}
    />
  );

  if (selected > 0) {
    return (
      <section className="list-bar selecting" aria-label="Selection">
        <label>
          {checkbox}
          <span aria-live="polite">
            <strong>
              {all && selected > 1 ? "All " : ""}
              {emails(selected)}
              {all && from ? ` from ${from}` : ""} selected
            </strong>{" "}
            <span className="muted">{bytes(store.selectedSize())}</span>
          </span>
        </label>
        <span className="list-bar-end">
          <button
            type="button"
            className="quiet small-button"
            onClick={onClear}
          >
            Cancel
          </button>
          {store.view === "queue" ? (
            <button
              type="button"
              className="small-button"
              onClick={() => onMark("unreviewed")}
            >
              Take out {emails(selected)}
            </button>
          ) : (
            choices(store.filters.status).map((status) => (
              <button
                key={status}
                type="button"
                className={
                  status === "remove" ? "primary small-button" : "small-button"
                }
                onClick={() => onMark(status)}
              >
                {ACTIONS[status]}
                {status === "remove" && ` from ${emails(selected)}`}
              </button>
            ))
          )}
        </span>
      </section>
    );
  }

  return (
    // The same kind of element as above, so the checkbox stays the same one and keeps the focus.
    <section className="list-bar">
      <label>
        {checkbox}
        <strong>{name}</strong>
      </label>
      {filtered && (
        <span className="small list-bar-note">
          Only the emails in this list
        </span>
      )}
      <span className="list-bar-end">
        <label className="sort">
          Sort
          <select
            value={sort}
            onChange={(event) => onSort(event.target.value as Sort)}
          >
            {SORTS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <span className="picture-size" role="group" aria-label="Picture size">
          <button
            type="button"
            aria-pressed={thumbnailSize === "small"}
            aria-label="Small pictures"
            title="Small pictures"
            onClick={() => onThumbnailSize("small")}
          >
            <Icon name="rows" size={20} />
          </button>
          <button
            type="button"
            aria-pressed={thumbnailSize === "large"}
            aria-label="Large pictures"
            title="Large pictures"
            onClick={() => onThumbnailSize("large")}
          >
            <Icon name="grid" size={20} />
          </button>
        </span>
      </span>
    </section>
  );
}

const ACTIONS: Record<Choice, string> = {
  unreviewed: "Not decided yet",
  keep: "Keep files",
  downsize: "Downsize",
  remove: "Remove files",
};
const ORDER: Choice[] = ["unreviewed", "keep", "downsize", "remove"];

/** What to offer for the emails selected: not what they all are already. */
function choices(status: Status | "all" = "unreviewed"): Choice[] {
  return ORDER.filter(
    (choice) => OFFERED.includes(choice) && choice !== status,
  );
}
