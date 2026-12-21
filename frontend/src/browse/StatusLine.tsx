import { type AppState, checkForNewEmails, isScanProblem } from "../api/client";
import { count, when } from "../format";
import { ScanProblem } from "../screens/ScanProblem";

/** The line under the header: a scan's progress, a problem or pause, or when the app last checked. */
export function StatusLine({ state }: { state: AppState }) {
  const progress = state.scan;
  if (isScanProblem(progress)) {
    return (
      <div className="status-line">
        <ScanProblem progress={progress} />
      </div>
    );
  }
  if (state.paused_until) {
    return (
      <div className="status-line">
        <p className="note" role="status">
          Gmail has asked the app to pause for a while. To keep your account
          safe, pictures and message text fill in again{" "}
          {when(state.paused_until)}. Everything already shown stays.
        </p>
      </div>
    );
  }
  if (progress) {
    return (
      <div className="status-line" aria-live="polite">
        <p>
          Checking for new emails…{" "}
          {progress.phase === "checking" && progress.total != null
            ? `${count(progress.checked)} of ${count(progress.total)} checked.`
            : ""}
        </p>
      </div>
    );
  }
  return (
    <div className="status-line">
      {state.thumbnails_resume && (
        <p className="note" role="status">
          The app has downloaded a lot of pictures today. To keep your account
          safe, new pictures show without a thumbnail until{" "}
          {when(state.thumbnails_resume)}. You can still open them.
        </p>
      )}
      <p>
        {state.totals?.last_checked &&
          `Last checked ${when(state.totals.last_checked)}. `}
        <button
          type="button"
          className="link-button"
          onClick={() => void checkForNewEmails()}
        >
          Check for new emails
        </button>
      </p>
    </div>
  );
}
