import { useState } from "react";
import {
  Button,
  Dialog,
  Heading,
  Modal,
  ModalOverlay,
} from "react-aria-components";
import {
  type AppState,
  type Queue,
  type RunProgress,
  dontCarryOn,
  runQueue,
} from "../api/client";
import { Icon } from "../components/Icon";
import { count, day, size } from "../format";
import { CleaningOptions, Folder } from "./CleaningOptions";
import { emails, queued } from "./marks";
import { RunBar, StopButton } from "./RunCard";
import {
  carryOnText,
  diskProblem,
  progressText,
  progressTitle,
  takes,
} from "./runs";
import { WhereItGoes } from "./WhereItGoes";

const DAYS_IN_TRASH = 30;

/** Above the emails ready to clean: exactly the work Clean will do. While it runs, its progress. */
export function ReadySummary({
  state,
  queue,
  run,
}: {
  state: AppState;
  queue: Queue; // without the emails being cleaned now
  run: RunProgress | null;
}) {
  const [confirming, setConfirming] = useState(false);
  const undoing = state.run?.kind === "undo"; // so nothing else can start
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
  const about = queue.downsize > 0 ? "about " : "";
  return (
    <section className="card ready" aria-label="Ready to clean">
      {state.carry_on && !state.carry_on.ask && (
        <p className="carry-on">
          <Icon name="clock" size={20} />
          <span>{carryOnText(state.carry_on)}</span>
          <button
            type="button"
            className="small-button"
            onClick={() => void dontCarryOn().catch(() => {})}
          >
            Don't carry on
          </button>
        </p>
      )}
      <div className="ready-top">
        <div>
          <p className="figure">
            {emails(n)}, {about}
            {size(queue.frees)}
          </p>
          <p>
            {undoing
              ? "You can clean these when the undo in progress finishes."
              : `Nothing has changed in Gmail yet. Cleaning takes ${takes(queue)}.`}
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
      <CleaningOptions state={state} queue={queue} />
      <Confirm
        state={state}
        queue={queue}
        open={confirming}
        onOpen={setConfirming}
      />
    </section>
  );
}

function Confirm({
  state,
  queue,
  open,
  onOpen,
}: {
  state: AppState;
  queue: Queue;
  open: boolean;
  onOpen: (open: boolean) => void;
}) {
  const [failed, setFailed] = useState<string | null>(null);
  const n = queued(queue);
  const [back] = useState(
    () => new Date(Date.now() + DAYS_IN_TRASH * 86_400_000),
  );
  const start = () => {
    setFailed(null);
    runQueue().then(
      () => onOpen(false),
      (error: unknown) =>
        setFailed(
          diskProblem(error) ??
            "Cleaning couldn't be started. Check that the app is still running, then try again.",
        ),
    );
  };
  return (
    <ModalOverlay
      isOpen={open}
      onOpenChange={(open) => {
        setFailed(null);
        onOpen(open);
      }}
    >
      <Modal className="react-aria-Modal wide">
        <Dialog role="alertdialog">
          <Heading slot="title">{question(queue)}</Heading>
          <WhereItGoes />
          <ul className="points">
            <li>
              <Icon name="undo" size={20} />
              <span>You can undo this for 30 days, from the Cleaned page.</span>
            </li>
            <li>
              {state.options?.save ? (
                <>
                  <Icon name="check" size={20} />
                  <span>
                    <strong>The files are saved to this computer first</strong>,
                    in{" "}
                    <Folder
                      options={state.options}
                      folder={state.save_folder ?? ""}
                    />
                    .
                  </span>
                </>
              ) : (
                <>
                  <Icon name="warning" size={20} />
                  <span>
                    <strong>
                      {queue.remove
                        ? "The files aren't saved to this computer."
                        : "The full-size pictures aren't saved to this computer."}
                    </strong>{" "}
                    After 30 days they're gone for good.
                  </span>
                </>
              )}
            </li>
            <li>
              <Icon name="clock" size={20} />
              <span>
                It takes {takes(queue)}.{" "}
                {queue.days > 1 &&
                  "Each day it carries on by itself, if the app is open and the computer is awake. "}
                You can stop at any time: emails already cleaned stay cleaned,
                and the rest stay in Ready to clean.
              </span>
            </li>
            <li>
              <Icon name="trash" size={20} />
              <span>
                When {n === 1 ? "it's" : `all ${count(n)} emails are`} cleaned,{" "}
                {queue.downsize > 0 && "about "}
                {size(queue.frees)} is on its way back.{" "}
                {queue.days > 1
                  ? "You get the space 30 days after each email is cleaned, when Gmail deletes the original from Trash."
                  : `You get the space by ${day(back)}, when Gmail deletes the originals from Trash.`}
              </span>
            </li>
          </ul>
          {failed && (
            <p className="problem" role="alert">
              {failed}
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

function question({ remove, downsize }: Queue): string {
  if (!downsize) return `Remove the files from ${emails(remove)}?`;
  if (!remove) return `Make the pictures in ${emails(downsize)} smaller?`;
  return `Remove the files from ${emails(remove)}, and make the pictures in ${emails(downsize)} smaller?`;
}
