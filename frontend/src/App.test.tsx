import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { App } from "./App";
import type { AppState } from "./api/client";
import { FakeEventSource, fetchMock } from "./test-setup";

const firstRun: AppState = {
  view: "setup",
  key_added: false,
  account: null,
  session: null,
  accounts: [],
  sign_in_problem: null,
  scan: null,
  totals: null,
};

function show(state: Partial<AppState>) {
  render(<App />);
  act(() => FakeEventSource.send({ ...firstRun, ...state }));
}

function reply(status: number, body: unknown = null) {
  fetchMock.mockResolvedValueOnce(
    new Response(body === null ? null : JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    }),
  );
}

describe("setup", () => {
  it("asks for the key first", () => {
    show({});
    expect(
      screen.getByRole("heading", { name: "Set up Gmail Attachment Cleaner" }),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Choose file" })).toBeVisible();
    expect(
      screen.queryByRole("link", { name: "Sign in with Google" }),
    ).toBeNull();
  });

  it("explains a wrong file", async () => {
    show({});
    reply(200, { problem: "not_a_key" });
    const input = document.querySelector<HTMLInputElement>("input[type=file]")!;
    await userEvent.upload(
      input,
      new File(["x"], "photo.jpg", { type: "application/json" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This isn't the file from Google.",
    );
  });

  it("explains a key for a different kind of app", async () => {
    show({});
    reply(200, { problem: "wrong_kind" });
    const input = document.querySelector<HTMLInputElement>("input[type=file]")!;
    await userEvent.upload(
      input,
      new File(["{}"], "client_secret.json", { type: "application/json" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "choose Desktop app",
    );
  });

  it("offers sign-in once the key is added", () => {
    show({ key_added: true });
    expect(
      screen.getByRole("link", { name: "Sign in with Google" }),
    ).toHaveAttribute("href", "/api/sign-in");
    expect(
      screen.getByRole("button", { name: "Choose a different file" }),
    ).toBeVisible();
  });

  it.each([
    ["cancelled", "Google didn't finish signing you in."],
    ["intercepted", "such as antivirus software or the network"],
    ["missing_access", "The app wasn't given full access to your email."],
  ] as const)("explains a %s sign-in", (problem, text) => {
    show({ key_added: true, sign_in_problem: problem });
    expect(screen.getByRole("alert")).toHaveTextContent(text);
    expect(
      screen.getByRole("link", { name: "Sign in with Google" }),
    ).toBeVisible();
  });

  it("explains how to turn on the Gmail API and tries again", async () => {
    show({ key_added: true, sign_in_problem: "api_not_enabled" });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Gmail access isn't turned on",
    );
    reply(204);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/sign-in/retry",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("offers a way back when adding another account", async () => {
    show({ accounts: [{ address: "pat@example.com", signed_in: true }] });
    expect(
      screen.getByRole("heading", { name: "Add another account" }),
    ).toBeVisible();
    reply(204);
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/accounts/new",
      expect.objectContaining({ method: "DELETE" }),
    );
  });
});

describe("scanning", () => {
  const signedIn = {
    view: "scanning",
    account: "pat@example.com",
    key_added: true,
  } as const;

  it("counts first, then shows progress", () => {
    show({
      ...signedIn,
      scan: {
        phase: "counting",
        checked: 0,
        total: null,
        seconds_left: null,
        retry_at: null,
      },
    });
    expect(screen.getByText("Counting your emails…")).toBeVisible();

    act(() =>
      FakeEventSource.send({
        ...firstRun,
        ...signedIn,
        scan: {
          phase: "checking",
          checked: 12400,
          total: 38200,
          seconds_left: 130,
          retry_at: null,
        },
      }),
    );
    expect(screen.getByRole("progressbar")).toHaveAttribute(
      "aria-valuetext",
      "Checked 12,400 of 38,200 emails.",
    );
    expect(screen.getByText(/About 2 minutes left/)).toBeVisible();
  });

  it("explains a pause asked for by Gmail, with no way to cut it short", () => {
    const retry = new Date();
    retry.setHours(23, 15, 0, 0);
    show({
      ...signedIn,
      scan: {
        phase: "paused",
        checked: 0,
        total: null,
        seconds_left: null,
        retry_at: retry.toISOString(),
      },
    });
    expect(screen.getByRole("status")).toHaveTextContent(
      /Gmail asked the app to slow down.*try again today at 11:15/,
    );
    expect(screen.queryByRole("button", { name: /Check|Try/ })).toBeNull();
  });

  it.each([
    ["offline", "Can't reach Gmail."],
    ["intercepted", "such as antivirus software or the network"],
  ] as const)("says when Gmail can't be reached: %s", (phase, text) => {
    show({
      ...signedIn,
      scan: {
        phase,
        checked: 0,
        total: null,
        seconds_left: null,
        retry_at: null,
      },
    });
    expect(screen.getByRole("alert")).toHaveTextContent(text);
    expect(screen.getByRole("button", { name: "Try now" })).toBeVisible();
  });

  it("explains how to show All Mail", () => {
    show({
      ...signedIn,
      scan: {
        phase: "all_mail_hidden",
        checked: 0,
        total: null,
        seconds_left: null,
        retry_at: null,
      },
    });
    expect(screen.getByRole("alert")).toHaveTextContent("tick Show in IMAP");
  });

  it("shows the account in the header", () => {
    show({ ...signedIn, scan: null });
    expect(
      screen.getByRole("button", { name: "Account: pat@example.com" }),
    ).toBeVisible();
  });
});

describe("account", () => {
  it("asks before signing out, and says if it couldn't", async () => {
    show({ view: "scanning", account: "pat@example.com", session: "s1" });
    await userEvent.click(
      screen.getByRole("button", { name: "Account: pat@example.com" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Sign out" }),
    );
    expect(await screen.findByRole("alertdialog")).toHaveTextContent(
      "Sign out of pat@example.com?",
    );
    reply(409, { detail: "busy" });
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The app couldn't sign out.",
    );
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  const two = {
    view: "scanning",
    account: "pat@example.com",
    accounts: [
      { address: "pat@example.com", signed_in: true },
      { address: "work@example.com", signed_in: false },
    ],
  } as const;
  const openMenu = () =>
    userEvent.click(
      screen.getByRole("button", { name: "Account: pat@example.com" }),
    );

  it("switches to another account", async () => {
    show({ ...two, accounts: [...two.accounts] });
    await openMenu();
    const other = await screen.findByRole("menuitem", {
      name: /work@example.com/,
    });
    expect(other).toHaveTextContent("(signed out)");
    reply(204);
    await userEvent.click(other);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/account",
      expect.objectContaining({
        method: "PUT",
        body: JSON.stringify({ address: "work@example.com" }),
      }),
    );
  });

  it("can't be changed while cleaning, and says why", async () => {
    show({
      ...two,
      accounts: [...two.accounts],
      run: {
        kind: "clean",
        done: 0,
        failed: 0,
        total: 5,
        phase: "working",
        seconds_left: 60,
      } as AppState["run"],
    });
    await openMenu();
    expect(
      await screen.findByText(/when the current task finishes/),
    ).toBeVisible();
    for (const item of screen.getAllByRole("menuitem"))
      expect(item).toHaveAttribute("aria-disabled", "true");
  });

  it("can be changed while cleaning only waits, and says what that stops", async () => {
    show({
      ...two,
      accounts: [...two.accounts],
      run: {
        kind: "clean",
        done: 0,
        failed: 0,
        total: 5,
        phase: "offline",
      } as AppState["run"],
    });
    await openMenu();
    expect(await screen.findByText(/stops the current task/)).toBeVisible();
    expect(
      screen.getByRole("menuitem", { name: "Add another account" }),
    ).not.toHaveAttribute("aria-disabled");
  });
});

describe("an account that can't be used", () => {
  it("can be tried again when its data can't be read", async () => {
    show({ view: "cant_open", account: "pat@example.com" });
    expect(
      screen.getByRole("heading", { name: "This account couldn't be opened" }),
    ).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Save problem report" }),
    ).toBeVisible();
    reply(204);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/account",
      expect.objectContaining({ method: "PUT" }),
    );
  });

  it("explains signing in with a different one", () => {
    show({
      view: "sign_in",
      account: "pat@example.com",
      sign_in_problem: "other_account",
    });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "You signed in with a different account, so nothing was changed.",
    );
  });
});

describe("connection", () => {
  it("asks to sign in again when signed out, and explains a failed sign-in", () => {
    show({
      view: "sign_in",
      account: "pat@example.com",
      sign_in_problem: "cancelled",
    });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Google didn't finish signing you in.",
    );
    expect(
      screen.getByRole("heading", { name: "Sign in again" }),
    ).toBeVisible();
    expect(screen.getByText(/signed out of pat@example.com/)).toBeVisible();
  });

  it("explains a page opened without the start command", async () => {
    render(<App />);
    reply(401);
    await act(async () => FakeEventSource.fail());
    expect(
      screen.getByRole("heading", {
        name: "Open the app with the start command",
      }),
    ).toBeVisible();
  });

  it("explains when the app has stopped", async () => {
    render(<App />);
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await act(async () => FakeEventSource.fail());
    expect(
      screen.getByRole("heading", { name: "The app has stopped" }),
    ).toBeVisible();
  });
});
