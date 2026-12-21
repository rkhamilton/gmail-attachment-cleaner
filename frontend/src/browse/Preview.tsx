import { type ReactNode, useEffect, useState } from "react";
import {
  Button,
  Dialog,
  Heading,
  Modal,
  ModalOverlay,
} from "react-aria-components";
import {
  RequestFailed,
  type Row,
  type Choice,
  type Tile,
  attachmentUrl,
  gmailLink,
  openInApp,
} from "../api/client";
import { clockTime, shortDate, size } from "../format";
import { extension, personName, tileName } from "./display";
import { MarkButtons } from "./MarkButtons";
import { KindIcon } from "./Tile";
import { MARK_KEYS } from "./useShortcuts";

type Load =
  | { state: "loading" }
  | { state: "ready"; url: string }
  | { state: "paused"; retryAt: string | null }
  | { state: "unshowable" }
  | { state: "failed" };

/**
 * A picture, video or file from one email, over the list. ← and → step through the email's attachments,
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
}: {
  row: Row;
  index: number;
  account: string;
  onIndex: (index: number) => void;
  onMark: (status: Choice) => void;
  onClose: () => void;
  notice: ReactNode; // what the latest mark did: here, because nothing under the preview can be reached
}) {
  const tile = row.attachments[index];
  const count = row.attachments.length;
  const step = (by: number) => onIndex((index + by + count) % count);

  // These keys work anywhere in the preview, except in the video player.
  useEffect(() => {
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
  }, [index, count, onIndex, onMark]);

  return (
    <ModalOverlay
      isOpen
      onOpenChange={(open) => !open && onClose()}
      isDismissable
      className="react-aria-ModalOverlay preview-overlay"
    >
      <Modal className="react-aria-Modal preview">
        <Dialog
          aria-label={`${tileName(tile)}, attachment ${index + 1} of ${count}`}
        >
          <div>
            <div className="preview-head">
              <div className="preview-title">
                <Heading slot="title">{tileName(tile)}</Heading>
                <p>
                  {size(tile.size)} ·{" "}
                  {row.from_me ? "Sent" : `From ${personName(row.sender)}`},{" "}
                  {shortDate(row.date)} · {index + 1} of {count}
                </p>
              </div>
              <a
                href={gmailLink(account, row.thread_id)}
                target="_blank"
                rel="noopener noreferrer"
              >
                Open in Gmail
              </a>
              <Button onPress={onClose}>Close (Esc)</Button>
            </div>
            <div className="preview-stage">
              {/* Keyed by the attachment, so each starts fresh. */}
              <Content key={tile.id} tile={tile} />
              {count > 1 && (
                <>
                  <Button
                    className="preview-step preview-previous"
                    aria-label="Previous attachment"
                    onPress={() => step(-1)}
                  >
                    <Chevron path="M15 5l-7 7 7 7" />
                  </Button>
                  <Button
                    className="preview-step preview-next"
                    aria-label="Next attachment"
                    onPress={() => step(1)}
                  >
                    <Chevron path="M9 5l7 7-7 7" />
                  </Button>
                </>
              )}
            </div>
            <div className="preview-foot">
              <MarkButtons row={row} onMark={onMark} />
              {count > 1 && (
                <p>← and → step through this email's attachments.</p>
              )}
            </div>
            {notice}
          </div>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

function Chevron({ path }: { path: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      width="24"
      height="24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={path} />
    </svg>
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
          };
          throw new RequestFailed(response.status, body.retry_at ?? null);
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
        } else if (error instanceof RequestFailed && error.status === 403) {
          setLoad({ state: "unshowable" }); // the app won't show this kind of file in the page
        } else {
          setLoad({ state: "failed" });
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
        <Button
          className="play"
          aria-label="Play"
          onPress={() => setPlay(true)}
        >
          <KindIcon kind="video" />
        </Button>
        <p>
          Press play to watch. The full video ({size(tile.size)}) downloads only
          when you play it.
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
    "idle" | "opening" | "opened" | "paused" | "failed"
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
        } else setState("failed");
      },
    );
  };
  return (
    <div className="preview-message">
      <span className="preview-ext">{extension(tile) || "FILE"}</span>
      {note && <p>{note}</p>}
      <Button
        className="primary"
        onPress={open}
        isDisabled={state === "opening"}
      >
        {state === "opening" ? "Downloading…" : "Open in my computer's app"}
      </Button>
      {state === "opened" && <p>It opened in your computer's app.</p>}
      {state === "paused" && <p>{pausedText(retryAt)}</p>}
      {state === "failed" && (
        <p>It couldn't be downloaded from Gmail. Try again later.</p>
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
      <KindIcon kind={tile.kind} />
      {load.state === "paused" && <p>{pausedText(load.retryAt)}</p>}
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
  return `Gmail asked the app to slow down, so it's waiting before downloading anything. It will try again${when}.`;
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}
