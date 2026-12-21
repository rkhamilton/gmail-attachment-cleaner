import {
  type RunEnded,
  type RunProgress,
  runSeen,
  stopRun,
} from "../api/client";
import { endedText, progressText } from "./runs";

/** Under the header on every page: a run's progress, then how it ended until that's dismissed. */
export function RunStatus({
  run,
  brief,
  ended,
  onHistory,
  onFailed,
}: {
  run: RunProgress | null;
  brief: boolean; // the Queue page says the rest itself
  ended: RunEnded | null;
  onHistory: () => void;
  onFailed: () => void;
}) {
  const through = run ? run.done + run.failed : 0;
  const over = run ? null : ended;
  return (
    <div className={run ? "run-status" : over ? "run-status ended" : ""}>
      {run && (
        <div
          className="run-bar"
          role="progressbar"
          aria-label={run.kind === "clean" ? "Cleaning emails" : "Undoing"}
          aria-valuemin={0}
          aria-valuemax={run.total}
          aria-valuenow={through}
        >
          <div style={{ width: `${(100 * through) / run.total}%` }} />
        </div>
      )}
      {run && !brief && (
        <p>
          <span>{progressText(run)}</span>
          {!run.stopping && (
            <button
              type="button"
              className="link-button"
              onClick={() => void stopRun().catch(() => {})}
            >
              {run.kind === "clean" ? "Stop the run" : "Stop undoing"}
            </button>
          )}
        </p>
      )}
      {/* Always in the page, so screen readers announce what appears in it. */}
      <div role="status" key="ended">
        {over && <p>{endedText(over)}</p>}
      </div>
      {over && (
        <div className="run-actions">
          {over.kind === "clean" && over.done > 0 && (
            <button type="button" className="link-button" onClick={onHistory}>
              View history
            </button>
          )}
          {over.kind === "clean" && over.failed > 0 && (
            <button type="button" className="link-button" onClick={onFailed}>
              Show failed emails
            </button>
          )}
          <button
            type="button"
            className="link-button"
            onClick={() => void runSeen().catch(() => {})}
          >
            Dismiss
          </button>
        </div>
      )}
    </div>
  );
}
