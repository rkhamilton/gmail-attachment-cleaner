import { useState } from "react";
import {
  type CarryOn,
  type RunEnded,
  type RunProgress,
  carryOn,
  dontCarryOn,
  runSeen,
  stopRun,
} from "../api/client";
import { Icon } from "../components/Icon";
import { count } from "../format";
import { emails } from "./marks";
import {
  diskProblem,
  ending,
  progressText,
  progressTitle,
  remainingText,
  through,
  tookText,
} from "./runs";

const NARROW = 1180; // where the card starts small, to cover less

/** In the corner of every page: a run's progress with Stop, then how it ended until that's dismissed. */
export function RunCard({
  run,
  suggest,
  next,
  ended,
  carryOn: rest,
  pageAsks,
  onCleaned,
  onDismiss,
  onShow,
}: {
  run: RunProgress | null; // null too where the page itself shows it
  suggest: boolean; // a lower daily limit, because Google slowed the app down
  next: number; // emails waiting for the next clean
  ended: RunEnded | null;
  carryOn: CarryOn | null; // what is left of a clean that did enough for a day, or was cut short
  pageAsks: boolean; // the page itself asks whether to resume
  onCleaned: (() => void) | null; // null when already there
  onDismiss: () => void;
  onShow: (status: "skipped" | "failed") => void;
}) {
  const [small, setSmall] = useState(() => window.innerWidth <= NARROW);
  // The question whether to resume says how it ended too.
  const asked = rest?.ask && ended?.ended === "interrupted";
  const result = ended && !asked && ending(ended, rest);
  const waiting = ended?.ended === "daily_limit" && rest !== null;
  return (
    <section className="run-card-area" aria-label="Cleaning">
      {run && (
        <div className={small ? "run-card compact" : "run-card"}>
          <div className="run-card-head">
            <h2>{small ? shortText(run) : progressTitle(run)}</h2>
            {small && <StopButton run={run} />}
            <SizeButton small={small} onSmall={setSmall} />
          </div>
          <RunBar run={run} />
          {!small && (
            <>
              <p>{progressText(run, suggest)}</p>
              <p className="small">
                You can close this tab, but keep the app running.
                {run.kind === "clean" &&
                  next > 0 &&
                  ` Next cleaning: ${emails(next)}.`}
              </p>
              <StopButton run={run} />
            </>
          )}
        </div>
      )}
      {/* Always in the page, so screen readers announce what appears in it. */}
      <div role="status">
        {result && (
          <div
            className={["run-card", result.warn && "warn", small && "compact"]
              .filter(Boolean)
              .join(" ")}
          >
            <div className="run-card-head">
              <Icon name={result.warn ? "warning" : "check"} size={20} />
              <h2>{result.title}</h2>
              {small && <SizeButton small onSmall={setSmall} />}
              <button
                type="button"
                className="icon-button"
                aria-label="Dismiss"
                onClick={onDismiss}
              >
                <Icon name="close" />
              </button>
            </div>
            {!small && result.text && <p>{result.text}</p>}
            {!small && ended.seconds != null && (
              <p className="small">{tookText(ended.seconds)}</p>
            )}
            {!small &&
              ended.kind === "clean" &&
              (ended.failed > 0 ||
                ended.skipped > 0 ||
                onCleaned ||
                waiting) && (
                <div className="run-card-actions">
                  {waiting && <DontCarryOn />}
                  {(["failed", "skipped"] as const).map(
                    (status) =>
                      ended[status] > 0 && (
                        <button
                          key={status}
                          type="button"
                          onClick={() => onShow(status)}
                        >
                          View {status}{" "}
                          {ended[status] === 1 ? "email" : "emails"}
                        </button>
                      ),
                  )}
                  {ended.done > 0 && onCleaned && (
                    <button
                      type="button"
                      className={ended.failed > 0 ? "quiet" : ""}
                      onClick={onCleaned}
                    >
                      View cleaned emails
                    </button>
                  )}
                </div>
              )}
          </div>
        )}
        {rest?.ask && !run && !result && !pageAsks && (
          <AskToCarryOn look="run-card" rest={rest} ended={ended} />
        )}
      </div>
    </section>
  );
}

/**
 * Closing the app cut a clean short, or it was closed when a clean was to resume. Opening the app never
 * changes Gmail by itself, so it asks until the person answers.
 */
export function AskToCarryOn({
  look,
  rest,
  ended,
}: {
  look: string;
  rest: CarryOn;
  ended: RunEnded | null;
}) {
  const [failed, setFailed] = useState<string | null>(null);
  const justNow = ended?.ended === "interrupted" ? ended : null;
  return (
    <div className={look}>
      <div className="run-card-head">
        <Icon name="clock" size={20} />
        <h2>Resume cleaning?</h2>
      </div>
      <p>{remainingText(rest, justNow)}</p>
      {failed && (
        <p className="problem" role="alert">
          {failed}
        </p>
      )}
      <div className="run-card-actions">
        <button
          type="button"
          className="primary"
          onClick={() => {
            setFailed(null);
            carryOn().catch((error: unknown) =>
              setFailed(
                diskProblem(error) ??
                  "Cleaning couldn't be started. Check that the app is still running, then try again.",
              ),
            );
          }}
        >
          Resume
        </button>
        <DontCarryOn
          onDone={() => {
            // Or how it ended would show again, now without the question.
            if (justNow) void runSeen().catch(() => {});
          }}
        />
      </div>
    </div>
  );
}

function DontCarryOn({ onDone }: { onDone?: () => void }) {
  return (
    <button
      type="button"
      onClick={() => void dontCarryOn().then(onDone, () => {})}
    >
      Don't resume
    </button>
  );
}

function SizeButton({
  small,
  onSmall,
}: {
  small: boolean;
  onSmall: (small: boolean) => void;
}) {
  const name = small ? "Show cleaning details" : "Hide cleaning details";
  return (
    <button
      type="button"
      className="icon-button"
      aria-label={name}
      title={name}
      onClick={() => onSmall(!small)}
    >
      <Icon name={small ? "up" : "shrink"} />
    </button>
  );
}

export function RunBar({ run }: { run: RunProgress }) {
  return (
    <div
      className="progress"
      role="progressbar"
      aria-label={progressTitle(run)}
      aria-valuemin={0}
      aria-valuemax={run.total}
      aria-valuenow={through(run)}
    >
      <div style={{ width: `${(100 * through(run)) / run.total}%` }} />
    </div>
  );
}

export function StopButton({ run }: { run: RunProgress }) {
  return (
    <button
      type="button"
      className="stop"
      aria-disabled={run.stopping} // not `disabled`, which would lose the keyboard's place
      onClick={() => {
        if (!run.stopping) void stopRun().catch(() => {});
      }}
    >
      {run.stopping
        ? "Stopping…"
        : run.kind === "clean"
          ? "Stop cleaning"
          : "Stop undoing"}
    </button>
  );
}

function shortText(run: RunProgress): string {
  if (run.stopping || run.phase !== "working") return progressTitle(run);
  return `${count(through(run))} of ${count(run.total)}`;
}
