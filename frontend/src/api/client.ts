import { useEffect, useState } from "react";
import type { components } from "./schema";

// Types generated from the server's API description (npm run api-types).
export type AppState = components["schemas"]["AppState"];
export type ScanProgress = components["schemas"]["ScanProgress"];
export type Totals = components["schemas"]["Totals"];
export type KeyProblem = components["schemas"]["KeyProblemCode"];
type KeyResult = components["schemas"]["KeyResult"];

/** True when a scan has stopped, on a problem or a pause, and the person needs to see why. */
export function isScanProblem(progress: ScanProgress | null): boolean {
  return (
    progress?.phase === "offline" ||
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

/** The app's state, kept current by the server's event stream. */
export function useAppState(): Connection {
  const [connection, setConnection] = useState<Connection>({
    status: "loading",
  });

  useEffect(() => {
    const events = new EventSource("/api/events");
    events.onmessage = (event) => {
      setConnection({
        status: "ready",
        state: JSON.parse(event.data) as AppState,
      });
    };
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
export const signOut = () => post("/api/sign-out");
export const checkForNewEmails = () => post("/api/scan");

async function post(path: string): Promise<void> {
  await fetch(path, { method: "POST" });
}
