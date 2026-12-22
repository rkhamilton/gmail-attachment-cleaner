import { useCallback, useEffect, useState } from "react";
import {
  Button,
  Dialog,
  Heading,
  Modal,
  ModalOverlay,
} from "react-aria-components";
import {
  type PastEmail,
  type PastRun,
  type Savings,
  getPastEmails,
  getRuns,
  gmailLink,
  undoCleaned,
  undoRun,
} from "../api/client";
import { Icon } from "../components/Icon";
import { count, day, shortDate, size, took, when } from "../format";
import { emails, PROBLEMS } from "./marks";
import { returnText } from "./runs";
import { WhereItGoes } from "./WhereItGoes";

/** What has been cleaned, when its space comes back, and undoing it while the originals are in Trash. */
export function Cleaned({
  account,
  savings,
  stillInEmail,
  busy,
  onChoose,
}: {
  account: string;
  savings: Savings;
  stillInEmail: number; // bytes of attachments
  busy: boolean; // a run or an undo is in progress, so nothing else can start
  onChoose: () => void;
}) {
  const [runs, setRuns] = useState<PastRun[] | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [undoing, setUndoing] = useState<PastRun | null>(null);
  const [failed, setFailed] = useState(false);

  // Again whenever something is cleaned, put back, or leaves Trash.
  const version = `${JSON.stringify(savings)}:${busy}`;
  useEffect(() => {
    getRuns().then(setRuns, () => {});
  }, [version]);

  const start = (undo: Promise<void>) => {
    setFailed(false);
    undo.catch(() => setFailed(true));
  };

  if (runs === null) return <h1>Cleaned</h1>;
  if (runs.length === 0)
    return (
      <>
        <h1>Cleaned</h1>
        <div className="empty">
          <h2>{busy ? "Still cleaning" : "Nothing cleaned yet"}</h2>
          <p>
            Everything you clean is listed here, and you can undo it for 30
            days.
          </p>
          <div className="empty-actions">
            <button type="button" className="primary" onClick={onChoose}>
              Choose emails
            </button>
          </div>
        </div>
      </>
    );

  return (
    <>
      <h1>Cleaned</h1>
      <section className="card storage" aria-label="Storage">
        <p className="figure">
          {savings.in_trash > 0
            ? `${size(savings.in_trash)} on its way back`
            : savings.freed > 0
              ? `${size(savings.freed)} freed`
              : "Nothing freed yet"}
        </p>
        <p className="muted">
          {returnText(runs) ?? "No originals are waiting in Trash."}
        </p>
        <StorageBar savings={savings} stillInEmail={stillInEmail} />
      </section>
      <WhereItGoes />
      <details className="trash-help">
        <summary>
          Seeing a deleted message in Gmail, or need the space sooner?
        </summary>
        <p>
          Gmail may say a conversation has a deleted message. That's the
          original in Trash. To get it back, use Undo here. Moving it out of
          Trash yourself leaves you with both.
        </p>
        <p>
          To free the space now,{" "}
          <a
            className="link"
            href={`https://mail.google.com/mail/?authuser=${encodeURIComponent(account)}#trash`}
            target="_blank"
            rel="noopener noreferrer"
          >
            empty Trash in Gmail
          </a>
          . That deletes everything in Trash for good, and you can't undo after
          that.
        </p>
      </details>

      <h2>What you've cleaned</h2>
      {failed && (
        <p className="problem" role="alert">
          The undo couldn't be started. The originals may have left Trash
          already.
        </p>
      )}
      <ul className="card runs">
        {runs.map((run) => (
          <li key={run.id} className="run">
            <div className="run-head">
              <button
                type="button"
                className="icon-button"
                aria-expanded={open === run.id}
                aria-label={`Emails cleaned ${when(run.started_at)}`}
                onClick={() => setOpen(open === run.id ? null : run.id)}
              >
                <Icon name={open === run.id ? "down" : "right"} />
              </button>
              <div>
                <strong>{capital(when(run.started_at))}</strong>
                <p className="small">
                  {emails(run.cleaned)}
                  {run.seconds != null && `, took ${took(run.seconds)}`}
                  {run.failed > 0 && (
                    <>
                      .{" "}
                      <span className="caution-text">
                        {count(run.failed)} couldn't be cleaned
                      </span>
                    </>
                  )}
                </p>
              </div>
              <strong className="run-size">
                {run.size > 0 && size(run.size)}
              </strong>
              <RunState run={run} />
              {run.in_trash > 0 && (
                <button
                  type="button"
                  className="small-button run-undo"
                  disabled={busy}
                  aria-label={`Undo ${when(run.started_at)}`}
                  onClick={() => setUndoing(run)}
                >
                  Undo
                </button>
              )}
            </div>
            {open === run.id && (
              <RunEmails
                run={run.id}
                account={account}
                version={version}
                busy={busy}
                onUndo={(email) => start(undoCleaned(email.id))}
              />
            )}
          </li>
        ))}
      </ul>
      <ModalOverlay
        isOpen={undoing !== null}
        onOpenChange={(open) => !open && setUndoing(null)}
        isDismissable
      >
        <Modal>
          <Dialog role="alertdialog">
            <Heading slot="title">
              Put back {emails(undoing?.in_trash ?? 0)}?
            </Heading>
            <p>
              The originals come out of Trash with their files, and the cleaned
              copies go to Trash instead. The {size(undoing?.waiting ?? 0)}{" "}
              stays in use.
            </p>
            <div className="dialog-actions">
              <Button onPress={() => setUndoing(null)}>Cancel</Button>
              <Button
                className="primary"
                onPress={() => {
                  if (undoing) start(undoRun(undoing.id));
                  setUndoing(null);
                }}
              >
                Put back {emails(undoing?.in_trash ?? 0)}
              </Button>
            </div>
          </Dialog>
        </Modal>
      </ModalOverlay>
    </>
  );
}

/** Where all the storage taken by attachments is: freed, waiting in Trash, or still in the email. */
function StorageBar({
  savings,
  stillInEmail,
}: {
  savings: Savings;
  stillInEmail: number;
}) {
  const parts = [
    { key: "freed", name: "Freed", bytes: savings.freed, none: "None yet" },
    {
      key: "trash",
      name: "Waiting in Trash",
      bytes: savings.in_trash,
      none: "None",
    },
    {
      key: "email",
      name: "Files still in your email",
      bytes: stillInEmail,
      none: "None",
    },
  ];
  return (
    <>
      <div className="storage-bar" aria-hidden="true">
        {parts
          .filter((part) => part.bytes > 0)
          .map((part) => (
            <span
              key={part.key}
              className={`storage-${part.key}`}
              style={{ flexGrow: part.bytes }}
            />
          ))}
      </div>
      <dl className="storage-legend">
        {parts.map((part) => (
          <div key={part.key}>
            <dt>
              <span className={`storage-${part.key}`} aria-hidden="true" />
              {part.name}
            </dt>
            <dd>{part.bytes > 0 ? size(part.bytes) : part.none}</dd>
          </div>
        ))}
      </dl>
    </>
  );
}

function RunEmails({
  run,
  account,
  version,
  busy,
  onUndo,
}: {
  run: number;
  account: string;
  version: string;
  busy: boolean;
  onUndo: (email: PastEmail) => void;
}) {
  const [found, setFound] = useState<PastEmail[] | null>(null);
  const [more, setMore] = useState(false);
  const [pages, setPages] = useState(1);

  const load = useCallback(async () => {
    const all: PastEmail[] = [];
    let more = true;
    for (let page = 0; page < pages && more; page++) {
      const next = await getPastEmails(run, all.length);
      all.push(...next.emails);
      more = next.more;
    }
    return { all, more };
  }, [run, pages]);

  useEffect(() => {
    let current = true;
    load().then(
      ({ all, more }) => {
        if (!current) return;
        setFound(all);
        setMore(more);
      },
      () => {},
    );
    return () => {
      current = false;
    };
  }, [load, version]);

  if (found === null) return null;
  return (
    <div className="run-emails">
      <ul>
        {found.map((email) => (
          <li key={email.id}>
            <div className="run-email">
              <p className="run-email-title">
                <strong>{email.sender_name || email.sender_address}</strong>,{" "}
                {email.subject || "(no subject)"}
              </p>
              <p className="small">
                {shortDate(email.date)} ·{" "}
                {email.state === "failed" && email.reason
                  ? PROBLEMS[email.reason]
                  : `Removed ${email.files.map((f) => `${f.name || "unnamed file"} (${size(f.size)})`).join(", ")}`}
              </p>
              {email.reason === "check" && email.state !== "failed" && (
                <p className="problem">
                  The original was deleted in Gmail before the app had checked
                  this copy, so the copy may be incomplete.
                  {email.state === "cleaned" &&
                    " Undo brings the original back."}
                </p>
              )}
            </div>
            <a
              className="link small"
              href={gmailLink(account, email.thread_id)}
              target="_blank"
              rel="noopener noreferrer"
              aria-label={`Open “${email.subject || "No subject"}” in Gmail`}
            >
              Open in Gmail
            </a>
            {email.state === "cleaned" ? (
              <button
                type="button"
                className="quiet small-button"
                disabled={busy}
                aria-label={`Undo “${email.subject || "No subject"}”`}
                title={
                  email.undo_until
                    ? `You can undo this until about ${day(email.undo_until)}`
                    : undefined
                }
                onClick={() => onUndo(email)}
              >
                Undo
              </button>
            ) : (
              <span className="run-email-state small">
                {EMAIL_STATES[email.state]}
              </span>
            )}
          </li>
        ))}
      </ul>
      {more && (
        <button
          type="button"
          className="link"
          onClick={() => setPages(pages + 1)}
        >
          Show more
        </button>
      )}
    </div>
  );
}

const EMAIL_STATES: Partial<Record<PastEmail["state"], string>> = {
  failed: "Couldn't be cleaned",
  freed: "Freed",
  undone: "Put back",
  restored: "Put back in Gmail",
};

function RunState({ run }: { run: PastRun }) {
  if (run.ended === null)
    return <span className="run-state">Cleaning now</span>;
  if (run.in_trash > 0)
    return (
      <span className="run-state">
        Can undo{run.freed_by && ` until ${day(run.freed_by)}`}
      </span>
    );
  const [name, look] =
    run.cleaned === 0
      ? ["Nothing changed", ""]
      : run.undone === run.cleaned
        ? ["Put back", ""]
        : ["Freed", "pill-good"];
  return (
    <span className="run-state">
      <span className={`pill ${look}`}>{name}</span>
    </span>
  );
}

function capital(text: string): string {
  return (text.charAt(0).toUpperCase() + text.slice(1)).replace(/^On /, "");
}
