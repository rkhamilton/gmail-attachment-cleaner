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
  private listeners = new Map<string, ((event: MessageEvent) => void)[]>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(name: string, listener: (event: MessageEvent) => void) {
    this.listeners.set(name, [...(this.listeners.get(name) ?? []), listener]);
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

  /** An event with a name, such as "previews". */
  static sendEvent(name: string, data: unknown) {
    for (const source of FakeEventSource.instances.filter((s) => !s.closed)) {
      for (const listener of source.listeners.get(name) ?? []) {
        listener(new MessageEvent(name, { data: JSON.stringify(data) }));
      }
    }
  }

  static fail() {
    for (const source of FakeEventSource.instances) source.onerror?.();
  }
}

/** jsdom lays nothing out, so the list measures its rows with this instead. */
class FakeResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

// jsdom gives every element a size of 0, so the list would think its pane shows no rows.
Object.defineProperty(HTMLElement.prototype, "clientHeight", {
  configurable: true,
  value: 900,
});
Object.defineProperty(HTMLElement.prototype, "clientWidth", {
  configurable: true,
  value: 1200, // wide enough for the files to go beside the text
});
// Every row measures 0 too, which would put them all at the top of the list.
Object.defineProperty(HTMLElement.prototype, "offsetHeight", {
  configurable: true,
  get(this: HTMLElement) {
    if (this.classList.contains("content")) return 900;
    return this.querySelector(".folded") ? 53 : 99;
  },
});
Object.defineProperty(HTMLElement.prototype, "offsetTop", {
  configurable: true,
  get(this: HTMLElement) {
    return this.classList.contains("list") ? 60 : 0;
  },
});
window.innerWidth = 1440;
// jsdom has no scrolling either.
Element.prototype.scrollTo ??= () => {};
Element.prototype.scrollIntoView ??= () => {};

export const fetchMock = vi.fn<typeof fetch>();
vi.stubGlobal("fetch", fetchMock);
vi.stubGlobal("EventSource", FakeEventSource);
vi.stubGlobal("ResizeObserver", FakeResizeObserver);
// Downloads become addresses for the page; jsdom can't make them from fetch's blobs.
URL.createObjectURL = () => "blob:preview";
URL.revokeObjectURL = () => {};

afterEach(() => {
  cleanup();
  FakeEventSource.instances = [];
  fetchMock.mockReset();
});
