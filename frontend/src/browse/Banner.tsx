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
        Gmail asked the app to slow down. To protect your account, new pictures
        and message text will not load until {when(state.paused_until)}. You can
        continue choosing emails.
      </Limit>
    );
  }
  if (state.thumbnails_resume) {
    return (
      <Limit>
        The app has reached its daily limit for thumbnails, which protects your
        account. New thumbnails will not load automatically until{" "}
        {when(state.thumbnails_resume)}. To load one, click it.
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

/**
 * Beside a page's title: when the app last checked Gmail, and checking again. It finds new emails, and
 * which originals have left Trash.
 */
export function Checked({ state }: { state: AppState }) {
  const { scan, totals } = state;
  if (isScanProblem(scan) || state.paused_until) return null; // the banner says it
  if (scan) {
    return (
      <span className="checked" aria-live="polite">
        Checking Gmail…{" "}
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
        className="small-button"
        title="Check Gmail for new emails and changes in Trash"
        onClick={() => void checkForNewEmails()}
      >
        <Icon name="refresh" />
        Check Gmail
      </button>
    </span>
  );
}
