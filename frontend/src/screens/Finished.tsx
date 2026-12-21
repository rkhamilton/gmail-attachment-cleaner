import { Button } from "react-aria-components";
import {
  type ScanProgress,
  type Totals,
  checkForNewEmails,
  isScanProblem,
} from "../api/client";
import { count, size, when } from "../format";
import { ScanProblem } from "./ScanProblem";
import { Progress } from "./Scanning";

/** The totals once a scan has finished. Stage 2 replaces this with the message list. */
export function Finished({
  totals,
  progress,
}: {
  totals: Totals;
  progress: ScanProgress | null;
}) {
  const problem = isScanProblem(progress);
  const checking = progress !== null && !problem;
  return (
    <>
      <h1>
        {count(totals.messages)} {totals.messages === 1 ? "email" : "emails"}{" "}
        with attachments
      </h1>
      <p className="big">
        Their attachments take up {size(totals.attachment_bytes)}.
      </p>
      {checking ? (
        <Progress progress={progress} />
      ) : (
        <>
          {totals.last_checked && (
            <p>Last checked {when(totals.last_checked)}.</p>
          )}
          <ScanProblem progress={progress} />
          {!problem && (
            <Button className="primary" onPress={checkForNewEmails}>
              Check for new emails
            </Button>
          )}
        </>
      )}
    </>
  );
}
