import { useState } from "react";
import {
  type AppState,
  type NewOptions,
  type Options,
  type Queue,
  chooseFolder,
  openFolder,
  saveOptions,
} from "../api/client";
import { count, size } from "../format";
import { diskProblem } from "./runs";

const MEGAPIXELS = [1, 2, 4] as const;
const QUALITIES = [60, 70, 80, 90];
const PER_DAY = "1.5 GB"; // what the app downloads at most, to stay well within Google's limits

/** On Ready to clean: how small pictures become, and whether files are saved to the computer first. */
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
          "That couldn't be done. Check that the app is still running, then try again.",
      ),
    );
  };
  const change = (changes: NewOptions) => attempt(saveOptions(changes));
  const downloads = options.save || queue.downsize > 0;
  return (
    <>
      {queue.downsize > 0 && (
        <PictureSize
          options={options}
          photoSize={state.photo_size ?? 0}
          onChange={change}
        />
      )}
      <SaveFirst
        options={options}
        folder={state.save_folder ?? ""}
        onChange={change}
        attempt={attempt}
      />
      {queue.days > 1 ? (
        <p className="small">
          {downloads && `${size(queue.download)} to download. `}
          This takes about {count(queue.days)} days, because the app downloads
          up to {PER_DAY} a day, so that Google doesn't limit your account.
          {options.save && (
            <>
              {" "}
              If you only want a backup,{" "}
              <a
                className="link"
                href="https://takeout.google.com/"
                target="_blank"
                rel="noopener noreferrer"
              >
                Google Takeout
              </a>{" "}
              can give you all your email, in one big file that needs a mail
              program to open.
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

function PictureSize({
  options,
  photoSize,
  onChange,
}: {
  options: Options;
  photoSize: number;
  onChange: (changes: NewOptions) => void;
}) {
  const qualities = QUALITIES.includes(options.quality)
    ? QUALITIES
    : [...QUALITIES, options.quality].sort((a, b) => a - b);
  return (
    <fieldset className="option">
      <legend>Make pictures smaller</legend>
      <div className="option-choices">
        <span role="radiogroup" aria-label="Size">
          Size
          {MEGAPIXELS.map((megapixels) => (
            <label key={megapixels}>
              <input
                type="radio"
                name="megapixels"
                checked={options.megapixels === megapixels}
                onChange={() => onChange({ megapixels })}
              />
              {megapixels} MP
            </label>
          ))}
        </span>
        <label>
          Quality
          <select
            value={options.quality}
            onChange={(event) =>
              onChange({ quality: Number(event.target.value) })
            }
          >
            {qualities.map((quality) => (
              <option key={quality} value={quality}>
                {quality}%
              </option>
            ))}
          </select>
        </label>
      </div>
      <p className="small">
        Each photo becomes about {size(photoSize)}. It looks the same on a phone
        or laptop, with less detail if you zoom in or print. Photos that are
        small already stay as they are, and ones with a short video inside
        become still photos.
      </p>
    </fieldset>
  );
}

function SaveFirst({
  options,
  folder,
  onChange,
  attempt,
}: {
  options: Options;
  folder: string;
  onChange: (changes: NewOptions) => void;
  attempt: (request: Promise<unknown>) => void;
}) {
  const [choosing, setChoosing] = useState(false);
  return (
    <div className={options.save ? "option" : "option caution"}>
      <label>
        <input
          type="checkbox"
          checked={options.save}
          onChange={(event) => onChange({ save: event.target.checked })}
        />
        <strong>Save the files to this computer first</strong>
      </label>
      {options.save ? (
        <>
          <p className="small">
            They go in <Folder options={options} folder={folder} />, in a folder
            for each sender. Each file's name starts with its email's date, for
            example: Mom › 2019-03-14 dog.jpg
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
        <p>Without this, they're gone for good once Gmail empties the Trash.</p>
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
