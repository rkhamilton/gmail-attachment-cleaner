import { Button } from "react-aria-components";
import { type ScanProgress, checkForNewEmails } from "../api/client";

/** What went wrong with a scan, if anything, and a way to try again. */
export function ScanProblem({ progress }: { progress: ScanProgress | null }) {
  switch (progress?.phase) {
    case "offline":
      return (
        <Problem action="Try now">
          Can't reach Gmail. Check your internet connection. The app will try
          again in 1 minute.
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
        <Problem action="Try again">
          Something went wrong while checking your emails.
        </Problem>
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
    <div className="problem" role="alert">
      <p>{children}</p>
      <Button className="primary" onPress={checkForNewEmails}>
        {action}
      </Button>
    </div>
  );
}
