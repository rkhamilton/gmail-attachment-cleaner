import { useCallback, useEffect, useState } from "react";
import {
  Button,
  Dialog,
  Heading,
  Modal,
  ModalOverlay,
} from "react-aria-components";
import {
  type AppState,
  type Options,
  type PastEmail,
  type PastRun,
  type Savings,
  getPastEmails,
  getRuns,
  gmailLink,
  openFolder,
  undoCleaned,
  undoRun,
} from "../api/client";
import { Icon } from "../components/Icon";
import { count, day, shortDate, size, took, when } from "../format";
import { Checked } from "./Banner";
import { Folder } from "./CleaningOptions";
import { LongWarning } from "./LongWarning";
import { emails, PROBLEMS } from "./marks";
import { diskProblem, returnText } from "./runs";
import { WhereItGoes } from "./WhereItGoes";

const SECONDS_TO_UNDO = 1.5; // for each email: QUICKEST in the backend's runner.py

/** What has been cleaned, when its space comes back, and undoing it while the originals are in Trash. */
export function Cleaned({
  state,
  savings,
  busy,
  onChoose,
}: {
  state: AppState;
  savings: Savings;
  busy: boolean; // a run or an undo is in progress, so nothing else can start
  onChoose: () => void;
}) {
  const account = state.account ?? "";
  const folder = state.save_folder ?? ""; // it may have been another for earlier runs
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
          <h2>{busy ? "Cleaning in progress" : "No cleaned emails"}</h2>
          <p>
            Cleaned emails are listed here. You can undo a cleaning for up to 30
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

  const returning = returnText(runs);
  return (
    <>
      <div className="title">
        <h1>Cleaned</h1>
        <Checked state={state} />
      </div>
      <section className="card storage" aria-label="Storage">
        <p className="figure">
          {savings.in_trash > 0
            ? `${size(savings.in_trash)} will be freed`
            : savings.freed > 0
              ? `${size(savings.freed)} freed`
              : "No space freed yet"}
        </p>
        <p className="muted">
          {returning ? (
            <>
              {returning} To free the space sooner,{" "}
              <a
                className="link"
                href={`https://mail.google.com/mail/?authuser=${encodeURIComponent(account)}#trash`}
                target="_blank"
                rel="noopener noreferrer"
              >
                empty Trash in Gmail
              </a>
              . First check that Gmail shows {account}. Emptying Trash
              permanently deletes everything in it, and you can't undo after
              that. Then click Check Gmail to update this page.
            </>
          ) : (
            "No originals are in Trash."
          )}
        </p>
        <StorageBar
          savings={savings}
          stillInEmail={state.totals?.attachment_bytes ?? 0}
        />
      </section>
      {state.options && runs.some((run) => run.saved_in === folder) && (
        <SavedFiles options={state.options} folder={folder} />
      )}
      <WhereItGoes />
      <details className="trash-help">
        <summary>Why Gmail shows a deleted message</summary>
        <p>
          Gmail may show that a conversation has a deleted message. This is the
          original email in Trash. To restore it, use Undo on this page. If you
          move it out of Trash in Gmail instead, you will have both the original
          and the cleaned copy.
        </p>
      </details>

      <h2>History</h2>
      {failed && (
        <p className="problem" role="alert">
          Undo couldn't be started. The originals may no longer be in Trash.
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
                  {run.kept > 0 && `. ${count(run.kept)} not changed`}
                  {run.skipped > 0 && `. ${count(run.skipped)} skipped`}
                  {run.failed > 0 && (
                    <>
                      .{" "}
                      <span className="caution-text">
                        {count(run.failed)} couldn't be cleaned
                      </span>
                    </>
                  )}
                </p>
                {run.saved_in && run.saved_in !== folder && (
                  <p className="small path">Files saved in {run.saved_in}</p>
                )}
              </div>
              <strong className="run-size">
                {run.size > 0 && size(run.size)}
              </strong>
              <RunState run={run} />
              {run.can_undo > 0 && (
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
              Restore {emails(undoing?.can_undo ?? 0)}?
            </Heading>
            <p>
              The original emails will be moved out of Trash with their files,
              and the cleaned copies will be moved to Trash.{" "}
              {undoing && undoing.can_undo < undoing.in_trash
                ? `The other ${count(undoing.in_trash - undoing.can_undo)} were cleaned again later. To restore those, undo the later cleaning first.`
                : `The ${size(undoing?.waiting ?? 0)} will not be freed.`}
            </p>
            <LongWarning
              what="Undo"
              time={{
                seconds: (undoing?.can_undo ?? 0) * SECONDS_TO_UNDO,
                days: 1,
              }}
            />
            <div className="dialog-actions">
              <Button onPress={() => setUndoing(null)}>Cancel</Button>
              <Button
                className="primary"
                onPress={() => {
                  if (undoing) start(undoRun(undoing.id));
                  setUndoing(null);
                }}
              >
                Restore {emails(undoing?.can_undo ?? 0)}
              </Button>
            </div>
          </Dialog>
        </Modal>
      </ModalOverlay>
    </>
  );
}

/** Where all the storage taken by attachments is: freed, in Trash, or still in the email. */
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
      name: "In Trash",
      bytes: savings.in_trash,
      none: "None",
    },
    {
      key: "email",
      name: "Attachments in your email",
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
                {["failed", "skipped", "kept"].includes(email.state) &&
                email.reason
                  ? PROBLEMS[email.reason]
                  : whatChanged(email)}
                {email.saved && ". Saved to this computer"}
              </p>
              {email.reason === "check" && email.state !== "failed" && (
                <p className="problem">
                  The original was deleted in Gmail before the app checked the
                  cleaned copy, so the copy may be incomplete.
                  {email.state === "cleaned" && " Undo restores the original."}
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
            {email.state === "cleaned" && !email.cleaned_again ? (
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
                {email.state === "cleaned"
                  ? "Cleaned again later. Undo that cleaning first."
                  : EMAIL_STATES[email.state]}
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
  skipped: "Skipped",
  kept: "Not changed",
  freed: "Freed",
  undone: "Restored",
  restored: "Restored in Gmail",
};

/** "Removed: trip.pdf (2 MB)" or "Downsized: dog.jpg (2.4 MB to 310 KB)" */
function whatChanged(email: PastEmail): string {
  const files = email.files.map(
    (f) =>
      `${f.name || "unnamed file"} (${size(f.size)}${f.new_size == null ? "" : ` to ${size(f.new_size)}`})`,
  );
  return `${email.action === "downsize" ? "Downsized:" : "Removed:"} ${files.join(", ")}`;
}

function SavedFiles({ options, folder }: { options: Options; folder: string }) {
  const [failed, setFailed] = useState<string | null>(null);
  return (
    <div className="saved-files">
      <p>
        Saved files are in <Folder options={options} folder={folder} />.
      </p>
      <button
        type="button"
        className="small-button"
        onClick={() => {
          setFailed(null);
          openFolder().catch((error: unknown) =>
            setFailed(
              diskProblem(error) ??
                "The folder couldn't be opened. Check that the app is still running.",
            ),
          );
        }}
      >
        Open folder
      </button>
      {failed && (
        <p className="problem" role="alert">
          {failed}
        </p>
      )}
    </div>
  );
}

function RunState({ run }: { run: PastRun }) {
  if (run.ended === null)
    return <span className="run-state">Cleaning now</span>;
  if (run.in_trash > 0)
    return (
      <span className="run-state">
        Can undo{run.undo_until && ` until ${day(run.undo_until)}`}
      </span>
    );
  const [name, look] =
    run.cleaned === 0
      ? ["No changes", ""]
      : run.undone === run.cleaned
        ? ["Restored", ""]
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
