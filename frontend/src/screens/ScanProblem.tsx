import { Button } from "react-aria-components";
import {
  INTERCEPTED,
  type ScanProgress,
  checkForNewEmails,
} from "../api/client";
import { ProblemReport } from "../components/ProblemReport";
import { when } from "../format";

/** What stopped a scan, if anything, and a way to try again where that's safe. */
export function ScanProblem({ progress }: { progress: ScanProgress | null }) {
  switch (progress?.phase) {
    case "paused":
      // No "Try now": asking Gmail again before the pause ends could keep the account limited longer.
      return (
        <p role="status">
          Gmail asked the app to slow down. To protect your account, the app
          will try again {progress.retry_at ? when(progress.retry_at) : "later"}
          . Restarting the app does not change this.
        </p>
      );
    case "offline":
      return (
        <Problem action="Try now">
          Can't reach Gmail. Check your internet connection. The app will try
          again in 1 minute.
        </Problem>
      );
    case "intercepted":
      return (
        <Problem action="Try now">
          {INTERCEPTED} The app will try again in 1 minute.
        </Problem>
      );
    case "all_mail_hidden":
      return (
        <Problem action="Try again">
          Gmail isn't letting the app see all your emails. In Gmail on the web,
          open Settings, then See all settings, then Labels. Next to All Mail,
          tick Show in IMAP. Then click Try again.
        </Problem>
      );
    case "failed":
      return (
        <>
          <Problem action="Try again">
            An unexpected error occurred while checking your emails.
          </Problem>
          <ProblemReport />
        </>
      );
    default:
      return null;
  }
}

function Problem({
  action,
  children,
}: {
  action: string;
  children: React.ReactNode;
}) {
  return (
    <div className="scan-problem" role="alert">
      <p>{children}</p>
      <Button onPress={checkForNewEmails}>{action}</Button>
    </div>
  );
}
