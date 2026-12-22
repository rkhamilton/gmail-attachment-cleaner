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
import { count, shortDate, size, when, took } from "../format";
import { emails, PROBLEMS } from "./marks";
import { BackToReview } from "./Navigation";

/** What past runs did, and undoing them while the originals are still in Trash. */
export function History({
  account,
  savings,
  busy,
  onBack,
}: {
  account: string;
  savings: Savings;
  busy: boolean; // a run or an undo is in progress, so nothing else can start
  onBack: () => void;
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

  return (
    <div className="history">
      <BackToReview onClick={onBack} />
      <h1>History</h1>
      <dl className="savings">
        <div>
          <dt>Saved so far</dt>
          <dd>{size(savings.freed)}</dd>
        </div>
        <div>
          <dt>Originals in Trash</dt>
          <dd>{size(savings.in_trash)}</dd>
        </div>
        <div>
          <dt>Emails cleaned</dt>
          <dd>{count(savings.emails)}</dd>
        </div>
      </dl>
      {savings.in_trash > 0 && (
        <div className="note">
          <p>
            <strong>
              Your emails are still where they were in Gmail, without their
              attachments.
            </strong>{" "}
            The originals are in Trash for 30 days, so Gmail may mention a
            deleted message in their conversations. To get one back, use Undo
            here: moving it out of Trash yourself leaves you with both.
          </p>
          <p>
            The space is freed when Gmail deletes the originals. To free it now,{" "}
            <a
              href={`https://mail.google.com/mail/?authuser=${encodeURIComponent(account)}#trash`}
              target="_blank"
              rel="noopener noreferrer"
            >
              empty Trash in Gmail
            </a>
            . That deletes everything in Trash for good, and you can't undo
            after that.
          </p>
        </div>
      )}
      {failed && (
        <p className="problem" role="alert">
          The undo couldn't be started. The originals may have left Trash
          already.
        </p>
      )}
      {runs?.length === 0 && (
        <p className="hint">
          Nothing has been cleaned yet. Each time you run the queue, it's listed
          here.
        </p>
      )}
      {!!runs?.length && (
        <ul className="runs">
          {runs.map((run) => (
            <li key={run.id} className="run">
              <div className="run-head">
                <button
                  type="button"
                  className="run-open"
                  aria-expanded={open === run.id}
                  onClick={() => setOpen(open === run.id ? null : run.id)}
                >
                  <span aria-hidden="true">{open === run.id ? "▾" : "▸"}</span>
                  <span className="run-date">
                    {capital(when(run.started_at))}
                  </span>
                </button>
                <span>
                  {emails(run.cleaned)} cleaned
                  {run.failed > 0 && `, ${count(run.failed)} failed`}
                  {run.seconds != null && `, in ${took(run.seconds)}`}
                </span>
                <span className="run-size">{size(run.size)}</span>
                <span className={`badge badge-run-${runState(run).key}`}>
                  {runState(run).label}
                </span>
                {run.in_trash > 0 && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => setUndoing(run)}
                  >
                    Undo run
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
      )}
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
              The originals come out of Trash with their attachments, and the
              cleaned copies go to Trash. The space they freed is used again.
            </p>
            <div className="actions">
              <Button onPress={() => setUndoing(null)}>Cancel</Button>
              <Button
                className="primary"
                onPress={() => {
                  if (undoing) start(undoRun(undoing.id));
                  setUndoing(null);
                }}
              >
                Put back
              </Button>
            </div>
          </Dialog>
        </Modal>
      </ModalOverlay>
    </div>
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
    <>
      <ul className="run-emails">
        {found.map((email) => (
          <li key={email.id}>
            <div className="run-email">
              <span className="run-email-who">
                {email.sender_name || email.sender_address}
              </span>
              <span className="run-email-subject">
                {email.subject || "(no subject)"}
              </span>
              <span className="run-email-date">{shortDate(email.date)}</span>
              <a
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
                  disabled={busy}
                  aria-label={`Undo “${email.subject || "No subject"}”`}
                  title={
                    email.undo_until
                      ? `You can undo this until about ${shortDate(email.undo_until)}`
                      : undefined
                  }
                  onClick={() => onUndo(email)}
                >
                  Undo
                </button>
              ) : (
                <span className="run-email-state">
                  {EMAIL_STATES[email.state]}
                </span>
              )}
            </div>
            <p>
              {email.state === "failed" && email.reason
                ? PROBLEMS[email.reason]
                : `Removed ${email.files.map((f) => `${f.name || "unnamed file"} (${size(f.size)})`).join(", ")}`}
            </p>
            {email.reason === "check" && email.state !== "failed" && (
              <p className="problem">
                The original was deleted in Gmail before the app had checked
                this copy, so the copy may be incomplete.
                {email.state === "cleaned" && " Undo brings the original back."}
              </p>
            )}
          </li>
        ))}
      </ul>
      {more && (
        <button
          type="button"
          className="link-button"
          onClick={() => setPages(pages + 1)}
        >
          Show more
        </button>
      )}
    </>
  );
}

const EMAIL_STATES: Partial<Record<PastEmail["state"], string>> = {
  failed: "Failed",
  freed: "Freed",
  undone: "Undone",
  restored: "Put back in Gmail",
};

function runState(run: PastRun): { key: string; label: string } {
  if (run.ended === null) return { key: "trash", label: "Running" };
  if (run.in_trash > 0) return { key: "trash", label: "Can undo" };
  if (run.cleaned === 0) return { key: "undone", label: "Nothing changed" };
  if (run.undone === run.cleaned) return { key: "undone", label: "Undone" };
  return { key: "freed", label: "Freed" };
}

function capital(text: string): string {
  return (text.charAt(0).toUpperCase() + text.slice(1)).replace(/^On /, "");
}
