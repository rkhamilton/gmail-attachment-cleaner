import { useEffect, useRef, useState } from "react";
import {
  type Choice,
  type Row,
  type ThumbnailSize,
  getMessageText,
  getResult,
  gmailLink,
} from "../api/client";
import { shortDate, size } from "../format";
import { personName, recipientsText, stripHeight } from "./display";
import type { EmailListStore } from "./list";
import { MarkButtons } from "./MarkButtons";
import { PROBLEMS, STATUS_NAMES, rowFrees } from "./marks";
import { Tile } from "./Tile";
import { isTyping } from "./useShortcuts";

/** The whole message's text, shown in the row on request. */
type WholeText =
  | { state: "closed" }
  | { state: "loading" }
  | { state: "shown"; text: string }
  | { state: "failed"; why?: string };

export function MessageRow({
  row,
  store,
  account,
  thumbnailSize,
  position,
  count,
  onOpen,
  onMark,
}: {
  row: Row;
  store: EmailListStore; // the list it is in: whether it's selected, current, or in an open conversation
  account: string;
  thumbnailSize: ThumbnailSize;
  position: number; // in the whole list, from 1, for screen readers
  count: number;
  onOpen: (attachmentIndex: number) => void;
  onMark: (status: Choice) => void;
}) {
  const [whole, setWhole] = useState<WholeText>({ state: "closed" });
  const who = row.from_me
    ? `To: ${recipientsText(row)}`
    : personName(row.sender);

  // In the Queue it is what the email will say once cleaned: the same text, with the note.
  const inQueue = store.view === "queue";

  const toggle = () => {
    if (whole.state === "shown" || whole.state === "loading") {
      setWhole({ state: "closed" });
      return;
    }
    setWhole({ state: "loading" });
    // If the person hides it again before it arrives, it stays hidden.
    const stillWanted = (next: WholeText) => (current: WholeText) =>
      current.state === "loading" ? next : current;
    if (inQueue) {
      getResult(row.id).then(
        ({ text, problem }) =>
          setWhole(
            stillWanted(
              problem
                ? {
                    state: "failed",
                    why: `This email can't be cleaned. ${PROBLEMS[problem]}`,
                  }
                : { state: "shown", text: text ?? "" },
            ),
          ),
        () => setWhole(stillWanted({ state: "failed" })),
      );
      return;
    }
    getMessageText(row.id).then(
      (text) => setWhole(stillWanted({ state: "shown", text })),
      () => setWhole(stillWanted({ state: "failed" })),
    );
  };
  const open = whole.state !== "closed";

  const subject = row.subject || "No subject";
  const selected = store.selected.has(row.id);
  const current = store.current === row.id;
  const inside = store.isInside(row.id);
  const frees = inQueue ? rowFrees(row) : null;
  // Marked since the list was opened, so it no longer belongs in it. It stays put until the list changes.
  const leaving =
    store.view === "review" &&
    store.filters.status !== "all" &&
    row.status !== store.filters.status;

  // Moving here with the keyboard brings the focus, so a screen reader reads the row.
  const article = useRef<HTMLElement>(null);
  useEffect(() => {
    // Not if the person has gone on to type somewhere, while this row was loading.
    if (current && store.takeFocus(row.id) && !isTyping(document.activeElement))
      article.current?.focus({ preventScroll: true });
  });

  const classes = ["row"];
  if (current) classes.push("current");
  if (selected) classes.push("selected");
  if (inside) classes.push("inside");
  if (leaving) classes.push("leaving");

  return (
    <article
      ref={article}
      className={classes.join(" ")}
      tabIndex={current ? 0 : -1}
      aria-label={[
        `${who}: ${subject}`,
        row.status !== "unreviewed" && `marked ${STATUS_NAMES[row.status]}`,
        selected && "selected",
      ]
        .filter(Boolean)
        .join(", ")}
      aria-posinset={position}
      aria-setsize={count}
      data-id={row.id}
      onPointerDown={(event) => {
        store.setCurrent(row.id);
        if (!event.shiftKey) store.startRange(row.id);
      }}
      onFocus={() => store.setCurrent(row.id)}
    >
      <div className="row-top">
        <input
          type="checkbox"
          className="row-check"
          checked={selected}
          aria-label={`Select “${subject}”`}
          onChange={() => {}} // the click does it, because only a click says whether Shift is held
          onClick={(event) =>
            event.shiftKey ? store.selectTo(row.id) : store.toggle(row.id)
          }
        />
        {/* In the Queue every email is marked, and its buttons say how. */}
        {row.status !== "unreviewed" && store.view === "review" && (
          <span className={`badge badge-${row.status}`}>
            {row.status === "remove" ? "Remove" : STATUS_NAMES[row.status]}
          </span>
        )}
        <span
          className="row-who"
          title={row.from_me ? who : row.sender.address}
        >
          {who}
        </span>
        {row.from_me && !row.draft && (
          <span className="badge badge-sent">Sent</span>
        )}
        {row.draft && <span className="badge badge-draft">Draft</span>}
        <span className="row-subject">{row.subject || "(no subject)"}</span>
        <span className="row-date">{shortDate(row.date)}</span>
        <span className="row-size">{size(row.size)}</span>
        <MarkButtons row={row} onMark={onMark} />
      </div>
      <div className="row-text">
        {row.problem ? (
          <span className="row-start row-problem" title={PROBLEMS[row.problem]}>
            Couldn't be cleaned. {PROBLEMS[row.problem]}
          </span>
        ) : (
          <span
            className={
              row.text_start === null ? "row-start waiting" : "row-start"
            }
          >
            {row.text_start === null ? "" : row.text_start || "(no text)"}
          </span>
        )}
        {frees && <span className="row-frees">{frees}</span>}
        {(inQueue || row.text_start !== "") && (
          <button
            type="button"
            className="link-button row-more"
            onClick={toggle}
            aria-expanded={open}
          >
            {inQueue
              ? open
                ? "Hide result"
                : "See result"
              : open
                ? "Hide the message"
                : "Show the whole message"}
          </button>
        )}
        {/* The Queue shows only queued emails, so conversations open in Review. */}
        {row.conversation > 0 && !inside && store.view === "review" && (
          <button
            type="button"
            className="link-button row-more"
            aria-expanded={store.isOpen(row.id)}
            onClick={() => void store.toggleConversation(row).catch(() => {})}
          >
            {store.isOpen(row.id)
              ? "Hide conversation"
              : `${row.conversation} more in this conversation`}
          </button>
        )}
        <a
          className="row-gmail"
          href={gmailLink(account, row.thread_id)}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`Open “${subject}” in Gmail`}
        >
          Open in Gmail
        </a>
      </div>
      {open && (
        <div className="row-whole" aria-live="polite">
          {whole.state === "loading" && (
            <p className="hint">Getting the message from Gmail…</p>
          )}
          {whole.state === "failed" && (
            <p className="problem">
              {whole.why ??
                "The message couldn't be fetched from Gmail. Try again later."}
            </p>
          )}
          {whole.state === "shown" && (
            <p className="row-whole-text">{whole.text || "(no text)"}</p>
          )}
        </div>
      )}
      <div
        className="strip"
        role="group"
        aria-label="Attachments"
        style={{ height: stripHeight(thumbnailSize) }}
      >
        {row.attachments.map((tile, index) => (
          <Tile
            key={tile.id}
            tile={tile}
            thumbnailSize={thumbnailSize}
            current={current && store.tile === index}
            onOpen={() => onOpen(index)}
          />
        ))}
      </div>
    </article>
  );
}

export function LoadingRow() {
  return (
    <div className="row loading" aria-hidden="true">
      <div className="row-top">
        <span className="bone" style={{ width: "10rem" }} />
        <span className="bone" style={{ width: "18rem" }} />
      </div>
      <div className="row-text">
        <span className="bone" style={{ width: "60%" }} />
      </div>
    </div>
  );
}
