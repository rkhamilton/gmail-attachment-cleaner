import { useState } from "react";
import {
  type CarryOn,
  type RunEnded,
  type RunProgress,
  carryOn,
  dontCarryOn,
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
  tookText,
} from "./runs";

const NARROW = 1180; // where the card starts small, to cover less

/** In the corner of every page: a run's progress with Stop, then how it ended until that's dismissed. */
export function RunCard({
  run,
  next,
  ended,
  carryOn: rest,
  onCleaned,
  onDismiss,
  onFailed,
}: {
  run: RunProgress | null; // null too where the page itself shows it
  next: number; // emails waiting for the next clean
  ended: RunEnded | null;
  carryOn: CarryOn | null; // what is left of a clean that has done enough for a day
  onCleaned: (() => void) | null; // null when already there
  onDismiss: () => void;
  onFailed: () => void;
}) {
  const [small, setSmall] = useState(() => window.innerWidth <= NARROW);
  const result = ended && ending(ended, rest);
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
              <p>{progressText(run)}</p>
              <p className="small">
                You can close this tab, but leave the app running.
                {run.kind === "clean" &&
                  next > 0 &&
                  ` ${emails(next)} ${next === 1 ? "is" : "are"} marked for next time.`}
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
              (ended.failed > 0 || onCleaned || waiting) && (
                <div className="run-card-actions">
                  {waiting && <DontCarryOn />}
                  {ended.failed > 0 && (
                    <button type="button" onClick={onFailed}>
                      See the{" "}
                      {ended.failed === 1 ? "email" : emails(ended.failed)}
                    </button>
                  )}
                  {ended.done > 0 && onCleaned && (
                    <button
                      type="button"
                      className={ended.failed > 0 ? "quiet" : ""}
                      onClick={onCleaned}
                    >
                      {ended.failed > 0
                        ? "See the rest"
                        : "See what was cleaned"}
                    </button>
                  )}
                </div>
              )}
          </div>
        )}
        {rest?.ask && !run && !result && <AskToCarryOn rest={rest} />}
      </div>
    </section>
  );
}

/** The time to carry on passed while the app was closed. Opening the app never changes Gmail by itself. */
function AskToCarryOn({ rest }: { rest: CarryOn }) {
  const [failed, setFailed] = useState<string | null>(null);
  return (
    <div className="run-card">
      <div className="run-card-head">
        <Icon name="clock" size={20} />
        <h2>Carry on cleaning?</h2>
      </div>
      <p>
        {emails(rest.emails)} {rest.emails === 1 ? "is" : "are"} left from your
        last clean. The app was closed when it was time to carry on.
      </p>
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
          Carry on
        </button>
        <DontCarryOn />
      </div>
    </div>
  );
}

function DontCarryOn() {
  return (
    <button type="button" onClick={() => void dontCarryOn().catch(() => {})}>
      Don't carry on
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
  const through = run.done + run.failed;
  return (
    <div
      className="progress"
      role="progressbar"
      aria-label={progressTitle(run)}
      aria-valuemin={0}
      aria-valuemax={run.total}
      aria-valuenow={through}
    >
      <div style={{ width: `${(100 * through) / run.total}%` }} />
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
  return `${count(run.done + run.failed)} of ${count(run.total)}`;
}
