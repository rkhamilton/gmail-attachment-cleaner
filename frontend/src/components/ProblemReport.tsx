/** Saves a text file that the person can read, then attach to a GitHub issue. The app sends it nowhere. */
export function ProblemReport() {
  return (
    <div className="problem-report">
      <a className="button small-button" href="/api/problem-report" download>
        Save problem report
      </a>
      <p className="small">
        Attach the file to an issue on GitHub. It contains recent app activity
        and errors, and counts and sizes of emails and files. Email addresses
        and file names are removed. Issues are public, so read the file before
        you attach it.
      </p>
    </div>
  );
}
