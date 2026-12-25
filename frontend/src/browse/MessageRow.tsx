import { type ReactNode, useEffect, useRef, useState } from "react";
import {
  type Choice,
  INTERCEPTED,
  type Row,
  getMessageText,
  getResult,
  gmailLink,
  isIntercepted,
} from "../api/client";
import { Icon } from "../components/Icon";
import { count as number, shortDate, size } from "../format";
import {
  type RowLayout,
  personName,
  recipientsText,
  tilesShown,
} from "./display";
import type { EmailListStore } from "./list";
import { MarkButtons } from "./MarkButtons";
import { problemText, PROBLEMS, STATUS_NAMES } from "./marks";
import { MoreTile, Tile } from "./Tile";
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
  layout,
  loading,
  cleaning,
  position,
  count,
  onOpen,
  onMark,
}: {
  row: Row;
  store: EmailListStore; // the list it is in: whether it's selected, current, or in an open conversation
  account: string;
  layout: RowLayout;
  loading: boolean; // thumbnails load by themselves
  cleaning: boolean;
  position: number; // in the whole list, from 1, for screen readers
  count: number;
  onOpen: (attachmentIndex: number) => void;
  onMark: (status: Choice) => void;
}) {
  const who = row.from_me
    ? `To: ${recipientsText(row)}`
    : personName(row.sender);
  const subject = row.subject || "No subject";
  const selected = store.selected.has(row.id);
  const current = store.current === row.id;
  const inside = store.isInside(row.id);
  const folded = store.isFolded(row.id);

  // Moving here with the keyboard brings the focus, so a screen reader reads the row.
  const article = useRef<HTMLElement>(null);
  useEffect(() => {
    // Not if the person has gone on to type somewhere, while this row was loading.
    if (current && store.takeFocus(row.id) && !isTyping(document.activeElement))
      article.current?.focus({ preventScroll: true });
  });

  const classes = [
    "row",
    current && store.outlined && "current",
    selected && "selected",
    inside && "inside",
    folded && "folded",
  ];
  return (
    <article
      ref={article}
      className={classes.filter(Boolean).join(" ")}
      tabIndex={current ? 0 : -1}
      aria-label={[
        `${who}: ${subject}`,
        row.status !== "unreviewed" && STATUS_NAMES[row.status],
        selected && "selected",
      ]
        .filter(Boolean)
        .join(", ")}
      aria-posinset={position}
      aria-setsize={count}
      data-id={row.id}
      onPointerDown={(event) => {
        store.clicked(row.id);
        if (!event.shiftKey) store.startRange(row.id);
      }}
      onFocus={() => store.focused(row.id)}
    >
      {folded ? (
        <Folded
          row={row}
          who={who}
          subject={subject}
          back={store.filters.status === "keep" ? "keep" : "unreviewed"}
          cleaning={cleaning}
          onMark={onMark}
        />
      ) : (
        <Whole
          row={row}
          store={store}
          who={who}
          subject={subject}
          account={account}
          layout={layout}
          loading={loading}
          onOpen={onOpen}
          onMark={onMark}
        />
      )}
    </article>
  );
}

/** An email decided on in this list: one line, which stays put until the list changes. */
function Folded({
  row,
  who,
  subject,
  back,
  cleaning,
  onMark,
}: {
  row: Row;
  who: string;
  subject: string;
  back: Choice; // what Undo makes it again
  cleaning: boolean;
  onMark: (status: Choice) => void;
}) {
  const running = row.cannot === "running";
  const next = cleaning ? "in the next cleaning" : "when you clean";
  const said = running
    ? "Being cleaned now."
    : {
        remove: `Files will be removed ${next}.`,
        downsize: `Files will be downsized ${next}.`,
        keep: "Files will be kept.",
        skipped: "Skipped. No changes were made.",
        failed: "Couldn't be cleaned.",
        unreviewed: "Undecided.",
      }[row.status];
  const byARun = row.status === "skipped" || row.status === "failed";
  return (
    <>
      <Icon
        name={
          row.status === "failed"
            ? "warning"
            : row.status === "skipped"
              ? "shield"
              : "check"
        }
      />
      <span className="folded-text">
        <strong>{who}</strong>, <span className="row-subject">{subject}</span>.{" "}
        <span className="muted">{said}</span>
      </span>
      <span className="folded-size">{size(row.size)}</span>
      {!running && row.status !== back && !byARun && (
        <button
          type="button"
          className="quiet small-button"
          aria-label={`Undo for “${subject}”`}
          onClick={() => onMark(back)}
        >
          Undo
        </button>
      )}
    </>
  );
}

function Whole({
  row,
  store,
  who,
  subject,
  account,
  layout,
  loading,
  onOpen,
  onMark,
}: {
  row: Row;
  store: EmailListStore;
  who: string;
  subject: string;
  account: string;
  layout: RowLayout;
  loading: boolean;
  onOpen: (attachmentIndex: number) => void;
  onMark: (status: Choice) => void;
}) {
  const [whole, setWhole] = useState<WholeText>({ state: "closed" });
  const ready = store.view === "queue";
  // For files to be removed it is what the email will say once cleaned: the same text, with the note.
  const asResult = ready && row.status !== "downsize";

  const toggle = () => {
    if (whole.state === "shown" || whole.state === "loading") {
      setWhole({ state: "closed" });
      return;
    }
    setWhole({ state: "loading" });
    const failed = (error: unknown) =>
      show({
        state: "failed",
        why: isIntercepted(error) ? INTERCEPTED : undefined,
      });
    // If the person hides it again before it arrives, it stays hidden.
    const show = (next: WholeText) =>
      setWhole((current) => (current.state === "loading" ? next : current));
    if (asResult) {
      getResult(row.id).then(
        ({ text, problem }) =>
          show(
            problem
              ? {
                  state: "failed",
                  why: `Can't be cleaned. ${PROBLEMS[problem]}`,
                }
              : { state: "shown", text: text ?? "" },
          ),
        failed,
      );
      return;
    }
    getMessageText(row.id).then(
      (text) => show({ state: "shown", text }),
      failed,
    );
  };
  const open = whole.state !== "closed";

  const current = store.current === row.id;
  // The rest of a conversation can be shown where emails are chosen, but not among those ready to clean.
  const conversation =
    row.conversation > 0 && !store.isInside(row.id) && !ready;
  const conversationOpen = store.isOpen(row.id);

  const files = row.attachments;
  const shown = tilesShown(files, layout);
  const hidden = files.length - shown;
  // A picture has the number of files not shown over it. After a file, whose name must stay readable,
  // the number has its own tile.
  const cover =
    hidden > 0 && ["picture", "video"].includes(files[shown - 1].kind);
  const lastTile = cover ? shown - 1 : shown;
  const tile =
    current && store.outlined && store.tile !== null ? store.tile : -1;

  return (
    <>
      <div className="row-main">
        <label className="row-check">
          <input
            type="checkbox"
            checked={store.selected.has(row.id)}
            aria-label={`Select “${subject}”`}
            onChange={() => {}} // the click does it, because only a click says whether Shift is held
            onClick={(event) =>
              event.shiftKey ? store.selectTo(row.id) : store.toggle(row.id)
            }
          />
        </label>
        <div className={conversation ? "row-words with-more" : "row-words"}>
          <button
            type="button"
            className="row-text"
            aria-expanded={open}
            aria-label={
              asResult
                ? `View “${subject}” as it will be after cleaning`
                : `Read “${subject}” from ${who}`
            }
            onClick={toggle}
          >
            <span className="row-line">
              <span
                className="row-who"
                title={row.from_me ? who : row.sender.address}
              >
                {who}
              </span>
              {row.draft ? (
                <span className="pill">Draft</span>
              ) : (
                row.from_me && <span className="pill">Sent</span>
              )}
              {(ready
                ? row.status === "downsize"
                : store.filters.status === "all" &&
                  row.status !== "unreviewed") && (
                <span className="pill pill-chosen">
                  {STATUS_NAMES[row.status]}
                </span>
              )}
            </span>
            <span className="row-subject">{row.subject || "(no subject)"}</span>
            <Start row={row} />
          </button>
          {conversation && (
            <button
              type="button"
              className="link row-conversation"
              aria-expanded={conversationOpen}
              title={
                conversationOpen
                  ? "Hide the rest of this conversation"
                  : `${number(row.conversation)} more in this conversation`
              }
              aria-label={
                conversationOpen
                  ? "Hide conversation"
                  : `${number(row.conversation)} more in this conversation`
              }
              onClick={() => void store.toggleConversation(row).catch(() => {})}
            >
              {conversationOpen
                ? "Hide the rest"
                : `+${number(row.conversation)} in conversation`}
            </button>
          )}
        </div>
        <div className="row-files" role="group" aria-label="Files">
          {files.slice(0, shown).map((file, index) => (
            <Tile
              key={file.id}
              tile={file}
              thumbnailSize={layout.size}
              current={
                index === tile || (cover && index === lastTile && tile > index)
              }
              more={cover && index === lastTile ? hidden : 0}
              loading={loading}
              onOpen={() => onOpen(index)}
            />
          ))}
          {hidden > 0 && !cover && (
            <MoreTile
              count={hidden}
              thumbnailSize={layout.size}
              current={tile >= shown}
              onOpen={() => onOpen(shown)}
            />
          )}
        </div>
        <span className="row-size">{size(row.size)}</span>
        <MarkButtons
          row={row}
          subject={subject}
          ready={ready}
          onMark={onMark}
        />
      </div>
      {open && (
        <div className="row-whole" aria-live="polite">
          {asResult && whole.state !== "failed" && (
            <p className="small">The email after cleaning</p>
          )}
          {whole.state === "loading" && (
            <p className="muted">Loading the message from Gmail…</p>
          )}
          {whole.state === "failed" && (
            <p className="problem">
              {whole.why ??
                "The message couldn't be loaded from Gmail. Try again later."}
            </p>
          )}
          {whole.state === "shown" && (
            <p className="row-whole-text">{whole.text || "(no text)"}</p>
          )}
          <a
            className="link"
            href={gmailLink(account, row.thread_id)}
            target="_blank"
            rel="noopener noreferrer"
            aria-label={`Open “${subject}” in Gmail`}
          >
            Open in Gmail
          </a>
        </div>
      )}
    </>
  );
}

/** The date and the start of the text, or why the email wasn't cleaned. */
function Start({ row }: { row: Row }) {
  let start: ReactNode = row.text_start || "(no text)";
  if (row.problem) {
    const why = problemText(row.status, row.problem);
    const failed = row.status === "failed";
    return (
      <span
        className={failed ? "row-start caution-text" : "row-start"}
        title={why}
      >
        {why}
      </span>
    );
  }
  if (row.text_start === null)
    start = <span className="bone waiting" aria-hidden="true" />;
  return (
    <span className="row-start">
      {shortDate(row.date)} · {start}
    </span>
  );
}

export function LoadingRow({ height }: { height: number }) {
  return (
    <div className="row loading" style={{ height }} aria-hidden="true">
      <span className="bone" style={{ width: 160 }} />
      <span className="bone" style={{ width: 260 }} />
    </div>
  );
}
