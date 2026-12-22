import { act, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { App } from "../App";
import { FakeEventSource, fetchMock } from "../test-setup";
import { type AppState, runQueue, thumbnailUrl } from "./client";

const scanning = {
  view: "scanning",
  key_added: false,
  account: "pat@example.com",
  session: "first",
  accounts: [],
  sign_in_problem: null,
  scan: null,
  totals: null,
} satisfies AppState;

it("never acts on another account from a page that showed the first", async () => {
  const reload = vi.fn();
  vi.stubGlobal("location", { ...window.location, reload });
  render(<App />);
  act(() => FakeEventSource.send(scanning));
  act(() =>
    FakeEventSource.send({
      ...scanning,
      account: "work@example.com",
      session: "second",
    }),
  );

  // Reloading takes a moment, and what the page had under way may still send something.
  expect(reload).toHaveBeenCalledOnce();
  expect(screen.queryByText(/work@example.com/)).toBeNull();
  fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
  await runQueue();
  expect(fetchMock).toHaveBeenLastCalledWith(
    "/api/runs",
    expect.objectContaining({ headers: { "X-Account-Session": "first" } }),
  );
  expect(thumbnailUrl(1)).toBe("/api/thumbnails/1?session=first");
  vi.unstubAllGlobals();
});
