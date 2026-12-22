import type { ReactNode } from "react";
import { type AppState, checkForNewEmails, isScanProblem } from "../api/client";
import { Icon } from "../components/Icon";
import { count, when } from "../format";
import { ScanProblem } from "../screens/ScanProblem";

/** Under the header, only when something is limited or needs the person. It leaves when that's over. */
export function Banner({ state }: { state: AppState }) {
  if (isScanProblem(state.scan)) {
    return (
      <div className="banner">
        <Icon name="warning" size={20} />
        <ScanProblem progress={state.scan} />
      </div>
    );
  }
  if (state.paused_until) {
    return (
      <Limit>
        Gmail has asked the app to pause for a while. To keep your account safe,
        pictures and message text fill in again {when(state.paused_until)}.
        Everything already shown stays, and you can keep choosing emails.
      </Limit>
    );
  }
  if (state.thumbnails_resume) {
    return (
      <Limit>
        The app has downloaded a lot of pictures today. To keep your account
        safe, new pictures show without a thumbnail until{" "}
        {when(state.thumbnails_resume)}. You can still open them.
      </Limit>
    );
  }
  return null;
}

function Limit({ children }: { children: ReactNode }) {
  return (
    <div className="banner">
      <Icon name="warning" size={20} />
      <p role="status">{children}</p>
    </div>
  );
}

/** Beside the list's title: when the app last looked for new emails, and looking again. */
export function Checked({ state }: { state: AppState }) {
  const { scan, totals } = state;
  if (isScanProblem(scan) || state.paused_until) return null; // the banner says it
  if (scan) {
    return (
      <span className="checked" aria-live="polite">
        Checking for new emails…{" "}
        {scan.phase === "checking" &&
          scan.total != null &&
          `${count(scan.checked)} of ${count(scan.total)}`}
      </span>
    );
  }
  return (
    <span className="checked">
      {totals?.last_checked && `Checked ${when(totals.last_checked)}`}
      <button
        type="button"
        className="icon-button"
        aria-label="Check for new emails"
        title="Check for new emails"
        onClick={() => void checkForNewEmails()}
      >
        <Icon name="refresh" />
      </button>
    </span>
  );
}
