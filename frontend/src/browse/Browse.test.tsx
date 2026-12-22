import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../App";
import type {
  AppState,
  Choice,
  Count,
  Facets,
  Filters,
  ListRequest,
  PastEmail,
  PastRun,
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
  thumbnails_resume: null,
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
    problem: null,
    cannot: null,
    marks: ["keep", "remove"],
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
  runs: PastRun[] = [];
  past: PastEmail[] = []; // in every run, two at a time
  result: { text: string | null; problem: string | null } = {
    text: "Dear Pat,\n\n[Attachments removed:\nphoto10.jpg (2.4 MB)]",
    problem: null,
  };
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
      const status = (["unreviewed", "keep", "failed", "all"] as const).map(
        (value) => {
          const shown = this.matching({ ...filters, status: value });
          return count(value, value, shown.length, total(shown));
        },
      );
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
      const { ids, status } = body as { ids: string[]; status: Choice };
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
        signed: ids.length - marked,
        running: 0,
        nothing_to_downsize: 0,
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
    if (path === "/api/runs" && method === "GET") return json(this.runs);
    if (/^\/api\/runs\/\d+\/emails/.test(path)) {
      const offset = Number(path.split("offset=")[1]);
      return json({
        emails: this.past.slice(offset, offset + 2),
        more: this.past.length > offset + 2,
      });
    }
    if (path.endsWith("/result")) return json(this.result);
    if (path.startsWith("/api/messages/"))
      return json({ text: "Dear Pat,\n\nThe photos from Sunday." });
    return new Response(null, { status: 204 });
  }

  /** What was asked of the server that changes something, other than marks and saved places. */
  actions(): string[] {
    return this.asked
      .filter((a) => a.method === "POST" && /runs|cleaned/.test(a.path))
      .map((a) => a.path);
  }

  /** The emails sent to be marked, by each mark. */
  marks(): { ids: string[]; status: Choice }[] {
    return this.asked
      .filter((a) => a.path === "/api/marks")
      .map((a) => a.body as { ids: string[]; status: Choice });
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

  it("says when thumbnails carry on after the daily limit", async () => {
    const resume = new Date();
    resume.setHours(23, 15, 0, 0);
    await open({ thumbnails_resume: resume.toISOString() });
    expect(
      screen.getByText(/without a thumbnail/, { selector: "[role=status]" }),
    ).toHaveTextContent(/until today at 11:15/);
    expect(
      screen.getByRole("button", { name: "Check for new emails" }),
    ).toBeVisible();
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
    await user.click(markOf(1, "Remove attachments"));
    expect(
      await screen.findByText(
        "Added to the queue: Remove attachments. The queue has 1 email, 1 MB to free.",
      ),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "View queue" })).toBeVisible();
  });

  it("says why a mark can't apply, and marks nothing", async () => {
    server.rows[0].marks = ["keep"];
    server.rows[0].cannot = "signed";
    await open();
    const remove = markOf(1, "Remove attachments");
    expect(remove).toHaveAttribute("aria-disabled", "true");
    await user.click(remove);
    expect(
      screen.getByText(/^This email is signed or encrypted/),
    ).toBeVisible();
    expect(server.marks()).toEqual([]);
  });

  it("says how many of a selection were skipped", async () => {
    server.rows[0].marks = ["keep"];
    await open();
    await user.click(screen.getByRole("button", { name: "Select all" }));
    await user.click(
      within(screen.getByRole("region", { name: "Selection" })).getByRole(
        "button",
        { name: "Remove attachments" },
      ),
    );
    expect(
      await screen.findByText(
        /Added 2 emails to the queue.*1 is signed or encrypted and was left as it was\./,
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
    server.rows[1].marks = ["keep"];
    server.rows[1].cannot = "draft";
    await open();
    await user.click(markOf(1, "Keep"));
    await screen.findByText("Marked Keep.");
    await user.click(markOf(2, "Remove attachments"));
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
    await user.keyboard("r");
    await waitFor(() =>
      expect(server.marks()).toEqual([{ ids: ["m2"], status: "remove" }]),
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
    await user.keyboard("{ArrowDown}{Meta>}r{/Meta}{Control>}k{/Control}");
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

describe("Downsize, which isn't built yet", () => {
  it("is offered nowhere", async () => {
    await open();
    await user.click(check(1));
    expect(screen.queryByRole("button", { name: "Downsize" })).toBeNull();
    await user.keyboard("{Escape}{ArrowDown}d");
    expect(server.marks()).toEqual([]);
    await user.keyboard("?");
    await screen.findByRole("heading", { name: "Keyboard shortcuts" });
    expect(screen.queryByText(/downsize/i)).toBeNull();
  });
});

const running = {
  kind: "clean" as const,
  done: 38,
  failed: 0,
  total: 212,
  phase: "working" as const,
  stopping: false,
  seconds_left: 300,
  retry_at: null,
};
const ended = {
  kind: "clean" as const,
  ended: "finished" as const,
  done: 2,
  failed: 0,
  left: 0,
  size: 5_000_000,
};
const send = (state: Partial<AppState>) =>
  act(() => FakeEventSource.send({ ...server.state(), ...state }));

describe("running the queue", () => {
  async function openQueue(state: Partial<AppState> = {}) {
    server.rows = plainRows(3);
    server.rows[0].status = server.rows[1].status = "remove";
    render(<App />);
    send(state);
    await screen.findByText("Subject 3");
    await user.click(screen.getByRole("button", { name: /^Queue/ }));
    await screen.findByText("Subject 1");
  }

  it("shows what an email will say, and nothing is changed", async () => {
    await openQueue();
    await user.click(
      within(article(1)).getByRole("button", { name: "See result" }),
    );
    expect(await screen.findByText(/Attachments removed:/)).toBeVisible();
    expect(server.actions()).toEqual([]);
  });

  it("shows why an email can't be cleaned instead of its result", async () => {
    server.result = { text: null, problem: "nothing" };
    await openQueue();
    await user.click(
      within(article(1)).getByRole("button", { name: "See result" }),
    );
    expect(
      await screen.findByText(
        "This email can't be cleaned. It has no attachments to remove.",
      ),
    ).toBeVisible();
  });

  it("asks first, and says the attachments aren't saved", async () => {
    await openQueue();
    await user.click(screen.getByRole("button", { name: "Run queue" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Remove the attachments from 2 emails?");
    expect(dialog).toHaveTextContent("aren't saved to this computer");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(server.actions()).toEqual([]);

    await user.click(screen.getByRole("button", { name: "Run queue" }));
    await user.click(
      await screen.findByRole("button", { name: "Clean 2 emails" }),
    );
    await waitFor(() => expect(server.actions()).toEqual(["/api/runs"]));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
  });

  it("says so when the run couldn't be started", async () => {
    await openQueue();
    await user.click(screen.getByRole("button", { name: "Run queue" }));
    fetchMock.mockRejectedValue(new Error("stopped"));
    await user.click(
      await screen.findByRole("button", { name: "Clean 2 emails" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "couldn't be started",
    );
  });

  it("shows its progress on every page, and can be stopped", async () => {
    await open(server.state());
    send({ run: running });
    expect(
      screen.getByText("Cleaned 38 of 212. About 5 minutes left."),
    ).toBeVisible();
    expect(screen.getByRole("progressbar")).toHaveAttribute(
      "aria-valuenow",
      "38",
    );
    expect(screen.getByRole("button", { name: /^Queue/ })).toHaveTextContent(
      "Cleaning 38 of 212…",
    );
    await user.click(screen.getByRole("button", { name: "Stop the run" }));
    expect(server.actions()).toEqual(["/api/runs/stop"]);
    send({ run: { ...running, stopping: true } });
    expect(screen.queryByRole("button", { name: "Stop the run" })).toBeNull();
    expect(screen.getByText(/Finishing the email in progress/)).toBeVisible();
  });

  it("fetches the rows again when it starts, as its emails can't be marked now", async () => {
    await openQueue();
    server.rows[0].cannot = "running";
    server.rows[0].marks = [];
    send({ run: running });
    expect(screen.getAllByText(/^Cleaned 38 of 212/)).toHaveLength(1);
    await waitFor(() =>
      expect(markOf(1, "Keep")).toHaveAttribute("aria-disabled", "true"),
    );
    await user.click(markOf(1, "Keep"));
    expect(screen.getByText("This email is being cleaned now.")).toBeVisible();
    expect(server.marks()).toEqual([]);
  });

  it("can't be started while an undo is under way", async () => {
    await openQueue({ run: { ...running, kind: "undo" } });
    expect(screen.getByRole("button", { name: /^Run queue/ })).toBeDisabled();
  });

  it("announces how it ended in an area that was already there", async () => {
    await open(server.state());
    send({ run: running });
    const area = document.querySelector(".run-status [role=status]")!;
    expect(area).toBeEmptyDOMElement();
    send({ run_ended: { ...ended, seconds: 19 } });
    expect(area).toHaveTextContent("Cleaned 2 emails in 19 seconds.");
    expect(area).toBeInTheDocument();
  });

  it("doesn't blame Google for the app's own daily limit", async () => {
    await open(server.state());
    const retry_at = new Date(Date.now() + 1000).toISOString();
    send({ run: { ...running, phase: "daily_limit", retry_at } });
    expect(screen.getByText(/as it allows itself in a day/)).toBeVisible();
    expect(screen.queryByText(/Google has asked/)).toBeNull();
  });

  it("explains a wait asked for by Google", async () => {
    await open(server.state());
    const retry_at = new Date(Date.now() + 1000).toISOString();
    send({ run: { ...running, phase: "paused", retry_at } });
    expect(
      screen.getByText(/To keep your account safe, it carries on by itself/),
    ).toBeVisible();
  });

  it("says how it ended until that's dismissed, and leads to the failed emails", async () => {
    server.rows[1].status = "failed";
    server.rows[1].problem = "check";
    await open(server.state());
    send({ run_ended: { ...ended, failed: 1 } });
    expect(screen.getByText(/^Cleaned 2 emails\. 1 email/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(server.actions()).toEqual(["/api/runs/seen"]);

    await user.click(
      screen.getByRole("button", { name: "Show failed emails" }),
    );
    await waitFor(() => expect(server.lastFilters().status).toBe("failed"));
    expect(
      await screen.findByText(/Couldn't be cleaned\. The cleaned copy didn't/),
    ).toBeVisible();
  });
});

describe("history", () => {
  const savings = {
    freed: 1_000_000,
    in_trash: 5_000_000,
    emails: 3,
    runs: 1,
  };

  function pastEmail(id: number, overrides: Partial<PastEmail> = {}) {
    return {
      id,
      state: "cleaned" as const,
      reason: null,
      thread_id: `t${id}`,
      date: "2019-03-14T12:00:00Z",
      sender_name: `Sender ${id}`,
      sender_address: `s${id}@example.com`,
      subject: `Past ${id}`,
      files: [{ name: `old${id}.jpg`, size: 2_000_000 }],
      size: 2_000_000,
      undo_until: "2019-04-14T12:00:00Z",
      ...overrides,
    };
  }

  async function openHistory(state: Partial<AppState> = {}) {
    server.runs = [
      {
        id: 4,
        started_at: "2019-03-15T12:00:00Z",
        ended: "finished",
        seconds: 754,
        cleaned: 3,
        failed: 1,
        in_trash: 2,
        undone: 0,
        size: 6_000_000,
      },
    ];
    server.past = [
      pastEmail(1, { state: "failed", reason: "date", undo_until: null }),
      pastEmail(2),
      pastEmail(3, { state: "freed", undo_until: null }),
    ];
    render(<App />);
    send({ savings, ...state });
    await screen.findByText("Subject 1");
    await user.click(screen.getByRole("button", { name: /^History/ }));
    await screen.findByText(/^3 emails cleaned/);
  }

  it("says how long a run took, and leads back to Review", async () => {
    await openHistory();
    expect(screen.getByText(/^3 emails cleaned/)).toHaveTextContent(
      "3 emails cleaned, 1 failed, in 13 minutes",
    );
    await user.click(screen.getByRole("button", { name: "← Back to Review" }));
    expect(await screen.findByText("Emails with attachments")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Back to Review/ })).toBeNull();
  });

  it("lists a run's emails, with what was removed and what failed", async () => {
    await openHistory();
    await user.click(
      screen.getByRole("button", { expanded: false, name: /2019/ }),
    );
    expect(await screen.findByText("Removed old2.jpg (2 MB)")).toBeVisible();
    expect(screen.getByText(/^Its date doesn't match/)).toBeVisible();
    expect(screen.queryByText("Past 3")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByText("Past 3")).toBeVisible();
    // Only an original still in Trash can be put back.
    expect(screen.getAllByRole("button", { name: /^Undo “/ })).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Undo “Past 2”" }));
    expect(server.actions()).toEqual(["/api/cleaned/2/undo"]);
  });

  it("warns about a copy that was never found to match", async () => {
    await openHistory();
    server.past = [pastEmail(2, { reason: "check" })];
    await user.click(
      screen.getByRole("button", { expanded: false, name: /2019/ }),
    );
    expect(
      await screen.findByText(/may be incomplete\. Undo brings/),
    ).toBeVisible();
  });

  it("asks before undoing a whole run", async () => {
    await openHistory();
    await user.click(screen.getByRole("button", { name: "Undo run" }));
    expect(await screen.findByRole("alertdialog")).toHaveTextContent(
      "Put back 2 emails?",
    );
    expect(server.actions()).toEqual([]);
    await user.click(screen.getByRole("button", { name: "Put back" }));
    expect(server.actions()).toEqual(["/api/runs/4/undo"]);
  });

  it("can't undo while a run is in progress", async () => {
    await openHistory({ run: running });
    expect(screen.getByRole("button", { name: "Undo run" })).toBeDisabled();
  });

  it("never marks emails in the list behind it", async () => {
    await openHistory();
    await user.keyboard("{ArrowDown}kr");
    expect(server.marks()).toEqual([]);
  });
});
