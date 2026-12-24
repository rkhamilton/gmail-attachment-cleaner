import { type ReactNode, useEffect, useState } from "react";
import {
  Button,
  Dialog,
  Heading,
  Modal,
  ModalOverlay,
} from "react-aria-components";
import {
  INTERCEPTED,
  RequestFailed,
  type Row,
  type Choice,
  type Tile,
  attachmentUrl,
  gmailLink,
  isIntercepted,
  openFolder,
  openInApp,
  saveAttachment,
} from "../api/client";
import { Icon } from "../components/Icon";
import { clockTime, shortDate, size } from "../format";
import { KIND_ICONS, extension, personName, tileName } from "./display";
import { shrinkText, whyNot } from "./marks";
import { diskProblem } from "./runs";
import { MARK_KEYS } from "./useShortcuts";

type Load =
  | { state: "loading" }
  | { state: "ready"; url: string }
  | { state: "paused"; retryAt: string | null }
  | { state: "unshowable" }
  | { state: "intercepted" }
  | { state: "failed" };

/**
 * A picture, video or file from one email, over the list. ← and → step through the email's files,
 * and K, R, D and U mark the email, as in the list.
 */
export function Preview({
  row,
  index,
  account,
  onIndex,
  onMark,
  onClose,
  notice,
  covered,
}: {
  row: Row;
  index: number;
  account: string;
  onIndex: (index: number) => void;
  onMark: (status: Choice) => void;
  onClose: () => void;
  notice: ReactNode; // what the latest mark did: here, because nothing under the preview can be reached
  covered: boolean; // another dialog is over it, so keys are for that
}) {
  const tile = row.attachments[index];
  const count = row.attachments.length;
  const step = (by: number) => onIndex((index + by + count) % count);

  // These keys work anywhere in the preview, except in the video player.
  useEffect(() => {
    if (covered) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.target instanceof HTMLVideoElement) return;
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      const status = MARK_KEYS[event.key.toLowerCase()];
      if (status && !event.repeat) onMark(status);
      if (count < 2) return;
      const by =
        event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
      if (by) onIndex((index + by + count) % count);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [covered, index, count, onIndex, onMark]);

  return (
    <ModalOverlay
      isOpen
      onOpenChange={(open) => !open && onClose()}
      isDismissable
      className="react-aria-ModalOverlay preview-overlay"
    >
      <Modal className="react-aria-Modal preview">
        <Dialog aria-label={`${tileName(tile)}, file ${index + 1} of ${count}`}>
          <div className="preview-layout">
            <div className="preview-head">
              <div className="preview-title">
                <Heading slot="title">{tileName(tile)}</Heading>
                <p className="small">
                  {size(tile.size)}, file {index + 1} of {count}.{" "}
                  {row.from_me ? "Sent" : `From ${personName(row.sender)}`},{" "}
                  {shortDate(row.date)}
                </p>
              </div>
              <Save key={tile.id} tile={tile} />
              <a
                className="link"
                href={gmailLink(account, row.thread_id)}
                target="_blank"
                rel="noopener noreferrer"
              >
                Open in Gmail
              </a>
              <Button
                className="icon-button"
                aria-label="Close"
                onPress={onClose}
              >
                <Icon name="close" size={20} />
              </Button>
            </div>
            {/* Pressing beside the picture closes it. By keyboard, Esc and Close do. */}
            <div
              className="preview-stage"
              onClick={(event) => {
                if (event.target === event.currentTarget) onClose();
              }}
            >
              {/* Keyed by the attachment, so each starts fresh. */}
              <Content key={tile.id} tile={tile} />
              {count > 1 && (
                <>
                  <Button
                    className="preview-step preview-previous"
                    aria-label="Previous file"
                    onPress={() => step(-1)}
                  >
                    <Icon name="left" size={22} />
                  </Button>
                  <Button
                    className="preview-step preview-next"
                    aria-label="Next file"
                    onPress={() => step(1)}
                  >
                    <Icon name="right" size={22} />
                  </Button>
                </>
              )}
            </div>
            <Decide row={row} onMark={onMark} />
            {notice}
          </div>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

const DAMAGED =
  "This file is damaged or stored in an unusual way, so the app can't be sure to read it correctly. Try opening it in Gmail.";

/** Whether a request failed because the app can't be sure what the file contains. Trying again won't help. */
function isDamaged(error: unknown): boolean {
  return error instanceof RequestFailed && error.status === 422;
}

/** Keep a copy of this one file on the computer, in the folder for saved files, and say where it went. */
function Save({ tile }: { tile: Tile }) {
  const [saving, setSaving] = useState(false);
  const [said, setSaid] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const save = () => {
    setSaving(true);
    setSaid(null);
    saveAttachment(tile.id)
      .then(
        ({ folder }) => {
          setSaved(true);
          setSaid(`Saved in the “${folder}” folder.`);
        },
        (error: unknown) =>
          setSaid(
            diskProblem(error) ??
              (error instanceof RequestFailed && error.status === 503
                ? pausedText(error.retryAt)
                : isDamaged(error)
                  ? DAMAGED
                  : isIntercepted(error)
                    ? INTERCEPTED
                    : "The file couldn't be saved. Try again later."),
          ),
      )
      .finally(() => setSaving(false));
  };
  return (
    <span className="preview-save">
      <span className="small" role="status">
        {said}
      </span>
      {saved ? (
        <Button
          className="link"
          onPress={() =>
            void openFolder().catch(() =>
              setSaid("The folder couldn't be opened."),
            )
          }
        >
          Open folder
        </Button>
      ) : (
        <Button className="link" onPress={save} isDisabled={saving}>
          {saving ? "Saving…" : "Save"}
        </Button>
      )}
    </span>
  );
}

/** What to do with the email the file is in. It says that this covers all of its files. */
function Decide({
  row,
  onMark,
}: {
  row: Row;
  onMark: (status: Choice) => void;
}) {
  const n = row.attachments.length;
  const all = n === 1 ? "the file" : n === 2 ? "both files" : `all ${n} files`;
  const cannot = whyNot(row, "remove");
  const { status } = row;
  const chosen = !cannot && (status === "remove" || status === "downsize");
  return (
    <div className="preview-foot">
      <p className="small">
        {cannot ??
          (status === "remove"
            ? "The files in this email will be removed when you clean."
            : status === "downsize"
              ? `The ${shrinkText(row)} in this email will be downsized when you clean.`
              : status === "keep"
                ? "The files in this email will be kept."
                : "Your choice applies to all files in this email.")}
      </p>
      {chosen ? (
        <Button onPress={() => onMark("unreviewed")}>
          {status === "remove" ? "Don't remove" : "Don't downsize"}
        </Button>
      ) : (
        <>
          {whyNot(row, "downsize") === null && (
            <Button onPress={() => onMark("downsize")}>
              Downsize the {shrinkText(row)}
            </Button>
          )}
          {!cannot && (
            <Button onPress={() => onMark("remove")}>Remove {all}</Button>
          )}
          {whyNot(row, "keep") === null && status !== "keep" && (
            <Button onPress={() => onMark("keep")}>Keep {all}</Button>
          )}
        </>
      )}
    </div>
  );
}

function Content({ tile }: { tile: Tile }) {
  if (tile.kind === "picture" && !isUnshowable(tile))
    return <Picture tile={tile} />;
  if (tile.kind === "video") return <Video tile={tile} />;
  return <File tile={tile} />;
}

/** Pictures a browser can't show and the app can't convert, such as drawings, open in the computer's app. */
function isUnshowable(tile: Tile): boolean {
  return tile.content_type === "image/svg+xml";
}

/**
 * Download a whole attachment when the component using this appears, keeping its address for the
 * page while it's shown. Each attachment's preview is its own component, so each starts afresh.
 */
function useDownload(tile: Tile): Load {
  const [load, setLoad] = useState<Load>({ state: "loading" });
  useEffect(() => {
    let url: string | null = null;
    let cancelled = false;
    // Stepping on to the next attachment stops this download in the browser. (The app still finishes
    // fetching it from Gmail once and keeps it, so coming back is quick.)
    const controller = new AbortController();
    fetch(attachmentUrl(tile.id), { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) {
          const body = (await response.json().catch(() => ({}))) as {
            retry_at?: string | null;
            detail?: string;
          };
          throw new RequestFailed(
            response.status,
            body.retry_at ?? null,
            body.detail ?? null,
          );
        }
        return response.blob();
      })
      .then((blob) => {
        url = URL.createObjectURL(blob);
        if (!cancelled) setLoad({ state: "ready", url });
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        if (error instanceof RequestFailed && error.status === 503) {
          setLoad({ state: "paused", retryAt: error.retryAt });
        } else if (
          isDamaged(error) ||
          (error instanceof RequestFailed && error.status === 403)
        ) {
          setLoad({ state: "unshowable" }); // the app won't show this file in the page
        } else {
          setLoad({ state: isIntercepted(error) ? "intercepted" : "failed" });
        }
      });
    return () => {
      cancelled = true;
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [tile.id]);
  return load;
}

function Picture({ tile }: { tile: Tile }) {
  const load = useDownload(tile);
  if (load.state === "ready")
    return (
      <img className="preview-picture" src={load.url} alt={tileName(tile)} />
    );
  if (load.state === "unshowable")
    return <File tile={tile} note="This picture can't be shown here." />;
  return <Waiting tile={tile} load={load} what="the full picture" />;
}

function Video({ tile }: { tile: Tile }) {
  const [play, setPlay] = useState(false);
  const [unplayable, setUnplayable] = useState(false);
  if (unplayable)
    return (
      <File tile={tile} note="This video's format can't be played here." />
    );
  if (!play) {
    return (
      <div className="preview-message">
        <Button onPress={() => setPlay(true)}>
          <Icon name="play" />
          Play video
        </Button>
        <p>
          The full video ({size(tile.size)}) downloads only when you play it.
        </p>
      </div>
    );
  }
  return <Player tile={tile} onUnplayable={() => setUnplayable(true)} />;
}

/** The video itself, downloaded only once Play is pressed. */
function Player({
  tile,
  onUnplayable,
}: {
  tile: Tile;
  onUnplayable: () => void;
}) {
  const load = useDownload(tile);
  // A video the app won't play in the page is offered in the computer's app instead.
  useEffect(() => {
    if (load.state === "unshowable") onUnplayable();
  }, [load.state, onUnplayable]);
  if (load.state === "ready") {
    return (
      <video
        className="preview-video"
        src={load.url}
        controls
        autoPlay
        onError={onUnplayable}
      />
    );
  }
  return <Waiting tile={tile} load={load} what="the video" />;
}

function File({ tile, note }: { tile: Tile; note?: string }) {
  const [state, setState] = useState<
    | "idle"
    | "opening"
    | "opened"
    | "paused"
    | "damaged"
    | "intercepted"
    | "failed"
  >("idle");
  const [retryAt, setRetryAt] = useState<string | null>(null);
  const open = () => {
    setState("opening");
    openInApp(tile.id).then(
      () => setState("opened"),
      (error: unknown) => {
        if (error instanceof RequestFailed && error.status === 503) {
          setRetryAt(error.retryAt);
          setState("paused");
        } else if (isIntercepted(error)) setState("intercepted");
        else setState(isDamaged(error) ? "damaged" : "failed");
      },
    );
  };
  return (
    <div className="preview-message">
      <span className="pill">{extension(tile) || "FILE"}</span>
      {note && <p>{note}</p>}
      <Button onPress={open} isDisabled={state === "opening"}>
        {state === "opening" ? "Downloading…" : "Open in default app"}
      </Button>
      {state === "opened" && <p>Opened in this computer's default app.</p>}
      {state === "paused" && <p>{pausedText(retryAt)}</p>}
      {state === "damaged" && <p>{DAMAGED}</p>}
      {state === "intercepted" && <p>{INTERCEPTED}</p>}
      {state === "failed" && (
        <p>The file couldn't be downloaded from Gmail. Try again later.</p>
      )}
    </div>
  );
}

function Waiting({
  tile,
  load,
  what,
}: {
  tile: Tile;
  load: Load;
  what: string;
}) {
  return (
    <div className="preview-message" aria-live="polite">
      <Icon name={KIND_ICONS[tile.kind]} size={48} />
      {load.state === "paused" && <p>{pausedText(load.retryAt)}</p>}
      {load.state === "intercepted" && <p>{INTERCEPTED}</p>}
      {load.state === "failed" && (
        <p>{`${capitalize(what)} couldn't be downloaded from Gmail. Try again later.`}</p>
      )}
      {load.state === "loading" && (
        <p>{`Downloading ${what} (${size(tile.size)}) from Gmail…`}</p>
      )}
    </div>
  );
}

function pausedText(retryAt: string | null): string {
  const when = retryAt ? ` at ${clockTime(retryAt)}` : " later";
  return `Gmail asked the app to slow down. Downloads are paused and will resume${when}.`;
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}
