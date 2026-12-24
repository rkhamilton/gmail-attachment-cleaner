import { beforeEach, describe, expect, it } from "vitest";
import type { Filters, ListRequest, Status } from "../api/client";
import { fetchMock } from "../test-setup";
import { noFilters } from "./filters";
import { EmailListStore, previewWindow } from "./list";

let listed: string[];
let conversations: Record<string, string[]>;
let statuses: Record<string, Status>; // what the rows say, where it isn't "unreviewed"
let cannot: Set<string>; // emails that no mark can apply to
let requests: ListRequest[];

const asList = (ids: string[]) => ({ ids, sizes: ids.map(() => 10) });

beforeEach(() => {
  listed = ids(0, 199);
  conversations = {};
  statuses = {};
  cannot = new Set();
  requests = [];
  fetchMock.mockImplementation(async (input, init) => {
    const path = String(input);
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    const json = (data: unknown) => new Response(JSON.stringify(data));
    if (path === "/api/list") {
      requests.push(body);
      return json(asList(listed));
    }
    if (path === "/api/rows")
      return json(
        body.ids.map((id: string) => ({
          id,
          thread_id: `t-${id}`,
          attachments: [],
          status: statuses[id] ?? "unreviewed",
        })),
      );
    if (path.startsWith("/api/conversations/"))
      return json(asList(conversations[path.split("/").at(-1)!]));
    const skipped = body.ids.filter((id: string) => cannot.has(id));
    return json({
      marked: body.ids.length - skipped.length,
      skipped,
      undo: 1,
    });
  });
});

function ids(first: number, last: number): string[] {
  return Array.from({ length: last - first + 1 }, (_, i) => `e${first + i}`);
}

async function open(
  view: "review" | "queue" = "review",
  filters: Filters = noFilters,
) {
  const store = new EmailListStore(view, filters, "biggest");
  await store.relist();
  return store;
}

const settled = () => new Promise((resolve) => setTimeout(resolve));

describe("the list", () => {
  it("keeps the screen on the same emails when a scan adds some above", async () => {
    const store = await open();
    store.show(100, 105);
    listed = ["new1", "new2", ...listed];
    await store.relist();
    expect(store.shift).toEqual({ id: "e100" });
  });

  it("stays at the top when the person is there", async () => {
    const store = await open();
    store.show(0, 5);
    listed = ["new1", ...listed];
    await store.relist();
    expect(store.shift).toBeNull();
  });

  it("asks to keep emails marked in it, so they stay in place", async () => {
    const store = await open();
    await store.mark(["e3"], "keep");
    await store.relist();
    expect(requests.at(-1)!.keep).toEqual(["e3"]);
  });

  it("comes back to an email that will still be there: not one just marked", async () => {
    const store = await open();
    store.show(10, 15);
    expect(store.place()).toBe("e10");
    await store.mark(["e10", "e11"], "keep");
    expect(store.place()).toBe("e12");
  });

  it("drops from the selection what is no longer listed", async () => {
    const store = await open();
    store.toggle("e1");
    store.toggle("e2");
    listed = listed.filter((id) => id !== "e1");
    await store.relist();
    expect([...store.selected]).toEqual(["e2"]);
  });

  it("goes on from the same place when the current email leaves the queue", async () => {
    const store = await open("queue");
    store.show(0, 5);
    store.focused("e2");
    listed = listed.filter((id) => id !== "e2");
    await store.mark(["e2"], "keep");
    expect(store.current).toBe("e3");
  });

  it("selects a range that reaches rows not loaded yet, and everything", async () => {
    const store = await open();
    store.toggle("e5");
    store.selectTo("e150");
    expect(store.selected.size).toBe(146);
    store.selectAll();
    expect(store.selected.size).toBe(200);
    expect(store.selectedSize()).toBe(2000);
  });

  it("adds nothing to the selection when new emails join the list", async () => {
    const store = await open();
    store.selectAll();
    listed = ["new1", ...listed];
    await store.relist();
    expect(store.selected.has("new1")).toBe(false);
    expect(store.selected.size).toBe(200);
  });

  it("keeps the selection when only the sort order changes", async () => {
    const store = await open();
    store.toggle("e5");
    listed = listed.toReversed();
    store.sortBy("newest");
    await settled();
    expect(store.order![0]).toBe("e199");
    expect([...store.selected]).toEqual(["e5"]);
  });
});

describe("emails decided on", () => {
  it("are left out of every selection, even before their rows are fetched again", async () => {
    const store = await open();
    await store.mark(["e2", "e150"], "keep");
    expect(store.isFolded("e150")).toBe(true);
    expect(store.selectable()).toBe(198);
    store.selectAll();
    store.toggle("e2");
    expect(store.selected.size).toBe(198);
    store.clearSelection();
    store.toggle("e1");
    store.selectTo("e3");
    expect([...store.selected]).toEqual(["e1", "e3"]);
  });

  it("can be selected again once that's undone", async () => {
    const store = await open();
    await store.mark(["e150"], "keep");
    await store.undone(1);
    expect(store.isFolded("e150")).toBe(false);
    expect(store.selectable()).toBe(200);
  });

  it.each(["unreviewed", "all"] as const)(
    "leave the selection when they're marked by a button on their row, with Your decision set to %s",
    async (status) => {
      const store = await open("review", { ...noFilters, status });
      store.toggle("e1");
      store.toggle("e2");
      await store.mark(["e1"], "keep");
      expect([...store.selected]).toEqual(["e2"]);
    },
  );

  it("don't include those that a mark skipped, so Select all takes these again", async () => {
    const store = await open();
    cannot = new Set(ids(100, 199));
    for (const id of ids(0, 99)) statuses[id] = "remove";
    store.selectAll();
    await store.mark([...store.selected], "remove");
    store.show(95, 105);
    await settled();
    store.clearSelection();
    store.selectAll();
    expect([...store.selected]).toEqual(ids(100, 199));
  });

  it("leave the selection when their row arrives and says so", async () => {
    const store = await open();
    store.selectAll(); // before any row has arrived
    statuses.e150 = "keep";
    store.show(150, 155);
    await settled();
    expect(store.selected.has("e150")).toBe(false);
    expect(store.selected.size).toBe(199);
  });
});

describe("a row scrolled out of view", () => {
  it("is brought back by a key, which does nothing else", async () => {
    const store = await open();
    store.show(0, 5);
    store.focused("e2");
    store.show(80, 85);
    expect(store.currentInView()).toBe(false);
    expect(store.reveal).toEqual({ id: "e2" });
    store.show(0, 5);
    expect(store.currentInView()).toBe(true);
  });

  it("is left behind by the arrow keys, which start from the screen", async () => {
    const store = await open();
    store.show(0, 5);
    store.focused("e2");
    store.show(80, 85);
    store.move(1);
    expect(store.current).toBe("e80");
  });
});

describe("ranges", () => {
  it("Shift + arrow starts from the current row after moving without Shift", async () => {
    const store = await open();
    store.show(0, 20);
    store.focused("e3");
    store.toggle("e3");
    store.focused("e5");
    store.toggle("e5");
    store.move(-1);
    store.move(-1);
    store.move(1, true);
    expect([...store.selected].sort()).toEqual(["e3", "e4", "e5"]);
    store.move(1, true);
    store.move(-1, true); // the range shrinks again
    expect(store.selected.has("e4")).toBe(true);
    expect(store.selected.has("e3")).toBe(true);
  });
});

describe("things that arrive out of order", () => {
  it("a list waits for the marks being saved", async () => {
    const answer = fetchMock.getMockImplementation()!;
    const asked: string[] = [];
    fetchMock.mockImplementation(async (input, init) => {
      if (input === "/api/marks") await settled();
      if (input !== "/api/rows") asked.push(String(input));
      return answer(input, init);
    });
    const review = new EmailListStore("review", noFilters, "biggest");
    const marked = review.mark(["e1"], "remove");
    await new EmailListStore("queue", noFilters, "biggest").relist();
    await marked;
    expect(asked).toEqual(["/api/marks", "/api/list"]);
  });

  it("an email marked while the list is being fetched stays in it", async () => {
    const store = await open();
    const relisted = store.relist();
    await Promise.resolve();
    await store.mark(["e3"], "keep");
    await relisted;
    await settled();
    expect(requests.at(-1)!.keep).toEqual(["e3"]);
  });

  it("keys pressed faster than the list scrolls go on from the row they reached", async () => {
    const store = await open();
    store.show(0, 2);
    store.focused("e2");
    store.move(1);
    store.move(1); // before the list has scrolled to e3
    expect(store.current).toBe("e4");
  });

  it("a preview that comes before its row is shown once the row is there", async () => {
    const store = await open();
    store.show(0, 2);
    store.preview([{ id: "e1", text_start: "Hello", thumbnails: {} }]);
    await settled();
    expect(store.row("e1")!.text_start).toBe("Hello");
  });
});

describe("open conversations", () => {
  it("gather the conversation under the row, with no email twice, and put it back", async () => {
    const store = await open();
    store.show(0, 5);
    await settled();
    conversations["t-e3"] = ["e1", "old", "e3", "e150"];
    await store.toggleConversation(store.row("e3")!);
    expect(store.order!.slice(0, 7)).toEqual([
      "e0",
      "e2",
      "e3",
      "e1",
      "old",
      "e150",
      "e4",
    ]);
    expect(new Set(store.order).size).toBe(store.order!.length);
    expect(store.shift).toEqual({ id: "e3" }); // e1 moved below, and e3 stays where it is

    store.selectAll(); // only what matches the filters, not "old"
    expect(store.selected.has("e150")).toBe(true);
    expect(store.selected.has("old")).toBe(false);
    expect([store.selectable(), store.selected.size]).toEqual([200, 200]);
    expect(store.allSelected()).toBe(true);

    await settled();
    store.toggle("old"); // by its own checkbox
    expect(store.allSelected()).toBe(false);
    await store.toggleConversation(store.row("e3")!);
    expect(store.order).toEqual(listed);
    expect(store.selected.has("old")).toBe(false);
  });

  it("never take its kept emails, before or after their rows arrive", async () => {
    const store = await open();
    store.show(0, 5);
    await settled();
    const kept = Array.from({ length: 60 }, (_, i) => `old${i}`);
    for (const id of kept) statuses[id] = "keep";
    conversations["t-e3"] = ["e3", ...kept];
    await store.toggleConversation(store.row("e3")!);

    const range = () => {
      store.clearSelection();
      store.toggle("e2");
      store.selectTo("e5"); // through the whole conversation
      return [...store.selected].sort();
    };
    const all = () => {
      store.clearSelection();
      store.selectAll();
      return store.selected.size;
    };
    expect(range()).toEqual(["e2", "e3", "e4", "e5"]);
    expect(all()).toBe(200);
    await settled(); // the rows near the screen arrive, and the rest never do
    expect(range()).toEqual(["e2", "e3", "e4", "e5"]);
    expect(all()).toBe(200);
  });
});

describe("what to fetch from Gmail", () => {
  const order = ids(0, 999);

  it("is the screen, two screens ahead, one behind, then what comes next", () => {
    const window = previewWindow(order, 500, 509, "down");
    expect(window.screen).toEqual(ids(500, 509));
    expect(window.ahead).toEqual(ids(510, 529));
    expect(window.behind).toEqual(ids(490, 499).reverse());
    expect(window.later).toEqual(ids(530, 729));
  });

  it("turns round when scrolling up, and stops at the top", () => {
    const window = previewWindow(order, 15, 24, "up");
    expect(window.ahead).toEqual(ids(0, 14).reverse());
    expect(window.behind).toEqual(ids(25, 34));
    expect(window.later).toEqual([]);
  });

  it("is never more than a few screens, whatever the page says is on screen", () => {
    const window = previewWindow(order, 0, 999, "down");
    expect(window.screen).toHaveLength(100);
    expect(window.ahead).toHaveLength(200);
    expect(window.later).toHaveLength(200);
  });
});
