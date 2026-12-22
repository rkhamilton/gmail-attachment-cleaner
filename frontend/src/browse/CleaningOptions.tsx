import { useState } from "react";
import {
  type AppState,
  type Options,
  type Queue,
  chooseFolder,
  openFolder,
  saveFirst,
} from "../api/client";
import { count, size } from "../format";
import { diskProblem } from "./runs";

const PER_DAY = "1.5 GB"; // what the app downloads at most, to stay well within Google's limits

/** On Ready to clean: whether files are saved to the computer first, and what that takes. */
export function CleaningOptions({
  state,
  queue,
}: {
  state: AppState;
  queue: Queue;
}) {
  const [failed, setFailed] = useState<string | null>(null);
  const { options } = state;
  if (!options) return null;
  const attempt = (request: Promise<unknown>) => {
    setFailed(null);
    request.catch((error: unknown) =>
      setFailed(
        diskProblem(error) ??
          "The setting couldn't be changed. Check that the app is still running, then try again.",
      ),
    );
  };
  const downloads = options.save || queue.downsize > 0;
  return (
    <>
      <SaveFirst
        options={options}
        folder={state.save_folder ?? ""}
        attempt={attempt}
      />
      {queue.days > 1 ? (
        <p className="small">
          {downloads && `${size(queue.download)} to download. `}
          Cleaning takes about {count(queue.days)} days, because the app
          downloads up to {PER_DAY} a day to stay within Google's limits.
          {options.save && (
            <>
              {" "}
              To back up all your email instead, use{" "}
              <a
                className="link"
                href="https://takeout.google.com/"
                target="_blank"
                rel="noopener noreferrer"
              >
                Google Takeout
              </a>
              . It creates one large file that you need a mail program to open.
            </>
          )}
        </p>
      ) : (
        downloads && (
          <p className="small">{size(queue.download)} to download.</p>
        )
      )}
      {failed && (
        <p className="problem" role="alert">
          {failed}
        </p>
      )}
    </>
  );
}

function SaveFirst({
  options,
  folder,
  attempt,
}: {
  options: Options;
  folder: string;
  attempt: (request: Promise<unknown>) => void;
}) {
  const [choosing, setChoosing] = useState(false);
  return (
    <div className={options.save ? "option" : "option caution"}>
      <label>
        <input
          type="checkbox"
          checked={options.save}
          onChange={(event) => attempt(saveFirst(event.target.checked))}
        />
        <strong>Save the files to this computer first</strong>
      </label>
      {options.save ? (
        <>
          <p className="small">
            Files are saved to <Folder options={options} folder={folder} />, in
            a folder for each sender. File names start with the email's date.
            Example: Mom › 2019-03-14 dog.jpg
          </p>
          <div className="option-actions">
            <button
              type="button"
              className="small-button"
              onClick={() => attempt(openFolder())}
            >
              Open folder
            </button>
            <button
              type="button"
              className="small-button"
              disabled={choosing}
              onClick={() => {
                setChoosing(true);
                attempt(chooseFolder().finally(() => setChoosing(false)));
              }}
            >
              Change folder
            </button>
            {choosing && (
              <span className="small" role="status">
                Choose a folder in the window that opened.
              </span>
            )}
          </div>
        </>
      ) : (
        <p>Files that are not saved are permanently deleted after 30 days.</p>
      )}
    </div>
  );
}

/** The folder for saved files, by a name the person can find it with. */
export function Folder({
  options,
  folder,
}: {
  options: Options;
  folder: string;
}) {
  return options.folder ? (
    <strong className="path">{folder}</strong>
  ) : (
    <>
      the <strong>Gmail Attachments</strong> folder in your home folder
    </>
  );
}
