import { useState } from "react";
import {
  Button,
  Dialog,
  Heading,
  Modal,
  ModalOverlay,
} from "react-aria-components";
import { type Queue, type RunProgress, runQueue, stopRun } from "../api/client";
import { count, duration, size } from "../format";
import { emails, toFree } from "./marks";
import { progressText } from "./runs";

const SECONDS_EACH = 1.8; // at the pace Google allows, one email takes at least 1.5

/** The whole queue in one line, with Run queue: exactly the work it will do. While it runs, its progress. */
export function QueueBanner({
  queue,
  run,
  undoing,
  allowed,
}: {
  queue: Queue;
  run: RunProgress | null;
  undoing: boolean; // so nothing else can start
  allowed: boolean;
}) {
  const [confirming, setConfirming] = useState(false);
  const queued = queue.remove + queue.downsize;
  return (
    <section className="queue-banner" aria-label="The queue">
      <div className="queue-banner-text">
        {run ? (
          <>
            <p className="queue-banner-title">{progressText(run)}</p>
            <p>
              You can keep using the app. Emails you mark now wait for the next
              run.
            </p>
          </>
        ) : (
          <>
            <p className="queue-banner-title">
              {emails(queued)}, {toFree(queue)}
            </p>
            <p>
              Nothing changes in Gmail until you run the queue. Mark an email
              Keep or Unreviewed to take it out.
            </p>
          </>
        )}
      </div>
      {run ? (
        <button
          type="button"
          disabled={run.stopping}
          onClick={() => void stopRun().catch(() => {})}
        >
          {run.stopping ? "Stopping…" : "Stop"}
        </button>
      ) : (
        <button
          type="button"
          className="primary"
          disabled={!allowed || undoing}
          onClick={() => setConfirming(true)}
        >
          {!allowed
            ? "Run queue (coming soon)"
            : undoing
              ? "Run queue (after undoing)"
              : "Run queue"}
        </button>
      )}
      <Confirm queue={queue} open={confirming && !run} onOpen={setConfirming} />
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
      <Modal className="react-aria-Modal confirm">
        <Dialog role="alertdialog">
          <Heading slot="title">
            Remove the attachments from {emails(queue.remove)}?
          </Heading>
          <ul>
            <li>
              Each email keeps its text, date, sender, labels and conversation.
              A note in it lists what was removed.
            </li>
            <li>
              The original emails, with their attachments, go to Gmail's Trash.
              Gmail deletes them for good after 30 days. Until then you can
              undo.
            </li>
            <li>
              <strong>Attachments aren't saved to this computer.</strong> Open
              any you want to keep first.
            </li>
            <li>
              This frees {size(queue.frees)}, once the originals are deleted
              from Trash.
            </li>
            <li>
              It takes {duration(queue.remove * SECONDS_EACH)}. You can keep
              using the app, or stop at any time.
            </li>
          </ul>
          {failed && (
            <p className="problem" role="alert">
              The run couldn't be started. Check that the app is still running,
              then try again.
            </p>
          )}
          <div className="actions">
            <Button slot="close">Cancel</Button>
            <Button className="primary" onPress={start}>
              Clean {count(queue.remove)}{" "}
              {queue.remove === 1 ? "email" : "emails"}
            </Button>
          </div>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
