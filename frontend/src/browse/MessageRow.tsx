import { useState } from "react";
import {
  type Row,
  type ThumbnailSize,
  getMessageText,
  gmailLink,
} from "../api/client";
import { shortDate, size } from "../format";
import { personName, recipientsText, stripHeight } from "./display";
import { Tile } from "./Tile";

/** The whole message's text, shown in the row on request. */
type WholeText =
  | { state: "closed" }
  | { state: "loading" }
  | { state: "shown"; text: string }
  | { state: "failed" };

export function MessageRow({
  row,
  account,
  thumbnailSize,
  position,
  count,
  onOpen,
}: {
  row: Row;
  account: string;
  thumbnailSize: ThumbnailSize;
  position: number; // in the whole list, from 1, for screen readers
  count: number;
  onOpen: (attachmentIndex: number) => void;
}) {
  const [whole, setWhole] = useState<WholeText>({ state: "closed" });
  const who = row.from_me
    ? `To: ${recipientsText(row)}`
    : personName(row.sender);

  const toggle = () => {
    if (whole.state === "shown" || whole.state === "loading") {
      setWhole({ state: "closed" });
      return;
    }
    setWhole({ state: "loading" });
    // If the person hides it again before it arrives, it stays hidden.
    const stillWanted = (next: WholeText) => (current: WholeText) =>
      current.state === "loading" ? next : current;
    getMessageText(row.id).then(
      (text) => setWhole(stillWanted({ state: "shown", text })),
      () => setWhole(stillWanted({ state: "failed" })),
    );
  };
  const open = whole.state !== "closed";

  return (
    <article
      className="row"
      aria-label={`${who}: ${row.subject || "No subject"}`}
      aria-posinset={position}
      aria-setsize={count}
    >
      <div className="row-top">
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
        <a
          className="row-gmail"
          href={gmailLink(account, row.thread_id)}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`Open “${row.subject || "No subject"}” in Gmail`}
        >
          Open in Gmail
        </a>
      </div>
      <div className="row-text">
        <span
          className={
            row.text_start === null ? "row-start waiting" : "row-start"
          }
        >
          {row.text_start === null ? "" : row.text_start || "(no text)"}
        </span>
        {row.text_start !== "" && (
          <button
            type="button"
            className="link-button row-more"
            onClick={toggle}
            aria-expanded={open}
          >
            {open ? "Hide the message" : "Show the whole message"}
          </button>
        )}
      </div>
      {open && (
        <div className="row-whole" aria-live="polite">
          {whole.state === "loading" && (
            <p className="hint">Getting the message from Gmail…</p>
          )}
          {whole.state === "failed" && (
            <p className="problem">
              The message couldn't be fetched from Gmail. Try again later.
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
