import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

/** A stand-in for the server's event stream. Tests send states with FakeEventSource.send(). */
export class FakeEventSource {
  static instances: FakeEventSource[] = [];
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  url: string;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  close() {
    this.closed = true;
  }

  static send(data: unknown) {
    for (const source of FakeEventSource.instances.filter((s) => !s.closed)) {
      source.onmessage?.(
        new MessageEvent("message", { data: JSON.stringify(data) }),
      );
    }
  }

  static fail() {
    for (const source of FakeEventSource.instances) source.onerror?.();
  }
}

// openapi-fetch keeps the fetch it finds when the module loads, so the stand-in must be in place first.
export const fetchMock = vi.fn<typeof fetch>();
vi.stubGlobal("fetch", fetchMock);
vi.stubGlobal("EventSource", FakeEventSource);

afterEach(() => {
  cleanup();
  FakeEventSource.instances = [];
  fetchMock.mockReset();
});
