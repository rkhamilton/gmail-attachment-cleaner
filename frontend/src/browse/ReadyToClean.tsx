import { useState } from "react";
import {
  Button,
  Dialog,
  Heading,
  Modal,
  ModalOverlay,
} from "react-aria-components";
import { type Queue, type RunProgress, runQueue } from "../api/client";
import { Icon } from "../components/Icon";
import { count, day, duration, size } from "../format";
import { emails, queued } from "./marks";
import { RunBar, StopButton } from "./RunCard";
import { progressText, progressTitle } from "./runs";
import { WhereItGoes } from "./WhereItGoes";

const SECONDS_EACH = 1.8; // at the pace Google allows, one email takes at least 1.5
const DAYS_IN_TRASH = 30;

/** Above the emails ready to clean: exactly the work Clean will do. While it runs, its progress. */
export function ReadySummary({
  queue,
  run,
  undoing,
}: {
  queue: Queue; // without the emails being cleaned now
  run: RunProgress | null;
  undoing: boolean; // so nothing else can start
}) {
  const [confirming, setConfirming] = useState(false);
  const n = queued(queue);
  if (run) {
    return (
      <>
        <section className="card ready" aria-label="Cleaning now">
          <div className="ready-top">
            <div>
              <h2>{progressTitle(run)}</h2>
              <p>{progressText(run)}</p>
            </div>
            <StopButton run={run} />
          </div>
          <RunBar run={run} />
          <p className="small">
            You can close this tab, but leave the app running.
            {n === 0 && " Emails you choose now wait for the next clean."}
          </p>
        </section>
        {n > 0 && (
          <div className="title">
            <h2>Marked for next time</h2>
            <span className="title-count">
              {emails(n)}, {size(queue.frees)}
            </span>
          </div>
        )}
      </>
    );
  }
  if (n === 0) return null;
  return (
    <section className="card ready" aria-label="Ready to clean">
      <div className="ready-top">
        <div>
          <p className="figure">
            {emails(n)}, {size(queue.frees)}
          </p>
          <p>
            {undoing
              ? "You can clean these when the undo in progress finishes."
              : `Nothing has changed in Gmail yet. Cleaning takes ${duration(n * SECONDS_EACH)}.`}
          </p>
        </div>
        <button
          type="button"
          className="primary"
          disabled={undoing}
          onClick={() => setConfirming(true)}
        >
          Clean {emails(n)}
        </button>
      </div>
      <p className="caution">
        <Icon name="warning" size={20} />
        <span>
          <strong>The files aren't saved to this computer.</strong> If you want
          to keep one, open the email in Gmail and save it before you clean.
        </span>
      </p>
      <Confirm queue={queue} open={confirming} onOpen={setConfirming} />
    </section>
  );
}

function Confirm({
  queue,
  open,
  onOpen,
}: {
  queue: Queue;
  open: boolean;
  onOpen: (open: boolean) => void;
}) {
  const [failed, setFailed] = useState(false);
  const n = queued(queue);
  const [back] = useState(
    () => new Date(Date.now() + DAYS_IN_TRASH * 86_400_000),
  );
  const start = () => {
    setFailed(false);
    runQueue().then(
      () => onOpen(false),
      () => setFailed(true),
    );
  };
  return (
    <ModalOverlay
      isOpen={open}
      onOpenChange={(open) => {
        setFailed(false);
        onOpen(open);
      }}
    >
      <Modal className="react-aria-Modal wide">
        <Dialog role="alertdialog">
          <Heading slot="title">Remove the files from {emails(n)}?</Heading>
          <WhereItGoes />
          <ul className="points">
            <li>
              <Icon name="undo" size={20} />
              <span>You can undo this for 30 days, from the Cleaned page.</span>
            </li>
            <li>
              <Icon name="warning" size={20} />
              <span>
                <strong>The files aren't saved to this computer.</strong> After
                30 days they're gone for good.
              </span>
            </li>
            <li>
              <Icon name="clock" size={20} />
              <span>
                It takes {duration(n * SECONDS_EACH)}. You can stop at any time:
                emails already cleaned stay cleaned, and the rest stay in Ready
                to clean.
              </span>
            </li>
            <li>
              <Icon name="trash" size={20} />
              <span>
                When {n === 1 ? "it's" : `all ${count(n)} emails are`} cleaned,{" "}
                {size(queue.frees)} is on its way back. You get the space by{" "}
                {day(back)}, when Gmail deletes the originals from Trash.
              </span>
            </li>
          </ul>
          {failed && (
            <p className="problem" role="alert">
              Cleaning couldn't be started. Check that the app is still running,
              then try again.
            </p>
          )}
          <div className="dialog-actions">
            <Button slot="close" autoFocus>
              Cancel
            </Button>
            <Button className="primary" onPress={start}>
              Clean {emails(n)}
            </Button>
          </div>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
