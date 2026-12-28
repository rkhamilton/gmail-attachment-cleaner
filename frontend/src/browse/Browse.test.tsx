import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../App";
import type {
  AppState,
  Choice,
  Count,
  DownsizeSettings,
  Facets,
  Filters,
  ListRequest,
  PastEmail,
  PastRun,
  Place,
  Queue,
  Row,
  Status,
  Tile,
} from "../api/client";
import { FakeEventSource, fetchMock } from "../test-setup";

const browsing: AppState = {
  view: "browse",
  key_added: true,
  account: "pat@example.com",
  session: "s1",
  accounts: [{ address: "pat@example.com", signed_in: true }],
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
    shrinks: [],
    downsize: null,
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
  queued: 0,
  cleaning: 0,
  cleaned: 0,
  who: [count("others", "Received", 2), count("me", "Sent by you", 1)],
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
    count("other", "Other files", 0),
  ],
  sizes: [count("over_25", "Over 25 MB", 3)],
  labels: [count("\\Inbox", "Inbox", 2), count("Family", "Family", 1)],
  repeated: count("repeated", "Repeated files", 1),
};

interface Mark {
  ids: string[];
  status: Choice;
  downsize?: DownsizeSettings;
}

/** A stand-in for the app's server: answers the browsing API and records what was asked. */
class FakeServer {
  rows: Row[] = [
    row(1),
    row(2),
    row(3, {
      from_me: true,
      recipients: [
        { name: "Ann Lee", address: "ann@example.org" },
        { name: "Bo", address: "bo@example.org" },
      ],
      recipient_count: 3,
    }),
  ];
  place: Place = {
    filters: noFilters(),
    sort: "biggest",
    thumbnail_size: "small",
    first_email: null,
    year: null,
  };
  others: Row[] = []; // in conversations, but not matching any list
  cleaned = 0; // emails already cleaned from the people chosen
  runs: PastRun[] = [];
  time = { seconds: 60, days: 1 }; // what cleaning is expected to take
  offline = false; // files can't be downloaded
  damaged = false; // or can't be read
  intercepted = false; // nothing can be read, because something on the way would see it
  past: PastEmail[] = []; // in every run, two at a time
  result: { text: string | null; problem: string | null } = {
    text: "Dear Pat,\n\n[Attachments removed:\nphoto10.jpg (2.4 MB)]",
    problem: null,
  };
  private before: Row[] = [];
  asked: { path: string; method: string; body: unknown }[] = [];

  constructor() {
    fetchMock.mockImplementation(async (input, init) => {
      const path = String(input).replace("?session=s1", "");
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
      const status = (
        ["unreviewed", "keep", "skipped", "failed", "all"] as const
      ).map((value) => {
        const shown = this.matching({ ...filters, status: value });
        return count(value, value, shown.length, total(shown));
      });
      return json({ ...facets, status, cleaned: this.cleaned });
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
      const { ids, status, downsize } = body as Mark;
      this.before = structuredClone(this.rows);
      const skipped = new Set(ids);
      for (const r of [...this.rows, ...this.others]) {
        if (!ids.includes(r.id)) continue;
        if (status !== "unreviewed" && !r.marks.includes(status)) continue;
        r.status = status;
        r.downsize = downsize ?? null;
        r.frees = isQueued(status) ? 1_000_000 : null;
        skipped.delete(r.id);
      }
      const marked = ids.length - skipped.size;
      return json({
        marked,
        drafts: 0,
        signed: skipped.size,
        running: 0,
        nothing_to_downsize: 0,
        skipped: [...skipped],
        undo: marked ? 7 : null,
        queue: this.queue(),
      });
    }
    if (path === "/api/marks/estimate") {
      const { ids, settings } = body as {
        ids: string[];
        settings: DownsizeSettings;
      };
      const can = this.rows.filter(
        (r) => ids.includes(r.id) && r.marks.includes("downsize"),
      );
      const n = can.length;
      return json({
        emails: n,
        photos: can.filter((r) => r.shrinks.includes("photo")).length,
        videos: can.filter((r) => r.shrinks.includes("video")).length,
        untouched: can.some((r) => r.shrinks.includes("photo"))
          ? []
          : ["picture"],
        frees: (n * 1_000_000) / settings.megapixels,
        photo_size: settings.megapixels * 100_000,
        ...this.time,
      });
    }
    if (path === "/api/marks/7/undo") {
      this.rows = this.before;
      return new Response(null, { status: 204 });
    }
    if (path.startsWith("/api/attachments/") && this.offline)
      return json({ detail: "offline" }, 503);
    if (path.startsWith("/api/attachments/") && this.damaged)
      return json({ detail: "damaged" }, 422);
    if (/^\/api\/(attachments|messages)\//.test(path) && this.intercepted)
      return json({ detail: "intercepted" }, 502);
    if (/^\/api\/attachments\/\d+\/(open|thumbnail)$/.test(path))
      return new Response(null, { status: 204 });
    if (path.startsWith("/api/attachments/") && path.endsWith("/save"))
      return json({ name: "2019-03-14 photo10.jpg", folder: "Sender 1" });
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
  marks(): Mark[] {
    return this.asked
      .filter((a) => a.path === "/api/marks")
      .map((a) => a.body as Mark);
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
      adds: 0,
      download: 0,
      ...this.time,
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
    repeated: false,
    search: "",
  };
}

let server: FakeServer;
let user: ReturnType<typeof userEvent.setup>;

beforeEach(() => {
  localStorage.clear();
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
    expect(await screen.findByText("3 emails, 90 MB")).toBeVisible();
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
    expect(within(first).getByText(/Here are the photos/)).toBeVisible();
    expect(
      within(first)
        .getByRole("button", { name: /photo10.jpg/ })
        .querySelector("img"),
    ).toHaveAttribute("src", "/api/thumbnails/10?session=s1");
  });

  it("shows the whole message as plain text on request, with the way to Gmail", async () => {
    await open();
    const first = screen.getByRole("article", { name: "Sender 1: Subject 1" });
    await user.click(
      within(first).getByRole("button", {
        name: "Read “Subject 1” from Sender 1",
      }),
    );
    expect(
      await within(first).findByText(/The photos from Sunday/),
    ).toBeVisible();
    expect(
      within(first).getByRole("link", { name: /Open “Subject 1” in Gmail/ }),
    ).toHaveAttribute(
      "href",
      "https://mail.google.com/mail/?authuser=pat%40example.com#all/t1",
    );
  });

  it("tells the app which rows are on screen", async () => {
    await open();
    await waitFor(() =>
      expect(server.asked.some((a) => a.path === "/api/window")).toBe(true),
    );
    // Once the rows are loaded, with the pictures that have room in them.
    await waitFor(() =>
      expect(
        server.asked.findLast((a) => a.path === "/api/window")!.body,
      ).toMatchObject({
        screen: ["m1", "m2", "m3"],
        pictures: [10, 11, 20, 21, 30, 31],
      }),
    );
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

const facet = (name: RegExp) => screen.findByRole("checkbox", { name });

describe("filters", () => {
  it("clears the recipients chosen when Sent by you is no longer the only choice", async () => {
    await open();
    await user.click(screen.getByText("More filters"));
    await user.click(await facet(/^Sent by you/));
    await waitFor(() => expect(server.lastFilters().who).toEqual(["me"]));
    await user.click(await facet(/^Sender 1/));
    await waitFor(() =>
      expect(server.lastFilters().people).toEqual(["s1@example.com"]),
    );
    await user.click(await facet(/^Received/));
    await waitFor(() =>
      expect(server.lastFilters()).toMatchObject({
        who: ["me", "others"],
        people: [],
      }),
    );
  });

  it("narrows the list to a sender and shows it as a chip", async () => {
    await open();
    await user.click(await facet(/^Sender 2/));
    await waitFor(() =>
      expect(server.lastFilters().people).toEqual(["s2@example.com"]),
    );
    const chip = await screen.findByRole("button", {
      name: "Remove filter: Sender 2",
    });
    await user.click(chip);
    await waitFor(() => expect(server.lastFilters().people).toEqual([]));
  });

  it("chooses several values, and takes one out again", async () => {
    await open();
    await user.click(await facet(/^Pictures/));
    await user.click(await facet(/^Documents/));
    await waitFor(() =>
      expect(server.lastFilters().kinds).toEqual(["picture", "document"]),
    );
    await user.click(await facet(/^Pictures/));
    await waitFor(() =>
      expect(server.lastFilters().kinds).toEqual(["document"]),
    );
  });

  it("clears every filter at once", async () => {
    await open();
    await user.click(await facet(/^Pictures/));
    await user.click(screen.getByText("More filters"));
    await user.click(await facet(/^Family/));
    await user.click(screen.getByRole("button", { name: "Show all emails" }));
    await waitFor(() =>
      expect(server.lastFilters()).toMatchObject({ kinds: [], labels: [] }),
    );
  });

  it("lists only repeated files, says what is kept, and lists the rest again", async () => {
    await open();
    await user.click(await facet(/^Repeated files/));
    await waitFor(() => expect(server.lastFilters().repeated).toBe(true));
    expect(screen.getByText(/the app checks that the earlier/)).toBeVisible();
    await user.click(article(1));
    await user.keyboard("rr"); // the first shows which row it would act on
    await waitFor(() =>
      expect(server.marks()).toEqual([
        { ids: ["m1"], status: "remove", repeated: true },
      ]),
    );
    await user.click(
      screen.getByRole("button", { name: "Remove filter: Repeated files" }),
    );
    await waitFor(() => expect(server.lastFilters().repeated).toBe(false));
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
      await screen.findByRole("heading", { name: "No emails match" }),
    ).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Show all emails" }));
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

  it("shows the year under the mouse beside the title, until the mouse leaves", async () => {
    await open();
    const bar = await screen.findByRole("button", { name: /^2019:/ });
    const title = screen.getByRole("heading", { name: "Year" }).parentElement!;
    await user.hover(bar);
    expect(title).toHaveTextContent("Year2019 2 KB");
    await user.unhover(bar);
    expect(title).toHaveTextContent(/^Year$/);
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
  it("shows a picture full size and steps to the next file", async () => {
    server.rows[0].attachments[0].thumbnail = "ready";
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
    await user.click(
      within(dialog).getByRole("button", { name: "Play video" }),
    );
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
      await screen.findByRole("button", { name: "Open in default app" }),
    );
    expect(
      await screen.findByText("Opened in this computer's default app."),
    ).toBeVisible();
    expect(
      server.asked.some(
        (a) => a.path === "/api/attachments/7/open" && a.method === "POST",
      ),
    ).toBe(true);
  });

  it("says when a file is damaged, instead of to try again", async () => {
    server.damaged = true;
    await open();
    await user.click(screen.getByRole("button", { name: /photo10.jpg/ }));
    const dialog = await screen.findByRole("dialog");
    await user.click(
      await within(dialog).findByRole("button", {
        name: "Open in default app",
      }),
    );
    expect(
      await within(dialog).findByText(/^This file is damaged/),
    ).toBeVisible();
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(within(dialog).getAllByText(/^This file is damaged/)).toHaveLength(
        2,
      ),
    );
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
    await user.click(screen.getByRole("button", { name: "Large pictures" }));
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

describe("checking for new emails", () => {
  it("says when the app last checked, and checks again on request", async () => {
    await open();
    expect(screen.getByText(/Checked today at/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Check Gmail" }));
    expect(server.asked.some((a) => a.path === "/api/scan")).toBe(true);
  });

  it("explains a pause asked for by Gmail, with no way to cut it short", async () => {
    const retry = new Date();
    retry.setHours(23, 15, 0, 0);
    await open({ paused_until: retry.toISOString() });
    expect(
      screen
        .getByText(/^Gmail asked the app to slow down/)
        .closest("[role=status]"),
    ).toHaveTextContent(/today at 11:15/);
    expect(screen.queryByRole("button", { name: /Check|Try/ })).toBeNull();
  });

  it("says when thumbnails carry on after the daily limit", async () => {
    const resume = new Date();
    resume.setHours(23, 15, 0, 0);
    await open({ thumbnails_resume: resume.toISOString() });
    expect(
      screen.getByText(/today at 11:15/).closest("[role=status]"),
    ).toHaveTextContent(/today at 11:15/);
    expect(screen.getByRole("button", { name: "Check Gmail" })).toBeVisible();
  });
});

const article = (n: number) =>
  screen.getByRole("article", { name: new RegExp(`Subject ${n}`) });
const check = (n: number) =>
  screen.getByRole("checkbox", { name: `Select “Subject ${n}”` });
const button = (name: string) => screen.getByRole("button", { name });
const keep = (n: number) => button(`Keep the files in “Subject ${n}”`);
const remove = (n: number) => button(`Remove the files from “Subject ${n}”`);
const removeFromList = (n: number) =>
  button(`Remove “Subject ${n}” from the list`);
const goTo = (page: RegExp) =>
  user.click(
    within(screen.getByRole("navigation")).getByRole("button", { name: page }),
  );

/** Rows for a list where each sender is different and row 3 isn't special. */
function plainRows(n: number): Row[] {
  return Array.from({ length: n }, (_, i) => row(i + 1));
}

const selectAll = () => screen.getByRole("checkbox", { name: /^Select all/ });

describe("marking", () => {
  it("marks one email, which folds to a line in its place, and undoes it", async () => {
    await open();
    await user.click(keep(2));
    expect(
      await screen.findByText("1 email will keep its files.", {
        selector: ".notice",
      }),
    ).toBeVisible();
    expect(server.marks()).toEqual([{ ids: ["m2"], status: "keep" }]);
    await waitFor(() => expect(article(2)).toHaveClass("folded"));
    expect(screen.getAllByRole("article")).toHaveLength(3);

    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(await screen.findByText("Undone.")).toBeVisible();
    await waitFor(() => expect(article(2)).not.toHaveClass("folded"));
  });

  it("puts an email back by pressing Undo on its line", async () => {
    await open();
    await user.click(keep(1));
    await waitFor(() => expect(article(1)).toHaveClass("folded"));
    await user.click(button("Undo for “Subject 1”"));
    await waitFor(() =>
      expect(server.marks().at(-1)!.status).toBe("unreviewed"),
    );
  });

  it("names Ready to clean and its new total", async () => {
    await open();
    await user.click(remove(1));
    expect(
      await screen.findByText(
        "1 email added to Ready to clean. Total: 1 email, 1 MB.",
      ),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "View" })).toBeVisible();
  });

  it("says why a mark can't apply, and marks nothing", async () => {
    server.rows[0].marks = ["keep"];
    server.rows[0].cannot = "signed";
    await open();
    expect(remove(1)).toHaveAttribute("aria-disabled", "true");
    await user.click(remove(1));
    expect(
      screen.getByText(/^This email is signed or encrypted/),
    ).toBeVisible();
    expect(server.marks()).toEqual([]);
  });

  it("says how many of a selection were skipped", async () => {
    server.rows[0].marks = ["keep"];
    await open();
    await user.click(selectAll());
    await user.click(button("Remove files from 3 emails"));
    expect(
      await screen.findByText(
        /^2 emails added to Ready to clean.*1 is signed or encrypted and was not changed\./,
      ),
    ).toBeVisible();
    expect(article(1)).toBeVisible(); // still here to be decided on
  });

  it("says so when a mark couldn't be saved", async () => {
    await open();
    fetchMock.mockRejectedValue(new Error("stopped"));
    await user.click(keep(1));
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
    expect(within(bar).getByText("3 emails selected")).toBeVisible();
    expect(within(bar).getByText("90 MB")).toBeVisible();
    await user.click(within(bar).getByRole("button", { name: "Keep files" }));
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
    expect(screen.getByText("3 emails selected")).toBeVisible();
  });

  it("leaves out emails already decided on, which are folded away", async () => {
    await open();
    await user.click(keep(1));
    await waitFor(() => expect(article(1)).toHaveClass("folded"));
    await user.click(selectAll());
    await user.click(button("Remove files from 2 emails"));
    await waitFor(() =>
      expect(server.marks().at(-1)!.ids).toEqual(["m2", "m3"]),
    );
  });

  it("keeps the keyboard's place on Select all when it's ticked", async () => {
    await open(server.state());
    const box = selectAll();
    await user.click(box);
    expect(box).toBeInTheDocument();
    expect(box).toBeChecked();
    expect(box).toHaveFocus();
  });

  it("clears the selection when the filters change", async () => {
    await open();
    await user.click(check(1));
    await user.click(await facet(/^Pictures/));
    await waitFor(() => expect(check(1)).not.toBeChecked());
    expect(screen.queryByRole("region", { name: "Selection" })).toBeNull();
  });
});

describe("deciding on a whole list", () => {
  it("says what was done, and leads on to cleaning", async () => {
    server.rows = plainRows(2);
    await open(server.state());
    await user.click(selectAll());
    await user.click(button("Remove files from 2 emails"));
    expect(
      await screen.findByRole("heading", {
        name: "2 emails added to Ready to clean",
      }),
    ).toBeVisible();
    expect(screen.queryByRole("article")).toBeNull();
    send({});
    await user.click(button("Go to Ready to clean"));
    expect(await screen.findByText("Subject 1")).toBeVisible();
    expect(server.lists().at(-1)!.view).toBe("queue");
  });

  it("brings the list back when it's undone", async () => {
    await open();
    await user.click(selectAll());
    await user.click(button("Keep files"));
    await screen.findByRole("heading", {
      name: "3 emails will keep their files",
    });
    await user.click(button("Undo"));
    expect(await screen.findByText("Subject 1")).toBeVisible();
    expect(article(1)).not.toHaveClass("folded");
  });

  it("offers everyone else's emails after one person's", async () => {
    await open(server.state());
    await user.click(await facet(/^Sender 2/));
    await screen.findByRole("heading", { name: "Emails from Sender 2" });
    await waitFor(() => expect(screen.queryByText("Subject 1")).toBeNull());
    await user.click(await screen.findByRole("button", { name: /^Keep the/ }));
    send({});
    server.cleaned = 4;
    await goTo(/Ready to clean/);
    await goTo(/Choose emails/);
    expect(
      await screen.findByRole("heading", {
        name: "No more emails from Sender 2 to review",
      }),
    ).toBeVisible();
    expect(
      await screen.findByText("4 emails cleaned, 1 with files kept."),
    ).toBeVisible();
    await user.click(button("Show all 2 emails"));
    expect(await screen.findByText("Subject 1")).toBeVisible();
  });
});

describe("the first tip", () => {
  it("stays hidden once it's dismissed", async () => {
    await open();
    expect(screen.getByText(/^Your emails are kept/)).toBeVisible();
    await user.click(button("Hide this tip"));
    expect(screen.queryByText(/^Your emails are kept/)).toBeNull();
    cleanup();
    await open();
    expect(screen.queryByText(/^Your emails are kept/)).toBeNull();
  });
});

describe("messages after a mark", () => {
  it("still offer Undo for the last mark after one that can't apply", async () => {
    server.rows[1].marks = ["keep"];
    server.rows[1].cannot = "draft";
    await open();
    await user.click(keep(1));
    await screen.findByText("1 email will keep its files.", {
      selector: ".notice",
    });
    await user.click(remove(2));
    await user.click(
      screen.getByRole("button", { name: "Undo the last choice" }),
    );
    expect(await screen.findByText("Undone.")).toBeVisible();
  });

  it("can be reached while a preview is open", async () => {
    server.rows[0].attachments[0].thumbnail = "ready";
    await open();
    await user.click(screen.getByRole("button", { name: /photo10.jpg/ }));
    const dialog = await screen.findByRole("dialog");
    await user.keyboard("k");
    expect(
      await within(dialog).findByText("1 email will keep its files.", {
        selector: ".notice",
      }),
    ).toBeVisible();
    expect(within(dialog).getByRole("button", { name: "Undo" })).toBeVisible();
  });

  it("say when a mark can no longer be undone", async () => {
    await open();
    await user.click(keep(1));
    await screen.findByText("1 email will keep its files.", {
      selector: ".notice",
    });
    fetchMock.mockResolvedValue(new Response("{}", { status: 410 }));
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(
      await screen.findByText("This choice can no longer be undone."),
    ).toBeVisible();
  });
});

describe("conversations", () => {
  it("opens the rest of a conversation under its row, where it can be marked", async () => {
    server.rows = plainRows(3);
    server.rows[0].conversation = 1;
    server.others = [row(9, { thread_id: "t1", conversation: 1 })];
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
    expect(screen.getByText("2 emails selected")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Hide conversation" }));
    // What is hidden is no longer selected.
    expect(screen.getByText("1 email selected")).toBeVisible();
  });

  it("calls a selection all only when it's exactly the emails that match", async () => {
    server.rows = plainRows(3);
    server.rows[0].conversation = 1;
    server.others = [row(9, { thread_id: "t1", conversation: 1 })];
    await open();
    await user.click(button("1 more in this conversation"));
    await screen.findByText("Subject 9");

    await user.click(selectAll());
    expect(check(9)).not.toBeChecked();
    expect(screen.getByText("All 3 emails selected")).toBeVisible();
    await user.click(check(9));
    expect(screen.getByText("4 emails selected")).toBeVisible();

    await user.click(check(2)); // as many as match, but not the same ones
    expect(screen.getByText("3 emails selected")).toBeVisible();
    await user.click(button("Remove files from 3 emails"));
    expect(
      await screen.findByText(/^3 emails added to Ready to clean\./),
    ).toBeVisible();
    expect(article(2)).toBeVisible(); // the list stays, as not all of it was decided on
  });

  it("clears from the top checkbox when Select all has nothing to add", async () => {
    server.rows = plainRows(3);
    server.rows[0].conversation = 1;
    server.others = [row(9, { thread_id: "t1", conversation: 1 })];
    await open();
    await user.click(button("1 more in this conversation"));
    await screen.findByText("Subject 9");
    await user.click(selectAll());
    await user.click(check(9)); // every match and one more, so the box is only partly ticked

    await user.click(selectAll());
    expect(screen.queryByRole("region", { name: "Selection" })).toBeNull();
  });
});

describe("Ready to clean", () => {
  it("shows only what is ready, without filters, and drops one removed from it at once", async () => {
    server.rows = plainRows(3);
    server.rows[0].status = "remove";
    server.rows[1].status = "remove";
    render(<App />);
    act(() => FakeEventSource.send(server.state()));
    await screen.findByText("Subject 3");
    expect(screen.queryByText("Subject 1")).toBeNull();

    await goTo(/Ready to clean/);
    await screen.findByText("Subject 1");
    expect(screen.getByText("2 emails, 2 MB")).toBeVisible();
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.queryByRole("complementary", { name: "Filters" })).toBeNull();
    expect(server.lists().at(-1)!.view).toBe("queue");

    await user.click(removeFromList(1));
    await waitFor(() => expect(screen.queryByText("Subject 1")).toBeNull());
    expect(server.marks()).toEqual([{ ids: ["m1"], status: "unreviewed" }]);
    expect(screen.getByText("Subject 2")).toBeVisible();
    expect(screen.getByText(/^1 email removed from the list/)).toBeVisible();

    await goTo(/Choose emails/); // the message was about the other page
    expect(screen.queryByText(/^1 email removed from the list/)).toBeNull();
  });

  it("says what to do when it's empty", async () => {
    await open(server.state());
    await goTo(/Ready to clean/);
    expect(await screen.findByText("No emails to clean")).toBeVisible();
  });

  it("counts what is ready in the header, and what is left to decide", async () => {
    server.rows[0].status = "remove";
    render(<App />);
    act(() => FakeEventSource.send(server.state()));
    expect(await screen.findByText("2 emails, 60 MB")).toBeVisible();
    expect(
      within(screen.getByRole("navigation")).getByRole("button", {
        name: /Ready to clean/,
      }),
    ).toHaveTextContent(/1/);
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

  it("doesn't outline a clicked row, and a key then only shows which row it would act on", async () => {
    await open();
    await user.click(article(2));
    expect(document.querySelector(".row.current")).toBeNull();
    await user.keyboard("r");
    expect(article(2)).toHaveClass("current");
    expect(server.marks()).toEqual([]);
    await user.keyboard("r");
    await waitFor(() =>
      expect(server.marks()).toEqual([{ ids: ["m2"], status: "remove" }]),
    );
  });

  it("goes on with the arrows from a clicked row", async () => {
    await open();
    await user.click(article(1));
    await user.keyboard("{ArrowDown}");
    expect(article(2)).toHaveClass("current");
  });

  it("selects with Space and Shift + arrows, shrinks the range, marks it, and Esc clears", async () => {
    server.rows = plainRows(5);
    await open();
    await user.keyboard("{ArrowDown}{Shift>}{ArrowDown}{ArrowDown}{/Shift}");
    expect(screen.getByText("3 emails selected")).toBeVisible();
    await user.keyboard("{Shift>}{ArrowUp}{/Shift}");
    expect(screen.getByText("2 emails selected")).toBeVisible();
    await user.keyboard("{Escape}");
    expect(screen.queryByText(/ selected$/)).toBeNull();
    await user.keyboard(" ");
    expect(check(2)).toBeChecked();
    await user.keyboard("r");
    await waitFor(() =>
      expect(server.marks()).toEqual([{ ids: ["m2"], status: "remove" }]),
    );
  });

  it("steps through files and previews one, where the marks work too", async () => {
    await open();
    await user.keyboard("{ArrowDown}{ArrowRight}{ArrowRight}{Enter}");
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("photo11.jpg")).toBeVisible();
    await user.keyboard("k");
    await waitFor(() =>
      expect(server.marks()).toEqual([{ ids: ["m1"], status: "keep" }]),
    );
    expect(
      await within(dialog).findByText("The files in this email will be kept."),
    ).toBeVisible();
    await user.click(
      within(dialog).getByRole("button", { name: "Remove both files" }),
    );
    await waitFor(() =>
      expect(server.marks().at(-1)).toEqual({ ids: ["m1"], status: "remove" }),
    );
  });

  it("loads a picture in its row at the first click, and opens it once loaded", async () => {
    await open();
    await user.click(
      screen.getByRole("button", { name: /photo10.jpg.*Loads the picture/ }),
    );
    expect(server.asked).toContainEqual(
      expect.objectContaining({
        method: "POST",
        path: "/api/attachments/10/thumbnail",
      }),
    );
    expect(screen.queryByRole("dialog")).toBeNull();
    act(() =>
      FakeEventSource.sendEvent("previews", [
        { id: "m1", text_start: "Hi", thumbnails: { "10": "ready" } },
      ]),
    );
    await user.click(
      screen.getByRole("button", { name: /photo10.jpg.*Opens a preview/ }),
    );
    expect(await screen.findByRole("dialog")).toBeVisible();
  });

  it("opens the preview, which says why, when a picture can't be loaded", async () => {
    await open();
    server.offline = true;
    await user.click(screen.getByRole("button", { name: /photo10.jpg/ }));
    expect(await screen.findByRole("dialog")).toBeVisible();
  });

  it("shows pictures as loading only while they load by themselves", async () => {
    await open();
    const spinner = () =>
      screen
        .getByRole("button", { name: /photo10.jpg/ })
        .querySelector(".tile-spinner");
    expect(spinner()).not.toBeNull();
    act(() =>
      FakeEventSource.send({
        ...server.state(),
        thumbnails_resume: "2030-01-01T12:00:00Z",
      }),
    );
    expect(spinner()).toBeNull();
  });

  it("says so, wherever Gmail is read, when something would intercept it", async () => {
    await open();
    server.intercepted = true;
    const why = /such as antivirus software or the network/;
    await user.click(
      screen.getByRole("button", { name: /^Read “Subject 1” / }),
    );
    expect(await screen.findByText(why)).toBeVisible();
    await user.click(screen.getByRole("button", { name: /photo10.jpg/ }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText(why)).toBeVisible();
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(within(dialog).getAllByText(why)).toHaveLength(2),
    );
  });

  it("saves the file shown from the preview, and says where", async () => {
    await open();
    await user.keyboard("{ArrowDown}{Enter}");
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(
      await within(dialog).findByText("Saved in the “Sender 1” folder."),
    ).toBeVisible();
    expect(server.asked).toContainEqual(
      expect.objectContaining({
        method: "POST",
        path: "/api/attachments/10/save",
      }),
    );
    // The next file isn't saved yet.
    await user.keyboard("{ArrowRight}");
    expect(within(dialog).getByRole("button", { name: "Save" })).toBeVisible();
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
    expect(
      screen.getByRole("link", { name: "Save problem report" }),
    ).toHaveAttribute("href", "/api/problem-report");
  });
});

describe("Downsize", () => {
  const dialog = () => screen.findByRole("dialog");
  const canDownsize = (...rows: Row[]) =>
    rows.forEach((r) => {
      r.marks = ["keep", "remove", "downsize"];
      r.shrinks = ["photo"];
    });
  const settings: DownsizeSettings = {
    megapixels: 4,
    quality: 90,
    video_size: "720p",
    video_quality: "best",
  };

  it("offers the settings used last, and Enter accepts them", async () => {
    canDownsize(server.rows[0]);
    await open();
    act(() =>
      FakeEventSource.send({ ...server.state(), last_downsize: settings }),
    );
    await user.keyboard("{ArrowDown}d");
    expect(await dialog()).toHaveTextContent("Downsize 1 email");
    expect(await screen.findByRole("radio", { name: "4 MP" })).toBeChecked();
    expect(server.marks()).toEqual([]);
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(server.marks()).toEqual([
        { ids: ["m1"], status: "downsize", downsize: settings },
      ]),
    );
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("warns when cleaning the emails would take more than an hour", async () => {
    canDownsize(server.rows[0]);
    server.time = { seconds: 7200, days: 1 };
    await open();
    await user.keyboard("{ArrowDown}d");
    expect(
      await screen.findByText(/^Cleaning this email will take about 2 hours/),
    ).toBeVisible();
  });

  it("asks only about videos if that is what the email holds", async () => {
    canDownsize(server.rows[0]);
    server.rows[0].shrinks = ["video"];
    await open();
    await user.keyboard("{ArrowDown}d");
    expect(await screen.findByRole("group", { name: "Videos" })).toBeVisible();
    expect(screen.queryByRole("group", { name: "Photos" })).toBeNull();
    expect(screen.getByText(/^Pictures will not be changed/)).toBeVisible();
    await user.click(screen.getByRole("radio", { name: "720p" }));
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Quality" }),
      "Smaller file",
    );
    await user.click(screen.getByRole("button", { name: "Downsize" }));
    await waitFor(() =>
      expect(server.marks()).toMatchObject([
        { downsize: { video_size: "720p", video_quality: "smaller" } },
      ]),
    );
  });

  it("asks about both if some emails hold photos and others videos", async () => {
    canDownsize(server.rows[0], server.rows[1]);
    server.rows[0].shrinks = ["video"];
    await open();
    await user.click(screen.getByRole("checkbox", { name: /Select all/ }));
    const bar = screen.getByRole("region", { name: "Selection" });
    await user.click(within(bar).getByRole("button", { name: "Downsize" }));
    expect(await screen.findByRole("group", { name: "Videos" })).toBeVisible();
    expect(screen.getByRole("group", { name: "Photos" })).toBeVisible();
  });

  it("says how many of the emails selected it applies to, and what other settings free", async () => {
    canDownsize(server.rows[0], server.rows[1]);
    await open();
    await user.click(screen.getByRole("checkbox", { name: /Select all/ }));
    const bar = screen.getByRole("region", { name: "Selection" });
    await user.click(within(bar).getByRole("button", { name: "Downsize" }));
    expect(
      await screen.findByRole("heading", { name: "Downsize 2 emails" }),
    ).toBeVisible();
    expect(await dialog()).toHaveTextContent("The other email you selected");
    expect(await dialog()).toHaveTextContent("about 1 MB"); // at 2 MP
    await user.click(screen.getByRole("radio", { name: "1 MP" }));
    await waitFor(async () =>
      expect(await dialog()).toHaveTextContent("about 2 MB"),
    );
  });

  it("leaves the emails and the selection as they were if cancelled", async () => {
    canDownsize(server.rows[0]);
    await open();
    await user.keyboard("{ArrowDown} d");
    await dialog();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(server.marks()).toEqual([]);
    expect(screen.getByText(/1 email selected/)).toBeVisible();
  });

  it("shows each email's settings in Ready to clean, to change them there", async () => {
    canDownsize(server.rows[0]);
    Object.assign(server.rows[0], {
      status: "downsize",
      downsize: { ...settings, megapixels: 1, quality: 60 },
    });
    Object.assign(server.rows[1], {
      status: "downsize",
      shrinks: ["video"],
      downsize: settings,
    });
    render(<App />);
    act(() => FakeEventSource.send(server.state()));
    await user.click(
      await screen.findByRole("button", { name: /^Ready to clean/ }),
    );
    expect(await screen.findByText("720p, best")).toBeVisible();
    await user.click(await screen.findByText("1 MP, 60%"));
    await dialog();
    expect(await screen.findByRole("radio", { name: "1 MP" })).toBeChecked();
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Quality" }),
      "90%",
    );
    await user.click(screen.getByRole("button", { name: "Downsize" }));
    expect(await screen.findByText("1 MP, 90%")).toBeVisible();
  });

  it("is asked over the preview, whose keys then wait", async () => {
    canDownsize(server.rows[0]);
    await open();
    await user.keyboard("{ArrowDown}{Enter}");
    await screen.findByRole("dialog", { name: /file 1 of 2/ });
    await user.keyboard("d");
    await screen.findByRole("heading", { name: "Downsize 1 email" });
    await user.keyboard("{ArrowRight}r{Escape}");
    expect(
      await screen.findByRole("dialog", { name: /file 1 of 2/ }),
    ).toBeVisible();
    expect(server.marks()).toEqual([]);
  });

  it("is offered only for emails with something to make smaller, and D says why not", async () => {
    canDownsize(server.rows[1]);
    await open();
    expect(
      screen.getAllByRole("button", { name: /^Downsize the/ }),
    ).toHaveLength(1);
    await user.keyboard("{ArrowDown}d");
    expect(
      screen.getByText(/no photos or videos that can be downsized/),
    ).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
    await user.keyboard("{ArrowDown}d");
    expect(await dialog()).toHaveTextContent("Downsize 1 email");
  });
});

/** Press a button in the dialog that asks first. */
const confirm = async (name: string) =>
  user.click(
    within(await screen.findByRole("alertdialog")).getByRole("button", {
      name,
    }),
  );

const running = {
  kind: "clean" as const,
  done: 38,
  failed: 0,
  skipped: 0,
  total: 212,
  phase: "working" as const,
  stopping: false,
  making_video: false,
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
  small: 0,
  unshrinkable: 0,
  skipped: 0,
};
const send = (state: Partial<AppState>) =>
  act(() => FakeEventSource.send({ ...server.state(), ...state }));

const queue = (some: Partial<Queue>): Queue => ({
  remove: 0,
  downsize: 0,
  frees: 0,
  adds: 0,
  download: 0,
  seconds: 60,
  days: 1,
  ...some,
});

describe("cleaning", () => {
  const saving = {
    options: { save: true, folder: null, account: "pat@example.com" },
    save_folder: "/Users/pat/Gmail Attachments",
  };
  const notSaving = { ...saving, options: { ...saving.options, save: false } };
  const reviewed = (some: Partial<Queue>) => ({
    review: { reviewed: 2, unreviewed: 1, queue: queue(some) },
  });
  const limited = (percent: number) => ({
    limits: {
      percent,
      downloads: percent * 25_000_000,
      uploads: percent * 5_000_000,
    },
  });
  const slider = () => screen.getByRole("slider", { name: /^Percent of/ });
  const number = () => screen.getByRole("spinbutton", { name: /^Percent of/ });
  const chosen = () =>
    server.asked.filter((a) => a.path === "/api/limits").map((a) => a.body);
  const changes = () =>
    server.asked
      .filter((a) => a.path === "/api/options")
      .map((a) => a.body as unknown);
  const nowAnd = (hours: number) =>
    new Date(Date.now() + hours * 3_600_000).toISOString();

  it("offers to save the files, then says where they go", async () => {
    await openReady({ ...notSaving, ...reviewed({ remove: 2 }) });
    expect(
      screen.getByText(/are permanently deleted after 30 days/),
    ).toBeVisible();
    await user.click(
      screen.getByRole("checkbox", { name: /Save the files to this/ }),
    );
    expect(changes()).toEqual([{ save: true }]);
    send({ ...saving, ...reviewed({ remove: 2 }) });
    expect(
      screen.queryByText(/are permanently deleted after 30 days/),
    ).toBeNull();
    expect(screen.getByText("Gmail Attachments")).toBeVisible();
    await user.click(button("Clean 2 emails"));
    expect(await screen.findByRole("alertdialog")).toHaveTextContent(
      "saved to this computer first, in the Gmail Attachments folder",
    );
  });

  it("says when it takes days, and why", async () => {
    await openReady({
      ...saving,
      ...limited(60),
      ...reviewed({ remove: 2, download: 4_300_000_000, days: 3 }),
    });
    expect(screen.getByText(/4.3 GB to download/)).toBeVisible();
    expect(
      screen.getByText("Cleaning will take about 3 days.").parentElement,
    ).toHaveTextContent(
      "downloads up to 1.5 GB and uploads up to 300 MB a day",
    );
    expect(screen.getByRole("link", { name: "Google Takeout" })).toBeVisible();
    await user.click(button("Clean 2 emails"));
    expect(await screen.findByRole("alertdialog")).toHaveTextContent(
      "Cleaning will take about 3 days.",
    );
  });

  it("has a daily limit where files are downloaded, saved once the slider is let go", async () => {
    await openReady({
      ...notSaving,
      ...limited(60),
      ...reviewed({ remove: 2 }),
    });
    expect(screen.queryByRole("slider")).toBeNull();
    send({ ...notSaving, ...limited(60), ...reviewed({ downsize: 2 }) });
    expect(slider()).toHaveValue("60");
    fireEvent.input(slider(), { target: { value: "95" } }); // being dragged
    expect(number()).toHaveValue(95);
    expect(
      screen.getByText(/downloads up to 2.4 GB and uploads up to 475 MB/),
    ).toBeVisible();
    expect(screen.getByText(/^This leaves little room/)).toBeVisible();
    expect(chosen()).toEqual([]);
    slider().dispatchEvent(new Event("change", { bubbles: true }));
    expect(chosen()).toEqual([{ percent: 95 }]);
  });

  it("takes the daily limit as a number, and keeps it in range", async () => {
    await openReady({
      ...saving,
      ...limited(60),
      ...reviewed({ remove: 2 }),
    });
    for (const typed of ["93", "250"]) {
      await user.clear(number());
      await user.type(number(), typed);
      await user.tab();
    }
    expect(chosen()).toEqual([{ percent: 93 }, { percent: 100 }]);
    send({ ...saving, ...limited(100), ...reviewed({ remove: 2 }) });
    await user.clear(number());
    await user.tab();
    expect(number()).toHaveValue(100); // nothing typed changes nothing
    expect(chosen()).toHaveLength(2);
  });

  it("suggests a lower daily limit if Google slowed the app down, and changes nothing", async () => {
    await openReady({ ...saving, ...limited(95) });
    const paused = {
      ...limited(95),
      slowed_at: nowAnd(0),
      run: { ...running, phase: "paused" as const, retry_at: nowAnd(1) },
    };
    send(paused);
    expect(
      screen.getByText(/slow down on .* Consider choosing a lower limit/),
    ).toBeVisible();
    expect(slider()).toHaveValue("95");
    expect(chosen()).toEqual([]);
    await goTo(/Choose emails/);
    expect(
      screen.getByText(/Consider choosing a lower daily transfer limit/),
    ).toBeVisible();
    // Reading was slowed down instead, which this limit isn't about.
    send({ ...paused, paused_until: nowAnd(1) });
    expect(screen.queryByText(/Consider choosing/)).toBeNull();
  });

  it("shows the days left if the rest don't fit in today's limit", async () => {
    await open(server.state());
    send({ run: { ...running, days_left: 8 } });
    expect(
      screen.getByText(
        "38 of 212. About 8 days left, because of Google's daily transfer limit.",
      ),
    ).toBeVisible();
  });

  it("says how much more storage is used until Trash is emptied, if it downsizes", async () => {
    const adds = 1_234_000_000;
    await openReady(reviewed({ remove: 1, downsize: 1, adds }));
    await user.click(button("Clean 2 emails"));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent(
      "Until Trash is emptied, this uses about 1.2 GB more storage.",
    );
    // Files are only removed, or nothing is expected to get smaller, so no copy is added.
    for (const queue of [{ remove: 2 }, { downsize: 2 }]) {
      send(reviewed(queue));
      expect(dialog).toHaveTextContent("2 emails?");
      expect(dialog).not.toHaveTextContent("more storage");
    }
  });

  it("warns only when cleaning takes more than an hour", async () => {
    await openReady({ ...saving, ...reviewed({ remove: 2, seconds: 3600 }) });
    expect(screen.queryByText(/^Cleaning will take/)).toBeNull();
    send({ ...saving, ...reviewed({ remove: 2, seconds: 3601 }) });
    expect(screen.getByText(/^Cleaning will take about 1 hour/)).toBeVisible();
  });

  it("says why the files can't be saved", async () => {
    await openReady({ ...saving, ...reviewed({ remove: 2 }) });
    await user.click(button("Clean 2 emails"));
    fetchMock.mockImplementation(() =>
      Promise.resolve(new Response('{"detail": "disk_full"}', { status: 507 })),
    );
    await confirm("Clean 2 emails");
    expect(await screen.findByText(/doesn't have enough space/)).toBeVisible();
  });

  it("says when cleaning will resume, and can call that off", async () => {
    await open(server.state());
    const carry_on = { at: nowAnd(1), emails: 600, ask: false };
    send({
      run_ended: { ...ended, ended: "daily_limit", left: 600 },
      carry_on,
    });
    expect(screen.getByText(/^Cleaning will resume /)).toHaveTextContent(
      "if the app is open. 600 emails remaining.",
    );
    await user.click(button("Don't resume"));
    expect(server.asked).toContainEqual(
      expect.objectContaining({ method: "DELETE", path: "/api/runs/carry-on" }),
    );
  });

  it("asks before resuming if the time passed while the app was closed", async () => {
    await open(server.state());
    send({ carry_on: { at: nowAnd(-1), emails: 3, ask: true } });
    expect(
      screen.getByRole("heading", { name: "Resume cleaning?" }),
    ).toBeVisible();
    await user.click(button("Resume"));
    expect(server.actions()).toEqual(["/api/runs/carry-on"]);
  });

  describe("after closing the app cut it short", () => {
    const cutShort = {
      run_ended: {
        ...ended,
        ended: "interrupted" as const,
        done: 319,
        skipped: 3,
        left: 1121,
      },
      carry_on: { at: nowAnd(-1), emails: 1121, ask: true },
    };

    it("asks whether to resume, in full even in a narrow window", async () => {
      window.innerWidth = 1000;
      await open(server.state());
      window.innerWidth = 1440;
      send(cutShort);
      expect(
        screen.getByText(
          "Cleaning stopped because the app was closed. 319 emails cleaned, 3 skipped, 1,121 remaining.",
        ),
      ).toBeVisible();
      expect(screen.queryByText("319 emails cleaned")).toBeNull(); // only once
      await user.click(button("Resume"));
      expect(server.actions()).toEqual(["/api/runs/carry-on"]);
    });

    it("still asks when the app was opened again since", async () => {
      await open(server.state());
      send({ carry_on: cutShort.carry_on });
      expect(
        screen.getByText(/didn't finish because.*1,121 emails remain\./),
      ).toBeVisible();
    });

    it("asks on Ready to clean itself, and takes no for an answer", async () => {
      await openReady();
      send(cutShort);
      expect(
        screen.getAllByRole("heading", { name: "Resume cleaning?" }),
      ).toHaveLength(1);
      expect(document.querySelector(".run-card")).toBeNull();
      await user.click(button("Don't resume"));
      await waitFor(() =>
        expect(server.asked.map(({ path }) => path)).toEqual(
          expect.arrayContaining(["/api/runs/carry-on", "/api/runs/seen"]),
        ),
      );
    });
  });

  it("says what was skipped without a warning, and leads to it", async () => {
    await open(server.state());
    server.rows[0].status = "skipped";
    server.rows[0].problem = "only_text";
    server.rows[1].status = "skipped";
    server.rows[1].problem = "snoozed";
    send({ run: { ...running, skipped: 2 } });
    expect(screen.getByText(/^40 of 212\. 2 skipped\./)).toBeVisible();
    send({ run_ended: { ...ended, skipped: 2 } });
    expect(
      screen.getByRole("heading", { name: "2 emails cleaned" }),
    ).toBeVisible();
    expect(
      screen.getByText(/2 emails were skipped and not changed/),
    ).toBeVisible();
    expect(document.querySelector(".run-card.warn")).toBeNull();

    await user.click(button("View skipped emails"));
    await waitFor(() => expect(server.lastFilters().status).toBe("skipped"));
    const why = await screen.findByText(/^Skipped\. Some or all of this/);
    expect(why).not.toHaveClass("caution-text");
    // Removing its files would only skip it again, but the snoozed one may be ready now.
    const [first, second] = screen.getAllByRole("button", {
      name: /^Remove the files from/,
    });
    expect(first).toHaveAttribute("aria-disabled", "true");
    await user.click(first);
    expect(server.marks()).toEqual([]);
    expect(second).toHaveTextContent("Try again");
    await user.click(second);
    await waitFor(() => expect(server.marks()).toHaveLength(1));
  });

  it("says so when every email was skipped", async () => {
    await open(server.state());
    send({ run_ended: { ...ended, done: 0, skipped: 3 } });
    expect(
      screen.getByRole("heading", { name: "3 emails skipped" }),
    ).toBeVisible();
    expect(screen.getByText(/^These emails were not changed/)).toBeVisible();
  });

  it("doesn't count emails left as they were as failures", async () => {
    await open(server.state());
    send({ run_ended: { ...ended, small: 3, unshrinkable: 1 } });
    expect(
      screen.getByRole("heading", { name: "2 emails cleaned" }),
    ).toBeVisible();
    expect(screen.getByText(/save too little space/)).toHaveTextContent(
      "3 emails were not changed because downsizing would save too little space. 1 email was not changed because its pictures or videos can't be downsized.",
    );
  });

  it("says when it is making a video smaller, because one email then takes minutes", async () => {
    await open(server.state());
    send({ run: { ...running, making_video: true } });
    expect(screen.getByText(/Downsizing a video/)).toBeVisible();
    send({ run: running });
    expect(screen.queryByText(/Downsizing a video/)).toBeNull();
  });

  async function openReady(state: Partial<AppState> = {}) {
    server.rows = plainRows(3);
    server.rows[0].status = server.rows[1].status = "remove";
    render(<App />);
    send(state);
    await screen.findByText("Subject 3");
    await goTo(/Ready to clean/);
    await screen.findByText("Subject 1");
  }

  it("counts what was marked elsewhere while it was asking", async () => {
    await openReady();
    await user.click(button("Clean 2 emails"));
    const dialog = await screen.findByRole("alertdialog");
    server.rows[2].status = "remove"; // in another tab
    send({});
    expect(
      within(dialog).getByRole("heading", {
        name: "Remove the files from 3 emails?",
      }),
    ).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Clean 3 emails" }),
    ).toBeVisible();
  });

  it("shows what an email will say, and nothing is changed", async () => {
    await openReady();
    await user.click(
      within(article(1)).getByRole("button", {
        name: "View “Subject 1” as it will be after cleaning",
      }),
    );
    expect(await screen.findByText(/Attachments removed:/)).toBeVisible();
    expect(server.actions()).toEqual([]);
  });

  it("shows why an email can't be cleaned instead of its result", async () => {
    server.result = { text: null, problem: "nothing" };
    await openReady();
    await user.click(
      within(article(1)).getByRole("button", {
        name: "View “Subject 1” as it will be after cleaning",
      }),
    );
    expect(
      await screen.findByText(
        "Can't be cleaned. This email has no attachments to remove.",
      ),
    ).toBeVisible();
  });

  it("asks first, and says the files aren't saved", async () => {
    await openReady();
    await user.click(button("Clean 2 emails"));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Remove the files from 2 emails?");
    expect(dialog).toHaveTextContent("will not be saved to this computer");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(server.actions()).toEqual([]);

    await user.click(button("Clean 2 emails"));
    await confirm("Clean 2 emails");
    await waitFor(() => expect(server.actions()).toEqual(["/api/runs"]));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
  });

  it("says so when the run couldn't be started", async () => {
    await openReady();
    await user.click(button("Clean 2 emails"));
    fetchMock.mockRejectedValue(new Error("stopped"));
    await confirm("Clean 2 emails");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "couldn't be started",
    );
  });

  it("shows its progress on every page, and can be stopped", async () => {
    await open(server.state());
    send({ run: running });
    expect(screen.getByText("38 of 212. About 5 minutes left.")).toBeVisible();
    expect(screen.getByRole("progressbar")).toHaveAttribute(
      "aria-valuenow",
      "38",
    );
    await user.click(button("Stop cleaning"));
    expect(server.actions()).toEqual(["/api/runs/stop"]);
    send({ run: { ...running, stopping: true } });
    // Still the same button, so the keyboard keeps its place, but it does nothing more.
    expect(button("Stopping…")).toHaveFocus();
    await user.click(button("Stopping…"));
    expect(server.actions()).toEqual(["/api/runs/stop"]);
    expect(screen.getByText(/Finishing the current email/)).toBeVisible();
  });

  it("lists only what is in the next cleaning under its progress", async () => {
    await openReady();
    send({
      run: running,
      review: {
        reviewed: 3,
        unreviewed: 1,
        queue: queue({ remove: 2, frees: 2_000_000 }),
      },
    });
    expect(
      screen.getByRole("heading", { name: "Next cleaning" }),
    ).toBeVisible();
    expect(screen.getByText("2 emails, 2 MB")).toBeVisible();
    send({
      run: running,
      review: {
        reviewed: 3,
        unreviewed: 1,
        queue: queue({}),
      },
    });
    expect(screen.queryByText("Next cleaning")).toBeNull();
  });

  it("fetches the rows again when it starts, as its emails can't be marked now", async () => {
    await openReady();
    server.rows[0].cannot = "running";
    server.rows[0].marks = [];
    send({ run: running });
    expect(screen.getAllByText(/^38 of 212/)).toHaveLength(1);
    await waitFor(() =>
      expect(removeFromList(1)).toHaveAttribute("aria-disabled", "true"),
    );
    await user.click(removeFromList(1));
    expect(screen.getByText("This email is being cleaned now.")).toBeVisible();
    expect(server.marks()).toEqual([]);
  });

  it("can't be started while an undo is under way", async () => {
    await openReady({ run: { ...running, kind: "undo" } });
    expect(button("Clean 2 emails")).toBeDisabled();
  });

  it("announces how it ended in an area that was already there", async () => {
    await open(server.state());
    send({ run: running });
    const area = document.querySelector(".run-card-area [role=status]")!;
    expect(area).toBeEmptyDOMElement();
    send({ run_ended: { ...ended, seconds: 19 } });
    expect(area).toHaveTextContent("2 emails cleaned");
    expect(area).toHaveTextContent("Took 19 seconds");
    expect(area).toBeInTheDocument();
  });

  it("doesn't blame Google for the app's own daily limit", async () => {
    await open(server.state());
    const retry_at = new Date(Date.now() + 1000).toISOString();
    send({ run: { ...running, phase: "daily_limit", retry_at } });
    expect(screen.getByText(/reached its daily transfer limit/)).toBeVisible();
    expect(screen.queryByText(/Google asked/)).toBeNull();
  });

  it("explains a wait because something would intercept the connection", async () => {
    await open(server.state());
    send({ run: { ...running, phase: "intercepted" } });
    expect(
      screen.getByText(/antivirus software.*Retrying automatically/),
    ).toBeVisible();
  });

  it("explains a wait asked for by Google", async () => {
    await open(server.state());
    const retry_at = new Date(Date.now() + 1000).toISOString();
    send({ run: { ...running, phase: "paused", retry_at } });
    expect(
      screen.getByText(
        /Google asked the app to slow down.*will resume automatically/,
      ),
    ).toBeVisible();
  });

  it("says how it ended until that's dismissed, and leads to the failed emails", async () => {
    server.rows[1].status = "failed";
    server.rows[1].problem = "check";
    await open(server.state());
    send({ run_ended: { ...ended, failed: 1 } });
    expect(
      screen.getByRole("heading", { name: "1 email couldn't be cleaned" }),
    ).toBeVisible();
    expect(
      screen.getByText(/^The email was not changed in Gmail/),
    ).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(server.actions()).toEqual(["/api/runs/seen"]);

    await user.click(button("View failed email"));
    await waitFor(() => expect(server.lastFilters().status).toBe("failed"));
    expect(
      await screen.findByText(/^The cleaned copy didn't match/),
    ).toBeVisible();
  });
});

describe("Cleaned", () => {
  const savings = {
    freed: 1_000_000,
    in_trash: 5_000_000,
    emails: 3,
    runs: 1,
  };

  function pastEmail(
    id: number,
    overrides: Partial<PastEmail> = {},
  ): PastEmail {
    return {
      id,
      state: "cleaned",
      action: "remove",
      reason: null,
      thread_id: `t${id}`,
      date: "2019-03-14T12:00:00Z",
      sender_name: `Sender ${id}`,
      sender_address: `s${id}@example.com`,
      subject: `Past ${id}`,
      files: [{ name: `old${id}.jpg`, size: 2_000_000, new_size: null }],
      size: 2_000_000,
      undo_until: "2019-04-14T12:00:00Z",
      cleaned_again: false,
      saved: false,
      ...overrides,
    };
  }

  async function openCleaned(state: Partial<AppState> = {}) {
    server.runs = [
      {
        id: 4,
        started_at: "2019-03-15T12:00:00Z",
        ended: "finished",
        seconds: 754,
        cleaned: 3,
        failed: 1,
        skipped: 2,
        kept: 0,
        saved_in: null,
        in_trash: 2,
        can_undo: 2,
        undone: 0,
        size: 6_000_000,
        waiting: 5_000_000,
        freed_by: "2019-04-14T12:00:00Z",
        undo_until: "2019-04-11T12:00:00Z",
      },
    ];
    server.past = [
      pastEmail(1, { state: "skipped", reason: "date", undo_until: null }),
      pastEmail(2),
      pastEmail(3, { state: "freed", undo_until: null }),
    ];
    render(<App />);
    send({ savings, ...state });
    await screen.findByText("Subject 1");
    await goTo(/Cleaned/);
    await screen.findByText(/^3 emails, took/);
  }

  it("says when the space will be freed, and how each run went", async () => {
    await openCleaned();
    expect(screen.getByText("5 MB will be freed")).toBeVisible();
    expect(screen.getByText(/^5 MB by Apr(il)? 14/)).toHaveTextContent(
      "when Gmail permanently deletes the originals",
    );
    expect(screen.getByText(/^3 emails, took/)).toHaveTextContent(
      "3 emails, took 13 minutes. 2 skipped. 1 couldn't be cleaned",
    );
    expect(screen.getByText(/^Can undo until Apr(il)? 11/)).toBeVisible();
  });

  it("warns before an undo that takes more than an hour", async () => {
    await openCleaned();
    server.runs[0].can_undo = server.runs[0].in_trash = 4800;
    send({ savings: { ...savings, emails: 4800 } });
    await user.click(await screen.findByRole("button", { name: /^Undo/ }));
    // 1.5 seconds each.
    expect(await screen.findByRole("alertdialog")).toHaveTextContent(
      "Undo will take about 2 hours.",
    );
  });

  it("lists a run's emails, with what was removed and what was skipped", async () => {
    await openCleaned();
    await user.click(
      screen.getByRole("button", { expanded: false, name: /2019/ }),
    );
    expect(await screen.findByText(/Removed: old2.jpg \(2 MB\)/)).toBeVisible();
    expect(screen.getByText(/date doesn't match/)).toBeVisible();
    expect(screen.getByText("Skipped")).toBeVisible();
    expect(screen.queryByText(/Past 3/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByText(/Past 3/)).toBeVisible();
    // Only an original still in Trash can be put back.
    expect(screen.getAllByRole("button", { name: /^Undo “/ })).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Undo “Past 2”" }));
    expect(server.actions()).toEqual(["/api/cleaned/2/undo"]);
  });

  it("says how much smaller pictures became, and why others were left", async () => {
    await openCleaned();
    server.past = [
      pastEmail(2, {
        action: "downsize",
        saved: true,
        files: [{ name: "dog.jpg", size: 2_400_000, new_size: 310_000 }],
      }),
      pastEmail(3, { state: "kept", reason: "small", files: [] }),
    ];
    await user.click(
      screen.getByRole("button", { expanded: false, name: /2019/ }),
    );
    expect(
      await screen.findByText(
        /Downsized: dog.jpg \(2.4 MB to 310 KB\). Saved to this computer/,
      ),
    ).toBeVisible();
    expect(screen.getByText(/would save too little space/)).toBeVisible();
  });

  it("doesn't offer to undo an email that was cleaned again later", async () => {
    await openCleaned();
    server.past = [pastEmail(2, { cleaned_again: true })];
    await user.click(
      screen.getByRole("button", { expanded: false, name: /2019/ }),
    );
    expect(
      await screen.findByText(/Cleaned again later. Undo that cleaning first/),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Undo “/ })).toBeNull();
  });

  it("warns about a copy that was never found to match", async () => {
    await openCleaned();
    server.past = [pastEmail(2, { reason: "check" })];
    await user.click(
      screen.getByRole("button", { expanded: false, name: /2019/ }),
    );
    expect(
      await screen.findByText(/may be incomplete\. Undo restores/),
    ).toBeVisible();
  });

  it("asks before undoing a whole run", async () => {
    await openCleaned();
    await user.click(
      screen.getByRole("button", { name: /^Undo (on )?March 15/ }),
    );
    expect(await screen.findByRole("alertdialog")).toHaveTextContent(
      "Restore 2 emails?",
    );
    expect(server.actions()).toEqual([]);
    await confirm("Restore 2 emails");
    expect(server.actions()).toEqual(["/api/runs/4/undo"]);
  });

  it("can't undo while a run is in progress", async () => {
    await openCleaned({ run: running });
    expect(
      screen.getByRole("button", { name: /^Undo (on )?March 15/ }),
    ).toBeDisabled();
  });

  it("never marks emails in the list behind it", async () => {
    await openCleaned();
    await user.keyboard("{ArrowDown}kr");
    expect(server.marks()).toEqual([]);
  });
});
