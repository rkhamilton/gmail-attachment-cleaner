import { Label, ProgressBar } from "react-aria-components";
import { type ScanProgress, isScanProblem } from "../api/client";
import { count, timeLeft } from "../format";
import { ScanProblem } from "./ScanProblem";

export function Scanning({ progress }: { progress: ScanProgress | null }) {
  return (
    <>
      <h1>Finding your emails with attachments</h1>
      {isScanProblem(progress) ? (
        <ScanProblem progress={progress} />
      ) : (
        <Progress progress={progress} />
      )}
      <p className="hint">
        If the app is closed, it carries on from where it stopped the next time
        you open it.
      </p>
    </>
  );
}

/** "Checked 12,400 of 38,200 emails", with a progress bar. */
export function Progress({ progress }: { progress: ScanProgress | null }) {
  return (
    <>
      <Count progress={progress} />
      {progress?.throttled && (
        <p className="note">
          Gmail is limiting how fast the app can read your email right now. The
          app carries on, more slowly.
        </p>
      )}
    </>
  );
}

function Count({ progress }: { progress: ScanProgress | null }) {
  const total = progress?.total;
  if (progress?.phase !== "checking" || total == null) {
    return <p aria-live="polite">Counting your emails…</p>;
  }
  const text = `Checked ${count(progress.checked)} of ${count(total)} emails.`;
  return (
    <ProgressBar
      value={progress.checked}
      maxValue={Math.max(total, 1)}
      valueLabel={text}
    >
      {({ percentage }) => (
        <>
          <Label>
            {text}{" "}
            {progress.seconds_left != null && timeLeft(progress.seconds_left)}
          </Label>
          <div className="bar">
            <div className="fill" style={{ width: `${percentage}%` }} />
          </div>
        </>
      )}
    </ProgressBar>
  );
}
