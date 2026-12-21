import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../App";
import type {
  AppState,
  Count,
  Facets,
  Filters,
  ListRequest,
  Place,
  Row,
  Status,
  Tile,
} from "../api/client";
import { FakeEventSource, fetchMock } from "../test-setup";

const browsing: AppState = {
  view: "browse",
  key_added: true,
  account: "pat@example.com",
  sign_in_problem: null,
  scan: null,
  totals: {
    messages: 3,
    attachment_bytes: 61_800_000,
    last_checked: new Date().toISOString(),
  },
  paused_until: null,
};

function tile(id: number, overrides: Partial<Tile> = {}): Tile {
  return {
    id,
    name: `photo${id}.jpg`,
    content_type: "image/jpeg",
    kind: "picture",
    size: 2_400_000,
    thumbnail: null,
    repeat: false,
    ...overrides,
  };
}

function row(n: number, overrides: Partial<Row> = {}): Row {
  return {
    id: `m${n}`,
    thread_id: `t${n}`,
    date: "2019-03-14T12:00:00Z",
    sender: { name: `Sender ${n}`, address: `s${n}@example.com` },
    from_me: false,
    draft: false,
    recipients: [{ name: "", address: "pat@example.com" }],
    recipient_count: 1,
    subject: `Subject ${n}`,
    size: 30_000_000 - n,
    text_start: null,
    attachments: [tile(n * 10), tile(n * 10 + 1)],
    conversation: 0,
    status: "unreviewed",
    marks: ["keep", "remove", "downsize"],
    frees: null,
    ...overrides,
  };
}

const count = (
  value: string,
  label = value,
  messages = 1,
  size = 1000,
): Count => ({
  value,
  label,
  messages,
  size,
});

const facets: Facets = {
  status: [],
  who: [count("others", "Others", 2), count("me", "Me", 1)],
  people: [
    count("s1@example.com", "Sender 1"),
    count("s2@example.com", "Sender 2"),
  ],
  more_people: false,
  sent_to: false,
  years: [
    count("2018", "2018", 1, 500),
    count("2019", "2019", 2, 2000),
    count("2020", "2020", 1, 100),
  ],
  months: [count("2019-03", "2019-03", 2, 2000)],
  kinds: [
    count("picture", "Pictures", 3),
    count("video", "Videos", 0),
    count("document", "Documents", 1),
    count("other", "Other", 0),
  ],
  sizes: [count("over_25", "Over 25 MB", 3)],
  labels: [count("\\Inbox", "Inbox", 2), count("Family", "Family", 1)],
};

/** A stand-in for the app's server: answers the browsing API and records what was asked. */
class FakeServer {
  rows: Row[] = [
    row(1),
    row(2),
    row(3, {
      from_me: true,
      recipients: [
        { name: "Ann Lee", address: "ann@x.org" },
        { name: "Bo", address: "bo@x.org" },
      ],
      recipient_count: 3,
    }),
  ];
  place: Place = {
    filters: noFilters(),
    sort: "biggest",
    thumbnail_size: "medium",
    first_email: null,
    year: null,
  };
  others: Row[] = []; // in conversations, but not matching any list
  private before: Row[] = [];
  asked: { path: string; method: string; body: unknown }[] = [];

  constructor() {
    fetchMock.mockImplementation(async (input, init) => {
      const path = String(input);
      const method = init?.method ?? "GET";
      const body = init?.body
        ? (JSON.parse(String(init.body)) as unknown)
        : undefined;
      this.asked.push({ path, method, body });
      return this.answer(path, method, body);
    });
  }

  lists(): ListRequest[] {
    return this.asked
      .filter((a) => a.path === "/api/list")
      .map((a) => a.body as ListRequest);
  }

  lastFilters(): Filters {
    return this.lists().at(-1)!.filters;
  }

  private answer(path: string, method: string, body: unknown): Response {
    const json = (data: unknown, status = 200) =>
      new Response(JSON.stringify(data), {
        status,
        headers: { "Content-Type": "application/json" },
      });
    if (path === "/api/place" && method === "GET") return json(this.place);
    if (path === "/api/views") return json([]);
    if (path === "/api/facets") {
      const { filters } = body as { filters: Filters };
      const status = (["unreviewed", "keep", "all"] as const).map((value) => {
        const shown = this.matching({ ...filters, status: value });
        return count(value, value, shown.length, total(shown));
      });
      return json({ ...facets, status });
    }
    if (path === "/api/list") {
      const request = body as ListRequest;
      const shown =
        request.view === "queue"
          ? this.rows.filter((r) => isQueued(r.status))
          : this.rows.filter(
              (r) =>
                this.matching(request.filters).includes(r) ||
                request.keep.includes(r.id),
            );
      return json(asList(shown));
    }
    if (path === "/api/rows") {
      const { ids } = body as { ids: string[] };
      return json(
        [...this.rows, ...this.others].filter((r) => ids.includes(r.id)),
      );
    }
    if (path.startsWith("/api/conversations/")) {
      const thread = path.split("/").at(-1);
      return json(
        asList(
          [...this.others, ...this.rows].filter((r) => r.thread_id === thread),
        ),
      );
    }
    if (path === "/api/marks") {
      const { ids, status } = body as { ids: string[]; status: Status };
      this.before = structuredClone(this.rows);
      let marked = 0;
      for (const r of [...this.rows, ...this.others]) {
        if (!ids.includes(r.id)) continue;
        if (status !== "unreviewed" && !r.marks.includes(status)) continue;
        r.status = status;
        r.frees = isQueued(status) ? 1_000_000 : null;
        marked += 1;
      }
      return json({
        marked,
        drafts: 0,
        nothing_to_downsize: ids.length - marked,
        undo: marked ? 7 : null,
        queue: this.queue(),
      });
    }
    if (path === "/api/marks/7/undo") {
      this.rows = this.before;
      return new Response(null, { status: 204 });
    }
    if (path.startsWith("/api/attachments/") && path.endsWith("/open"))
      return new Response(null, { status: 204 });
    if (path.startsWith("/api/attachments/"))
      return new Response("picture", { status: 200 });
    if (path.startsWith("/api/messages/"))
      return json({ text: "Dear Pat,\n\nThe photos from Sunday." });
    return new Response(null, { status: 204 });
  }

  /** The emails sent to be marked, by each mark. */
  marks(): { ids: string[]; status: Status }[] {
    return this.asked
      .filter((a) => a.path === "/api/marks")
      .map((a) => a.body as { ids: string[]; status: Status });
  }

  /** The state the app would send now. */
  state(): AppState {
    const all = this.rows.length;
    const unreviewed = this.rows.filter(
      (r) => r.status === "unreviewed",
    ).length;
    return {
      ...browsing,
      review: {
        unreviewed,
        reviewed: all - unreviewed,
        queue: this.queue(),
      },
    };
  }

  private queue() {
    const n = (status: Status) =>
      this.rows.filter((r) => r.status === status).length;
    return {
      remove: n("remove"),
      downsize: n("downsize"),
      frees: (n("remove") + n("downsize")) * 1_000_000,
    };
  }

  private matching(filters: Filters): Row[] {
    if (filters.search === "nothing") return [];
    return this.rows.filter(
      (r) =>
        (filters.status === "all" || r.status === filters.status) &&
        (!filters.people.length || filters.people.includes(r.sender.address)),
    );
  }
}

const isQueued = (status: Status) =>
  status === "remove" || status === "downsize";

const total = (rows: Row[]) => rows.reduce((sum, r) => sum + r.size, 0);

const asList = (rows: Row[]) => ({
  ids: rows.map((r) => r.id),
  sizes: rows.map((r) => r.size),
});

function noFilters(): Filters {
  return {
    status: "unreviewed",
    who: [],
    people: [],
    period: null,
    kinds: [],
    sizes: [],
    labels: [],
    search: "",
  };
}

let server: FakeServer;
let user: ReturnType<typeof userEvent.setup>;

beforeEach(() => {
  server = new FakeServer();
  user = userEvent.setup(); // one session, so held keys such as Shift apply to clicks
});

async function open(state: Partial<AppState> = {}) {
  render(<App />);
  act(() => FakeEventSource.send({ ...browsing, ...state }));
  await screen.findByText("Subject 1");
}

describe("message list", () => {
  it("shows each email with its sender, subject, size and attachments", async () => {
    await open();
    const first = screen.getByRole("article", { name: "Sender 1: Subject 1" });
    expect(within(first).getByText("30 MB")).toBeVisible();
    expect(
      within(first).getByRole("button", { name: /photo10.jpg, 2.4 MB/ }),
    ).toBeVisible();
    expect(
      within(first).getByRole("link", { name: /Open “Subject 1” in Gmail/ }),
    ).toHaveAttribute(
      "href",
      "https://mail.google.com/mail/?authuser=pat%40example.com#all/t1",
    );
    expect(screen.getByText("3 emails, 90 MB")).toBeVisible();
  });

  it("shows who a sent email went to", async () => {
    await open();
    const sent = screen.getByRole("article", {
      name: /To: Ann Lee and 2 others/,
    });
    expect(within(sent).getByText("Sent")).toBeVisible();
  });

  it("fills in the start of the text when it arrives, without changing the row", async () => {
    await open();
    act(() =>
      FakeEventSource.sendEvent("previews", [
        {
          id: "m1",
          text_start: "Here are the photos",
          thumbnails: { "10": "ready" },
        },
      ]),
    );
    const first = screen.getByRole("article", { name: "Sender 1: Subject 1" });
    expect(within(first).getByText("Here are the photos")).toBeVisible();
    expect(
      within(first)
        .getByRole("button", { name: /photo10.jpg/ })
        .querySelector("img"),
    ).toHaveAttribute("src", "/api/thumbnails/10");
  });

  it("shows the whole message as plain text on request", async () => {
    await open();
    const first = screen.getByRole("article", { name: "Sender 1: Subject 1" });
    await user.click(
      within(first).getByRole("button", { name: "Show the whole message" }),
    );
    expect(
      await within(first).findByText(/The photos from Sunday/),
    ).toBeVisible();
  });

  it("tells the app which rows are on screen", async () => {
    await open();
    await waitFor(() =>
      expect(server.asked.some((a) => a.path === "/api/window")).toBe(true),
    );
    const window = server.asked.find((a) => a.path === "/api/window")!.body as {
      screen: string[];
    };
    expect(window.screen).toEqual(["m1", "m2", "m3"]);
  });

  it("sorts another way", async () => {
    await open();
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Sort" }),
      "Newest first",
    );
    await waitFor(() => expect(server.lists().at(-1)!.sort).toBe("newest"));
  });
});

describe("development", () => {
  it("shows the list under React's StrictMode, as the dev server runs it", async () => {
    render(
      <StrictMode>
        <App />
      </StrictMode>,
    );
    act(() => FakeEventSource.send(browsing));
    expect(await screen.findByText("Subject 1")).toBeVisible();
  });
});

describe("filters", () => {
  it("clears the recipients chosen when Me is no longer the only choice", async () => {
    await open();
    const who = await screen.findByRole("region", { name: "Who sent it" });
    await user.click(await within(who).findByRole("button", { name: /^Me/ }));
    await waitFor(() => expect(server.lastFilters().who).toEqual(["me"]));
    await user.click(await screen.findByRole("button", { name: /^Sender 1/ }));
    await waitFor(() =>
      expect(server.lastFilters().people).toEqual(["s1@example.com"]),
    );
    await user.click(within(who).getByRole("button", { name: /^Others/ }));
    await waitFor(() =>
      expect(server.lastFilters()).toMatchObject({
        who: ["others"],
        people: [],
      }),
    );
  });

  it("narrows the list to a sender and shows it as a chip", async () => {
    await open();
    await user.click(await screen.findByRole("button", { name: /^Sender 2/ }));
    await waitFor(() =>
      expect(server.lastFilters().people).toEqual(["s2@example.com"]),
    );
    const chip = await screen.findByRole("button", {
      name: "Remove filter: Sender 2",
    });
    await user.click(chip);
    await waitFor(() => expect(server.lastFilters().people).toEqual([]));
  });

  it("chooses several values with Ctrl or Cmd-click", async () => {
    await open();
    await user.click(await screen.findByRole("button", { name: /^Pictures/ }));
    await user.keyboard("{Meta>}");
    await user.click(screen.getByRole("button", { name: /^Documents/ }));
    await user.keyboard("{/Meta}");
    await waitFor(() =>
      expect(server.lastFilters().kinds).toEqual(["picture", "document"]),
    );
  });

  it("clears every filter at once", async () => {
    await open();
    await user.click(await screen.findByRole("button", { name: /^Pictures/ }));
    await user.click(await screen.findByRole("button", { name: /^Family/ }));
    await user.click(screen.getByRole("button", { name: "Clear all" }));
    await waitFor(() =>
      expect(server.lastFilters()).toMatchObject({ kinds: [], labels: [] }),
    );
  });

  it("searches as the person types", async () => {
    await open();
    await user.type(screen.getByRole("searchbox"), "beach");
    await waitFor(() => expect(server.lastFilters().search).toBe("beach"));
    expect(
      screen.getByRole("button", { name: "Remove filter: Search: “beach”" }),
    ).toBeVisible();
  });

  it("says when nothing matches and offers to clear the filters", async () => {
    await open();
    await user.type(screen.getByRole("searchbox"), "nothing");
    expect(
      await screen.findByText("No emails match these filters."),
    ).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Clear all filters" }));
    expect(await screen.findByText("Subject 1")).toBeVisible();
  });
});

describe("timeline", () => {
  it("narrows to a year by click, and shows that year's months", async () => {
    await open();
    await user.click(await screen.findByRole("button", { name: /^2019:/ }));
    await waitFor(() =>
      expect(server.lastFilters().period).toEqual({
        start: "2019",
        end: "2019",
      }),
    );
    await waitFor(() => {
      const facetRequests = server.asked.filter(
        (a) => a.path === "/api/facets",
      );
      const last = facetRequests.at(-1)!.body as { year: string };
      expect(last.year).toBe("2019");
    });
    expect(
      await screen.findByRole("button", { name: /^March 2019:/ }),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "All years" })).toBeVisible();
  });

  it("chooses a range with Shift-click", async () => {
    await open();
    await user.click(await screen.findByRole("button", { name: /^2019:/ }));
    await user.click(await screen.findByRole("button", { name: "All years" }));
    await user.keyboard("{Shift>}");
    await user.click(await screen.findByRole("button", { name: /^2018:/ }));
    await user.keyboard("{/Shift}");
    await waitFor(() =>
      expect(server.lastFilters().period).toEqual({
        start: "2018",
        end: "2019",
      }),
    );
  });

  it("works by keyboard: arrows move, Enter chooses, Shift and an arrow extend", async () => {
    await open();
    const first = await screen.findByRole("button", { name: /^2018:/ });
    act(() => first.focus());
    await user.keyboard("{Shift>}{ArrowRight}{/Shift}");
    await waitFor(() =>
      expect(server.lastFilters().period).toEqual({
        start: "2018",
        end: "2019",
      }),
    );
    expect(screen.getByRole("button", { name: /^2019:/ })).toHaveFocus();
    await user.keyboard("{ArrowRight}{Enter}");
    await waitFor(() =>
      expect(server.lastFilters().period).toEqual({
        start: "2020",
        end: "2020",
      }),
    );
  });
});

describe("preview", () => {
  it("shows a picture full size and steps to the next attachment", async () => {
    await open();
    await user.click(screen.getByRole("button", { name: /photo10.jpg/ }));
    const dialog = await screen.findByRole("dialog");
    expect(
      await within(dialog).findByRole("img", { name: "photo10.jpg" }),
    ).toBeVisible();
    await user.keyboard("{ArrowRight}");
    expect(
      await within(screen.getByRole("dialog")).findByRole("heading", {
        name: "photo11.jpg",
      }),
    ).toBeVisible();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("downloads a video only when Play is pressed", async () => {
    server.rows = [
      row(1, {
        attachments: [
          tile(5, {
            name: "party.mov",
            kind: "video",
            content_type: "video/quicktime",
            size: 48_000_000,
          }),
        ],
      }),
    ];
    await open();
    await user.click(screen.getByRole("button", { name: /party.mov/ }));
    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText(
        /The full video \(48 MB\) downloads only when you play it/,
      ),
    ).toBeVisible();
    expect(server.asked.some((a) => a.path === "/api/attachments/5")).toBe(
      false,
    );
    await user.click(within(dialog).getByRole("button", { name: "Play" }));
    await waitFor(() =>
      expect(server.asked.some((a) => a.path === "/api/attachments/5")).toBe(
        true,
      ),
    );
  });

  it("opens a document in the computer's app", async () => {
    server.rows = [
      row(1, {
        attachments: [
          tile(7, {
            name: "report.pdf",
            kind: "document",
            content_type: "application/pdf",
          }),
        ],
      }),
    ];
    await open();
    await user.click(screen.getByRole("button", { name: /report.pdf/ }));
    await user.click(
      await screen.findByRole("button", { name: "Open in my computer's app" }),
    );
    expect(
      await screen.findByText("It opened in your computer's app."),
    ).toBeVisible();
    expect(
      server.asked.some(
        (a) => a.path === "/api/attachments/7/open" && a.method === "POST",
      ),
    ).toBe(true);
  });
});

describe("remembering the place", () => {
  it("comes back to the saved filters and sort", async () => {
    server.place = {
      ...server.place,
      sort: "oldest",
      filters: { ...noFilters(), kinds: ["picture"] },
    };
    await open();
    expect(server.lists()[0]).toMatchObject({
      sort: "oldest",
      filters: { kinds: ["picture"] },
    });
    expect(
      screen.getByRole("button", { name: "Remove filter: Pictures" }),
    ).toBeVisible();
  });

  it("saves changes", async () => {
    await open();
    await user.click(screen.getByRole("button", { name: "Large thumbnails" }));
    await waitFor(
      () => {
        const saved = server.asked.filter(
          (a) => a.path === "/api/place" && a.method === "PUT",
        );
        expect(saved.at(-1)?.body).toMatchObject({ thumbnail_size: "large" });
      },
      { timeout: 2000 },
    );
  });
});

describe("status line", () => {
  it("says when the app last checked, and checks again on request", async () => {
    await open();
    expect(screen.getByText(/Last checked today at/)).toBeVisible();
    await user.click(
      screen.getByRole("button", { name: "Check for new emails" }),
    );
    expect(server.asked.some((a) => a.path === "/api/scan")).toBe(true);
  });

  it("explains a pause asked for by Gmail, with no way to cut it short", async () => {
    const retry = new Date();
    retry.setHours(23, 15, 0, 0);
    await open({ paused_until: retry.toISOString() });
    expect(
      screen.getByText(/pause.*fill in again/, { selector: "[role=status]" }),
    ).toHaveTextContent(/today at 11:15/);
    expect(screen.queryByRole("button", { name: /Check|Try/ })).toBeNull();
  });
});

const article = (n: number) =>
  screen.getByRole("article", { name: new RegExp(`Subject ${n}`) });
const check = (n: number) =>
  screen.getByRole("checkbox", { name: `Select “Subject ${n}”` });
const markOf = (n: number, name: string) =>
  within(article(n)).getByRole("button", { name });

/** Rows for a list where each sender is different and row 3 isn't special. */
function plainRows(n: number): Row[] {
  return Array.from({ length: n }, (_, i) => row(i + 1));
}

describe("marking", () => {
  it("marks one email, which stays in place with its status, and undoes it", async () => {
    await open();
    await user.click(markOf(2, "Keep"));
    expect(await screen.findByText("Marked Keep.")).toBeVisible();
    expect(server.marks()).toEqual([{ ids: ["m2"], status: "keep" }]);
    await waitFor(() =>
      expect(markOf(2, "Keep")).toHaveAttribute("aria-pressed", "true"),
    );
    expect(article(2)).toHaveClass("leaving");
    expect(screen.getAllByRole("article")).toHaveLength(3);

    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(await screen.findByText("Undone.")).toBeVisible();
    await waitFor(() => expect(article(2)).not.toHaveClass("leaving"));
  });

  it("puts an email back to Unreviewed by pressing its mark again", async () => {
    await open();
    await user.click(markOf(1, "Keep"));
    await waitFor(() => expect(article(1)).toHaveClass("leaving"));
    await user.click(markOf(1, "Keep"));
    await waitFor(() =>
      expect(server.marks().at(-1)!.status).toBe("unreviewed"),
    );
  });

  it("names the queue and its new total", async () => {
    await open();
    await user.click(markOf(1, "Downsize"));
    expect(
      await screen.findByText(
        "Added to the queue: Downsize. The queue has 1 email, about 1 MB to free.",
      ),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "View queue" })).toBeVisible();
  });

  it("says why a mark can't apply, and marks nothing", async () => {
    server.rows[0].marks = ["keep", "remove"];
    await open();
    const downsize = markOf(1, "Downsize");
    expect(downsize).toHaveAttribute("aria-disabled", "true");
    await user.click(downsize);
    expect(
      screen.getByText("This email has no pictures or videos to downsize."),
    ).toBeVisible();
    expect(server.marks()).toEqual([]);
  });

  it("says how many of a selection were skipped", async () => {
    server.rows[0].marks = ["keep", "remove"];
    await open();
    await user.click(screen.getByRole("button", { name: "Select all" }));
    await user.click(
      within(screen.getByRole("region", { name: "Selection" })).getByRole(
        "button",
        { name: "Downsize" },
      ),
    );
    expect(
      await screen.findByText(
        /Added 2 emails to the queue.*1 has no pictures or videos and was left as it was\./,
      ),
    ).toBeVisible();
  });

  it("says so when a mark couldn't be saved", async () => {
    await open();
    fetchMock.mockRejectedValue(new Error("stopped"));
    await user.click(markOf(1, "Keep"));
    expect(await screen.findByText(/couldn't be saved/)).toBeVisible();
  });
});

describe("selecting", () => {
  it("selects a range with Shift-click, and marks and clears it", async () => {
    server.rows = plainRows(5);
    await open();
    await user.click(check(2));
    await user.keyboard("{Shift>}");
    await user.click(check(4));
    await user.keyboard("{/Shift}");
    const bar = screen.getByRole("region", { name: "Selection" });
    expect(within(bar).getByText("3 selected, 90 MB")).toBeVisible();
    await user.click(within(bar).getByRole("button", { name: "Keep" }));
    await waitFor(() =>
      expect(server.marks()).toEqual([
        { ids: ["m2", "m3", "m4"], status: "keep" },
      ]),
    );
    expect(screen.queryByRole("region", { name: "Selection" })).toBeNull();
  });

  it("selects from the row last clicked, not only the last checkbox", async () => {
    server.rows = plainRows(5);
    await open();
    await user.click(screen.getByText("Subject 1"));
    await user.keyboard("{Shift>}");
    await user.click(check(3));
    await user.keyboard("{/Shift}");
    expect(screen.getByText(/^3 selected/)).toBeVisible();
  });

  it("clears the selection when the filters change", async () => {
    await open();
    await user.click(check(1));
    await user.click(await screen.findByRole("button", { name: /^Pictures/ }));
    await waitFor(() => expect(check(1)).not.toBeChecked());
    expect(screen.queryByRole("region", { name: "Selection" })).toBeNull();
  });
});

describe("messages after a mark", () => {
  it("still offer Undo for the last mark after one that can't apply", async () => {
    server.rows[1].marks = ["keep", "remove"];
    await open();
    await user.click(markOf(1, "Keep"));
    await screen.findByText("Marked Keep.");
    await user.click(markOf(2, "Downsize"));
    await user.click(
      screen.getByRole("button", { name: "Undo the last mark" }),
    );
    expect(await screen.findByText("Undone.")).toBeVisible();
  });

  it("can be reached while a preview is open", async () => {
    await open();
    await user.click(screen.getByRole("button", { name: /photo10.jpg/ }));
    const dialog = await screen.findByRole("dialog");
    await user.keyboard("k");
    expect(await within(dialog).findByText("Marked Keep.")).toBeVisible();
    expect(within(dialog).getByRole("button", { name: "Undo" })).toBeVisible();
  });

  it("say when a mark can no longer be undone", async () => {
    await open();
    await user.click(markOf(1, "Keep"));
    await screen.findByText("Marked Keep.");
    fetchMock.mockResolvedValue(new Response("{}", { status: 410 }));
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(
      await screen.findByText("That can't be undone any more."),
    ).toBeVisible();
  });
});

describe("conversations", () => {
  it("opens the rest of a conversation under its row, where it can be marked", async () => {
    server.rows = plainRows(3);
    server.rows[0].conversation = 1;
    server.others = [
      row(9, { thread_id: "t1", status: "keep", conversation: 1 }),
    ];
    await open();
    await user.click(check(2));
    await user.click(
      screen.getByRole("button", { name: "1 more in this conversation" }),
    );
    await screen.findByText("Subject 9");
    const names = screen
      .getAllByRole("article")
      .map((a) => a.querySelector(".row-subject")!.textContent);
    expect(names).toEqual(["Subject 1", "Subject 9", "Subject 2", "Subject 3"]);
    expect(check(2)).toBeChecked();

    await user.click(check(9));
    expect(screen.getByText(/2 selected/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Hide conversation" }));
    // What is hidden is no longer selected.
    expect(screen.getByText(/1 selected/)).toBeVisible();
  });
});

describe("the queue", () => {
  it("shows only queued emails, without filters, and drops one marked Keep at once", async () => {
    server.rows = plainRows(3);
    server.rows[0].status = "remove";
    server.rows[1].status = "remove";
    render(<App />);
    act(() => FakeEventSource.send(server.state()));
    await screen.findByText("Subject 3");
    expect(screen.queryByText("Subject 1")).toBeNull();

    await user.click(screen.getByRole("button", { name: /^Queue/ }));
    await screen.findByText("Subject 1");
    expect(screen.getByText("2 emails, 2 MB to free")).toBeVisible();
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.queryByRole("region", { name: "Filters" })).toBeNull();
    expect(server.lists().at(-1)!.view).toBe("queue");

    await user.click(markOf(1, "Keep"));
    await waitFor(() => expect(screen.queryByText("Subject 1")).toBeNull());
    expect(screen.getByText("Subject 2")).toBeVisible();
  });

  it("says what to do when it's empty", async () => {
    await open(server.state());
    await user.click(screen.getByRole("button", { name: /^Queue/ }));
    expect(await screen.findByText("Nothing is queued.")).toBeVisible();
  });

  it("shows how far the person has got", async () => {
    server.rows[0].status = "keep";
    render(<App />);
    act(() => FakeEventSource.send(server.state()));
    expect(await screen.findByText("1 of 3 reviewed")).toBeVisible();
    expect(screen.getByRole("button", { name: /^Review/ })).toHaveTextContent(
      "2 left",
    );
  });
});

describe("keyboard", () => {
  it("moves, marks the current row and goes on to the next", async () => {
    await open();
    await user.keyboard("{ArrowDown}");
    expect(article(1)).toHaveFocus();
    await user.keyboard("k");
    await waitFor(() =>
      expect(server.marks()).toEqual([{ ids: ["m1"], status: "keep" }]),
    );
    expect(article(2)).toHaveFocus();
    await user.keyboard("r");
    await waitFor(() =>
      expect(server.marks().at(-1)).toEqual({ ids: ["m2"], status: "remove" }),
    );
  });

  it("marks nothing until a row is current", async () => {
    await open();
    await user.keyboard("k");
    expect(server.marks()).toEqual([]);
    expect(article(1)).toHaveClass("current");
  });

  it("selects with Space and Shift + arrows, shrinks the range, marks it, and Esc clears", async () => {
    server.rows = plainRows(5);
    await open();
    await user.keyboard("{ArrowDown}{Shift>}{ArrowDown}{ArrowDown}{/Shift}");
    expect(screen.getByText(/3 selected/)).toBeVisible();
    await user.keyboard("{Shift>}{ArrowUp}{/Shift}");
    expect(screen.getByText(/2 selected/)).toBeVisible();
    await user.keyboard("{Escape}");
    expect(screen.queryByText(/selected/)).toBeNull();
    await user.keyboard(" ");
    expect(check(2)).toBeChecked();
    await user.keyboard("d");
    await waitFor(() =>
      expect(server.marks()).toEqual([{ ids: ["m2"], status: "downsize" }]),
    );
  });

  it("steps through attachments and previews one, where the marks work too", async () => {
    await open();
    await user.keyboard("{ArrowDown}{ArrowRight}{ArrowRight}{Enter}");
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("photo11.jpg")).toBeVisible();
    await user.keyboard("k");
    await waitFor(() =>
      expect(server.marks()).toEqual([{ ids: ["m1"], status: "keep" }]),
    );
    await waitFor(() =>
      expect(
        within(dialog).getByRole("button", { name: "Keep" }),
      ).toHaveAttribute("aria-pressed", "true"),
    );
  });

  it("types in the search box instead of marking", async () => {
    await open();
    await user.keyboard("{ArrowDown}/");
    expect(screen.getByRole("searchbox")).toHaveFocus();
    await user.keyboard("kurd");
    expect(screen.getByRole("searchbox")).toHaveValue("kurd");
    expect(server.marks()).toEqual([]);
  });

  it("does nothing with Ctrl or Cmd, which belong to the browser", async () => {
    await open();
    await user.keyboard("{ArrowDown}{Meta>}r{/Meta}{Control>}d{/Control}");
    expect(server.marks()).toEqual([]);
  });

  it("shows the shortcuts with ?", async () => {
    await open();
    await user.keyboard("?");
    expect(
      await screen.findByRole("heading", { name: "Keyboard shortcuts" }),
    ).toBeVisible();
    await user.keyboard("k");
    expect(server.marks()).toEqual([]);
  });
});
