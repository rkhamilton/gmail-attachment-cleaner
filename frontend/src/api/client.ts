import { useEffect, useState } from "react";
import type { components } from "./schema";

// Types generated from the server's API description (npm run api-types).
type Schemas = components["schemas"];
export type AppState = Schemas["AppState"];
export type ScanProgress = Schemas["ScanProgress"];
export type Totals = Schemas["Totals"];
export type KeyProblem = Schemas["KeyProblemCode"];
export type Filters = Schemas["Filters"];
export type Period = Schemas["Period"];
export type Sort = Schemas["Sort"];
export type ThumbnailSize = Schemas["ThumbnailSize"];
export type Kind = Schemas["Kind"];
export type SizeRange = Schemas["SizeRange"];
export type Who = Schemas["Who"];
export type Row = Schemas["Row"];
export type Tile = Schemas["Tile"];
export type EmailList = Schemas["EmailList"];
export type ListRequest = Schemas["ListRequest"];
export type View = ListRequest["view"];
export type Mark = Schemas["Mark"];
export type Status = Schemas["Status"];
export type Choice = Schemas["Choice"];
export type Reason = Schemas["Reason"];
export type RunProgress = Schemas["RunProgress"];
export type RunEnded = Schemas["RunEnded"];
export type Savings = Schemas["Savings"];
export type PastRun = Schemas["PastRun"];
export type PastEmail = Schemas["PastEmail"];
export type Marked = Schemas["Marked"];
export type Queue = Schemas["Queue"];
export type Options = NonNullable<AppState["options"]>;
export type Limits = Schemas["Limits"];
export type DownsizeSettings = Required<Schemas["DownsizeSettings"]>;
export type Estimate = Schemas["Estimate"];
export type CarryOn = Schemas["CarryOn"];
export type Review = Schemas["Review"];
export type Count = Schemas["Count"];
export type Facets = Schemas["Facets"];
export type FacetsRequest = Schemas["FacetsRequest"];
export type NamedView = Schemas["NamedView"];
export type Place = Schemas["Place"];
export type Window = Schemas["Window"];
export type Preview = Schemas["Preview"];
type KeyResult = Schemas["KeyResult"];

/** True when a scan has stopped, on a problem or a pause, and the person needs to see why. */
export function isScanProblem(progress: ScanProgress | null): boolean {
  return (
    progress?.phase === "offline" ||
    progress?.phase === "intercepted" ||
    progress?.phase === "all_mail_hidden" ||
    progress?.phase === "failed" ||
    progress?.phase === "paused"
  );
}

export type Connection =
  | { status: "loading" }
  | { status: "ready"; state: AppState }
  | { status: "no_session" } // opened without the start command
  | { status: "stopped" }; // the app isn't running

type PreviewListener = (previews: Preview[]) => void;
const previewListeners = new Set<PreviewListener>();

/** Hear about rows that gained their text or thumbnails. Returns a function that stops listening. */
export function onPreviews(listener: PreviewListener): () => void {
  previewListeners.add(listener);
  return () => previewListeners.delete(listener);
}

// The opening of an account that this page shows. Every request names it, and the server refuses any other.
// It never changes once set: what this page asks for must never reach another account.
let shownSession: string | null = null;

/**
 * Whether the app has moved on to another account, or opened this one again. The page then starts again
 * from nothing, so nothing still under way can show or change anything there.
 */
function movedOn({ session }: AppState): boolean {
  shownSession ??= session;
  return session !== null && session !== shownSession;
}

/** The app's state, kept current by the server's event stream. */
export function useAppState(): Connection {
  const [connection, setConnection] = useState<Connection>({
    status: "loading",
  });

  useEffect(() => {
    const events = new EventSource("/api/events");
    events.onmessage = (event) => {
      const state = JSON.parse(event.data as string) as AppState;
      if (movedOn(state)) {
        events.close();
        setConnection({ status: "loading" }); // nothing to click until the page has reloaded
        window.location.reload();
      } else setConnection({ status: "ready", state });
    };
    events.addEventListener("previews", (event) => {
      const previews = JSON.parse(
        (event as MessageEvent).data as string,
      ) as Preview[];
      for (const listener of previewListeners) listener(previews);
    });
    events.onerror = async () => {
      // The browser reconnects by itself unless the server refused the stream.
      try {
        const response = await fetch("/api/state");
        if (response.status === 401) {
          events.close();
          setConnection({ status: "no_session" });
        }
      } catch {
        setConnection({ status: "stopped" });
      }
    };
    return () => events.close();
  }, []);

  return connection;
}

/** Keep the Google key file the person chose. Returns the problem with it, if any. */
export async function addKey(file: File): Promise<KeyProblem | null> {
  const body = new FormData();
  body.append("file", file);
  const response = await fetch("/api/key", { method: "POST", body });
  const result = (await response.json()) as KeyResult;
  return result.problem ?? null;
}

export const signInAddress = "/api/sign-in";

export const retrySignIn = () => post("/api/sign-in/retry");
export const signOut = () => send<void>("POST", "/api/sign-out");
export const switchAccount = (address: string) =>
  send<void>("PUT", "/api/account", { address });
/** Start adding another account, which closes the current one until it's added or cancelled. */
export const addAccount = () => send<void>("POST", "/api/accounts/new");
export const cancelAdding = () => send<void>("DELETE", "/api/accounts/new");
export const checkForNewEmails = () => post("/api/scan");

/** A request the server refused: why, and when Gmail can be read again if the app is paused. */
export class RequestFailed extends Error {
  readonly status: number;
  readonly retryAt: string | null;
  readonly detail: string | null;

  constructor(
    status: number,
    retryAt: string | null = null,
    detail: string | null = null,
  ) {
    super(`Request failed: ${status}`);
    this.status = status;
    this.retryAt = retryAt;
    this.detail = detail;
  }
}

/** Why the app won't connect: what answered couldn't prove that it is Google. */
export const INTERCEPTED =
  "Something between this computer and Gmail, such as antivirus software or the network, seems to be reading or changing the connection. To protect your email, the app won't connect this way. Try a different network. If that doesn't help, check whether your antivirus software scans email connections.";

/** Whether a request failed because of that. */
export function isIntercepted(error: unknown): boolean {
  return error instanceof RequestFailed && error.detail === "intercepted";
}

async function send<T>(
  method: string,
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetch(path, {
    method,
    signal,
    headers: {
      ...ofSession(),
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const problem = (await response.json().catch(() => ({}))) as {
      retry_at?: string | null;
      detail?: unknown;
    };
    throw new RequestFailed(
      response.status,
      problem.retry_at ?? null,
      typeof problem.detail === "string" ? problem.detail : null,
    );
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

async function post(path: string): Promise<void> {
  await fetch(path, { method: "POST", headers: ofSession() });
}

const ofSession = (): Record<string, string> =>
  shownSession ? { "X-Account-Session": shownSession } : {};

// Browsing: answered from the index on this computer.

/** Every email in a list, in order, by ID. */
export const listEmails = (request: ListRequest) =>
  send<EmailList>("POST", "/api/list", request);

/** What the list shows for some emails, without any no longer there. */
export const getRows = (ids: string[]) =>
  send<Row[]>("POST", "/api/rows", { ids });

/** Every email with attachments in a conversation, oldest first. */
export const getConversation = (threadId: string) =>
  send<EmailList>("GET", `/api/conversations/${threadId}`);

// Marking: recorded on this computer only.

/**
 * `downsize` is how small the pictures and videos become, for Downsize. `repeated` is for emails chosen
 * from Repeated files: their files are removed only if an earlier email still has them.
 */
export const markEmails = (
  ids: string[],
  status: Choice,
  downsize?: DownsizeSettings,
  repeated?: true,
) => send<Marked>("POST", "/api/marks", { ids, status, downsize, repeated });
/** What marking emails Downsize would do. Marks nothing. */
export const estimateDownsize = (
  ids: string[],
  settings: DownsizeSettings,
  signal?: AbortSignal,
) => send<Estimate>("POST", "/api/marks/estimate", { ids, settings }, signal);
export const undoMark = (mark: number) =>
  send<void>("POST", `/api/marks/${mark}/undo`);

// Running the queue: the only part that changes anything in Gmail.

export const getResult = (messageId: string) =>
  send<Schemas["Result"]>("GET", `/api/messages/${messageId}/result`);
export const runQueue = () => send<void>("POST", "/api/runs");
/** Clean what an earlier run left when the app had downloaded enough for a day. */
export const carryOn = () => send<void>("POST", "/api/runs/carry-on");
export const dontCarryOn = () => send<void>("DELETE", "/api/runs/carry-on");
/** Whether files are saved to the computer before they're removed. */
export const saveFirst = (save: boolean) =>
  send<void>("PATCH", "/api/options", { save });
/** How much of Google's daily limits cleaning may use. */
export const chooseLimits = (percent: number) =>
  send<void>("PUT", "/api/limits", { percent });
/** Open the computer's own window for choosing a folder, and wait until the person has. */
export const chooseFolder = () => send<void>("POST", "/api/options/folder");
export const openFolder = () => send<void>("POST", "/api/options/folder/open");
export const stopRun = () => send<void>("POST", "/api/runs/stop");
export const runSeen = () => send<void>("POST", "/api/runs/seen");
export const getRuns = () => send<PastRun[]>("GET", "/api/runs");
export const getPastEmails = (run: number, offset: number) =>
  send<Schemas["PastEmails"]>(
    "GET",
    `/api/runs/${run}/emails?offset=${offset}`,
  );
export const undoRun = (run: number) =>
  send<void>("POST", `/api/runs/${run}/undo`);
export const undoCleaned = (cleaned: number) =>
  send<void>("POST", `/api/cleaned/${cleaned}/undo`);

export const getFacets = (request: FacetsRequest, signal?: AbortSignal) =>
  send<Facets>("POST", "/api/facets", request, signal);

/** Tell the app what is on screen, so it fetches that from Gmail first. */
export const showWindow = (window: Window) =>
  send<void>("POST", "/api/window", window);

export const getViews = () => send<NamedView[]>("GET", "/api/views");
export const saveView = (name: string, filters: Filters) =>
  send<NamedView>("POST", "/api/views", { name, filters });
export const renameView = (id: number, name: string) =>
  send<void>("PATCH", `/api/views/${id}`, { name });
export const deleteView = (id: number) =>
  send<void>("DELETE", `/api/views/${id}`);

export const getPlace = () => send<Place>("GET", "/api/place");
export const savePlace = (place: Place) =>
  send<void>("PUT", "/api/place", place);

// Downloads from Gmail, only when the person asks.

// The browser keeps these by address, and each account numbers its attachments from 1.
export const thumbnailUrl = (attachmentId: number) =>
  `/api/thumbnails/${attachmentId}?session=${shownSession ?? ""}`;
export const attachmentUrl = (attachmentId: number) =>
  `/api/attachments/${attachmentId}?session=${shownSession ?? ""}`;

/** Download a large picture to make its thumbnail, which then arrives like any other. */
export const loadThumbnail = (attachmentId: number) =>
  send<void>("POST", `/api/attachments/${attachmentId}/thumbnail`);

export const getMessageText = (messageId: string) =>
  send<Schemas["MessageText"]>("GET", `/api/messages/${messageId}/text`).then(
    (result) => result.text,
  );

export const openInApp = (attachmentId: number) =>
  send<void>("POST", `/api/attachments/${attachmentId}/open`);

/** Save a file, as it was attached, in the folder for saved files. */
export const saveAttachment = (attachmentId: number) =>
  send<Schemas["SavedFile"]>("POST", `/api/attachments/${attachmentId}/save`);

/** Gmail on the web, showing the conversation, in the signed-in account. */
export function gmailLink(account: string, threadId: string): string {
  return `https://mail.google.com/mail/?authuser=${encodeURIComponent(account)}#all/${threadId}`;
}
