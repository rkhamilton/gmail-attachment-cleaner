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
import { day, size } from "../format";
import { CleaningOptions, Folder } from "./CleaningOptions";
import { DailyLimit } from "./DailyLimit";
import { LongWarning } from "./LongWarning";
import { emails, queued } from "./marks";
import { AskToCarryOn, RunBar, StopButton } from "./RunCard";
import {
  carryOnText,
  diskProblem,
  isLong,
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
          {run.phase === "paused" && !state.paused_until && (
            <DailyLimit state={state} />
          )}
          <p className="small">
            You can close this tab, but keep the app running.
            {n === 0 &&
              " Emails you add now will be included in the next cleaning."}
          </p>
        </section>
        {n > 0 && (
          <div className="title">
            <h2>Next cleaning</h2>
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
  const summary = (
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
            Don't resume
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
              ? "You can clean these emails after the current undo finishes."
              : `No changes have been made in Gmail yet.${isLong(queue) ? "" : ` Cleaning takes ${takes(queue)}.`}`}
          </p>
        </div>
        <button
          type="button"
          className={state.carry_on?.ask ? "" : "primary"} // or Resume is
          disabled={undoing}
          onClick={() => setConfirming(true)}
        >
          Clean {emails(n)}
        </button>
      </div>
      <LongWarning what="Cleaning" time={queue} limits={state.limits} />
      <CleaningOptions state={state} queue={queue} />
      <Confirm
        state={state}
        queue={queue}
        open={confirming}
        onOpen={setConfirming}
      />
    </section>
  );
  return (
    <>
      {state.carry_on?.ask && !undoing && (
        <AskToCarryOn
          look="card resume"
          rest={state.carry_on}
          ended={state.run_ended ?? null}
        />
      )}
      {summary}
    </>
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
          <LongWarning what="Cleaning" time={queue} limits={state.limits} />
          <WhereItGoes />
          <ul className="points">
            <li>
              <Icon name="undo" size={20} />
              <span>
                You can undo this for up to 30 days on the Cleaned page.
              </span>
            </li>
            <li>
              {state.options?.save ? (
                <>
                  <Icon name="check" size={20} />
                  <span>
                    <strong>
                      The files will be saved to this computer first
                    </strong>
                    , in{" "}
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
                        ? "The files will not be saved to this computer."
                        : "The original photos and videos will not be saved to this computer."}
                    </strong>{" "}
                    They will be permanently deleted after 30 days.
                  </span>
                </>
              )}
            </li>
            <li>
              <Icon name="clock" size={20} />
              <span>
                {!isLong(queue) && `Cleaning takes ${takes(queue)}. `}
                You can stop at any time. The remaining emails will not be
                changed.
              </span>
            </li>
            <li>
              <Icon name="trash" size={20} />
              <span>
                This will free {queue.downsize > 0 && "about "}
                {size(queue.frees)}
                {queue.days > 1
                  ? ". The space is freed 30 days after each email is cleaned."
                  : ` by ${day(back)}.`}
                {queue.adds > 0 &&
                  ` Until Trash is emptied, this uses about ${size(queue.adds)} more storage.`}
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
  if (!remove) return `Downsize ${emails(downsize)}?`;
  return `Remove the files from ${emails(remove)}, and downsize ${emails(downsize)}?`;
}
