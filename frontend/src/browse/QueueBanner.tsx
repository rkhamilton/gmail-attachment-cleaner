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
}: {
  queue: Queue;
  run: RunProgress | null;
  undoing: boolean; // so nothing else can start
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
          {run.stopping ? "Stopping…" : "Stop the run"}
        </button>
      ) : (
        <button
          type="button"
          className="primary"
          disabled={undoing}
          onClick={() => setConfirming(true)}
        >
          {undoing ? "Run queue (after undoing)" : "Run queue"}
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
              Each email is replaced by a copy without its attachments. The copy
              has the same text, date, sender, labels and conversation, and a
              note of what was removed.
            </li>
            <li>
              The original goes to Gmail's Trash. So for 30 days Gmail has both:
              the copy where the email was, and the original in Trash in case
              you want to undo. Then Gmail deletes the original for good.
            </li>
            <li>
              <strong>Attachments aren't saved to this computer.</strong> Open
              any you want to keep first.
            </li>
            <li>
              This frees {size(queue.frees)}, once Gmail deletes the originals
              from Trash.
            </li>
            <li>
              It takes {duration(queue.remove * SECONDS_EACH)} and runs in the
              background. You can keep using the app or close this tab, but keep
              the app itself running. If you stop, the emails not yet cleaned
              stay in the Queue.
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
