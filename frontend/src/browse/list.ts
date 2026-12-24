import {
  type DownsizeSettings,
  type Filters,
  type ListRequest,
  type Marked,
  type Preview,
  type Row,
  type Sort,
  type Choice,
  type Status,
  type View,
  type Window,
  getConversation,
  getRows,
  listEmails,
  markEmails,
} from "../api/client";

const NEARBY = 25; // rows loaded above and below the screen
const MOST_ROWS = 100; // rows asked for in one request

// Marks and undos being saved, one at a time. Every list waits for them, so none is out of date.
let saving: Promise<unknown> = Promise.resolve();

export function saveInTurn<T>(save: () => Promise<T>): Promise<T> {
  const saved = saving.then(save);
  saving = saved.catch(() => {});
  return saved;
}

/**
 * One list of emails: those to choose from, with some filters, or those ready to clean. It holds the
 * order of the whole list, the rows loaded so far, and what the person is doing in it: the selection,
 * the current row and the open conversations. Choosing other filters makes a new list, so nothing
 * selected ever carries over to one that doesn't show it.
 *
 * Emails decided on while choosing stay in their place until then, folded to one line, even if they no
 * longer match the filters. Only an email known not to have been decided on can be selected, so nothing
 * done to a selection changes a decision already made.
 */
export class EmailListStore {
  readonly view: View;
  readonly filters: Filters;
  sort: Sort;

  order: string[] | null = null; // every email's ID as shown, null until the list arrives
  readonly selected = new Set<string>();
  current: string | null = null; // the row the keyboard is on, or that was last clicked
  /** Whether the current row is outlined: only once the keyboard is used, because it's all it's for. */
  outlined = false;
  tile: number | null = null; // the current row's attachment, once ← or → chose one
  /** An email to keep where it is on screen, because the list moved. A new object each time. */
  shift: { id: string } | null = null;
  /** A row to bring into view. A new object each time. */
  reveal: { id: string } | null = null;
  /** Whether a row's top line, which says what the email is, is on screen. Set by the list on screen. */
  isShown: (place: number) => boolean = (place) =>
    place >= this.screen.first && place <= this.screen.last;

  private index = new Map<string, number>(); // ID to its place in `order`
  private matching = new Set<string>(); // the list before conversations are opened in it
  private sizes = new Map<string, number>();
  private rows = new Map<string, Row>();
  private stale = new Set<string>(); // rows to fetch again
  private loading = new Set<string>();
  private marked = new Set<string>(); // marked here, so kept in the list
  /** Counts changes to which emails are folded, because that changes the height of their rows. */
  folds = 0;
  private decided = new Map<string, Status>(); // from the latest mark here, until the row says
  private undo = new Map<number, Map<string, Status>>(); // what each mark's emails had before it
  private open = new Map<string, { thread: string; ids: string[] }>(); // by the row it was opened on
  private inside = new Map<string, string>(); // a row in an open conversation to the row it's under
  private early = new Map<string, Preview>(); // previews that came while their rows were loading
  private screen = { first: 0, last: 0 };
  private arriving: string | null = null; // the row the list is scrolling to, until it gets there
  private rangeStart: string | null = null; // where Shift extends the selection from
  private rangeEnd: string | null = null; // where it last extended to, if nothing happened since
  private focusOn: string | null = null;
  private relisted = 0; // counts list requests, so only the latest reply is used
  private relisting = false;
  private epoch = 0; // counts changes to rows, so replies from before one are dropped
  private version = 0;
  private listeners = new Set<() => void>();

  constructor(view: View, filters: Filters, sort: Sort) {
    this.view = view;
    this.filters = filters;
    this.sort = sort;
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getVersion = () => this.version;

  row = (id: string) => this.rows.get(id);

  indexOf = (id: string) => this.index.get(id);

  // Loading

  /** Fetch the list again: at first, for another sort order, and when emails or statuses changed. */
  relist = async (): Promise<void> => {
    const turn = ++this.relisted;
    this.relisting = true;
    await saving;
    if (turn !== this.relisted) return;
    const request: ListRequest = {
      view: this.view,
      filters: this.filters,
      sort: this.sort,
      keep: [...this.marked],
    };
    const opened = [...this.open.entries()];
    try {
      const [list, ...conversations] = await Promise.all([
        listEmails(request),
        ...opened.map(([, { thread }]) => getConversation(thread)),
      ]);
      if (turn !== this.relisted) return;
      this.matching = new Set(list.ids);
      list.ids.forEach((id, i) => this.sizes.set(id, list.sizes[i]));
      opened.forEach(([id, conversation], n) => {
        const { ids, sizes } = conversations[n];
        ids.forEach((other, i) => this.sizes.set(other, sizes[i]));
        // Unless the person hid it meanwhile.
        if (this.open.get(id) === conversation)
          this.open.set(id, { ...conversation, ids });
      });
      for (const id of this.open.keys())
        if (!this.matching.has(id)) this.open.delete(id);
      this.loading.clear();
      this.arrange();
      this.refreshRows();
    } catch {
      // The app isn't running, or signed out: the screen says so.
    } finally {
      if (turn === this.relisted) this.relisting = false;
    }
  };

  sortBy(sort: Sort) {
    this.sort = sort;
    this.screen = { first: 0, last: this.screen.last - this.screen.first };
    void this.relist();
  }

  /** The rows now on screen. They are loaded, with some either side. */
  show(first: number, last: number) {
    if (first !== this.screen.first || last !== this.screen.last)
      this.arriving = null;
    this.screen = { first, last };
    if (!this.order) return;
    const wanted = this.order
      .slice(Math.max(0, first - NEARBY), last + 1 + NEARBY)
      .filter(
        (id) =>
          (!this.rows.has(id) || this.stale.has(id)) && !this.loading.has(id),
      );
    for (let i = 0; i < wanted.length; i += MOST_ROWS)
      void this.fetch(wanted.slice(i, i + MOST_ROWS));
  }

  /** Fetch the rows again as they're shown. What is on screen stays until the new rows come. */
  private refreshRows() {
    this.epoch += 1;
    this.stale = new Set(this.rows.keys());
    this.loading.clear();
    this.show(this.screen.first, this.screen.last);
  }

  private async fetch(ids: string[]) {
    const epoch = this.epoch;
    for (const id of ids) this.loading.add(id);
    try {
      const rows = await getRows(ids);
      if (epoch !== this.epoch) return; // asked for again since
      for (const row of rows) {
        const preview = this.early.get(row.id);
        const folded = this.isFolded(row.id);
        this.early.delete(row.id);
        this.rows.set(row.id, preview ? withPreview(row, preview) : row);
        this.stale.delete(row.id);
        this.loading.delete(row.id);
        if (this.isFolded(row.id) !== folded) this.folds += 1;
      }
      // One that has gone stays in `loading`, so it isn't asked for again until the list is.
      this.changed();
    } catch {
      if (epoch === this.epoch) for (const id of ids) this.loading.delete(id);
    }
  }

  /** Rows gained their text or thumbnails. */
  preview(previews: Preview[]) {
    let changed = false;
    for (const preview of previews) {
      // The row on its way may have been read before this was saved.
      if (this.loading.has(preview.id)) this.early.set(preview.id, preview);
      const row = this.rows.get(preview.id);
      if (!row) continue;
      this.rows.set(row.id, withPreview(row, preview));
      changed = true;
    }
    if (changed) this.changed();
  }

  // The order

  /** Work out the order shown, keeping the screen on the same emails. */
  private arrange(hold?: string) {
    const [before, places] = [this.order, this.index];
    this.inside = new Map();
    for (const [id, { ids }] of this.open)
      for (const other of ids) if (other !== id) this.inside.set(other, id);
    this.order = [...this.matching].flatMap((id) => {
      if (this.inside.has(id)) return []; // it's under the row its conversation was opened on
      const conversation = this.open.get(id);
      return conversation
        ? [id, ...conversation.ids.filter((other) => other !== id)]
        : [id];
    });
    this.index = new Map(this.order.map((id, i) => [id, i]));

    if (this.current && !this.index.has(this.current)) {
      const place = Math.min(
        places.get(this.current) ?? 0,
        this.order.length - 1,
      );
      this.current = this.order[place] ?? null;
      this.tile = null;
    }
    if (before) this.follow(before, places, hold);
    this.changed();
  }

  /** The list moved under the screen: say which email to follow, so the same ones stay in view. */
  private follow(before: string[], places: Map<string, number>, hold?: string) {
    const { first } = this.screen;
    const id =
      hold ??
      (first > 0
        ? before.slice(first).find((id) => this.index.has(id))
        : undefined);
    if (id && this.index.get(id) !== places.get(id)) this.shift = { id };
  }

  /** The first row on screen that will still be here next time, for coming back to. */
  place(): string | null {
    if (!this.order || this.screen.first === 0) return null;
    return (
      this.order
        .slice(this.screen.first)
        .find((id) => this.matching.has(id) && !this.marked.has(id)) ?? null
    );
  }

  // Conversations

  isOpen = (id: string) => this.open.has(id);

  isInside = (id: string) => this.inside.has(id);

  /** Show the rest of an email's conversation under its row, or hide it. */
  async toggleConversation(row: Row) {
    if (this.open.delete(row.id)) {
      this.arrange(row.id);
      return;
    }
    const { ids, sizes } = await getConversation(row.thread_id);
    ids.forEach((id, i) => this.sizes.set(id, sizes[i]));
    if (!this.index.has(row.id) || this.inside.has(row.id)) return;
    this.open.set(row.id, { thread: row.thread_id, ids });
    this.arrange(row.id);
    this.show(this.screen.first, this.screen.last);
  }

  // Selecting

  selectedSize(): number {
    let total = 0;
    for (const id of this.selected) total += this.sizes.get(id) ?? 0;
    return total;
  }

  totalSize(): number {
    return (this.order ?? []).reduce(
      (total, id) => total + (this.sizes.get(id) ?? 0),
      0,
    );
  }

  /** Decided on since the list was opened, or in an open conversation, so it's shown as one line. */
  isFolded(id: string): boolean {
    return !this.canSelect(id) && this.statusOf(id) !== undefined;
  }

  /**
   * Whether an email may be selected. Where emails are chosen, only one known to have the decision that
   * the filters ask for: not one of an open conversation before its row says. With "Your decision" set to
   * All, and on Ready to clean, any email may be.
   */
  private canSelect(id: string): boolean {
    if (this.view !== "review" || this.filters.status === "all") return true;
    return this.statusOf(id) === this.filters.status;
  }

  /** An email's status, as far as it's known here before its row is fetched. */
  private statusOf(id: string): Status | undefined {
    const row = this.rows.get(id);
    if (row && !this.stale.has(id)) return row.status;
    const status = this.decided.get(id) ?? row?.status;
    if (status || this.filters.status === "all") return status;
    // One that matches the filters is listed because it has the status they ask for.
    return this.matching.has(id) ? this.filters.status : undefined;
  }

  /** What Select all takes: the emails that match the filters, not the rest of open conversations. */
  private allMatching(): string[] {
    return [...this.matching].filter((id) => this.canSelect(id));
  }

  /** How many emails Select all selects. */
  selectable(): number {
    return this.allMatching().length;
  }

  /** Whether Select all would add nothing: everything it takes is selected, and maybe more. */
  nothingToAdd(): boolean {
    return this.allMatching().every((id) => this.selected.has(id));
  }

  /** Whether the selection is exactly what Select all takes, so it can be called all of them. */
  allSelected(): boolean {
    return (
      this.selected.size > 0 &&
      this.selected.size === this.selectable() &&
      this.nothingToAdd()
    );
  }

  toggle(id: string) {
    if (!this.canSelect(id)) return;
    if (!this.selected.delete(id)) this.selected.add(id);
    this.startRange(id);
    this.changed();
  }

  /** A row was clicked without Shift, so the next Shift-click selects from here. */
  startRange(id: string) {
    this.rangeStart = id;
    this.rangeEnd = null;
  }

  /** Shift-click: everything from the last row chosen to this one. */
  selectTo(id: string) {
    this.rangeStart ??= id;
    this.rangeEnd = id;
    for (const other of this.between(this.rangeStart, id)) this.select(other);
    this.changed();
  }

  selectAll() {
    for (const id of this.allMatching()) this.selected.add(id);
    this.changed();
  }

  private select(id: string) {
    if (this.canSelect(id)) this.selected.add(id);
  }

  clearSelection() {
    this.selected.clear();
    this.rangeStart = this.current;
    this.rangeEnd = null;
    this.changed();
  }

  private between(from: string, to: string): string[] {
    const [a, b] = [this.index.get(from), this.index.get(to)];
    if (a === undefined || b === undefined || !this.order) return [to];
    return this.order.slice(Math.min(a, b), Math.max(a, b) + 1);
  }

  // The current row

  /** A row was clicked. The keyboard goes on from it, but it isn't outlined. */
  clicked(id: string) {
    const same = this.current === id && !this.outlined;
    this.outlined = false;
    if (this.current !== id) this.setCurrent(id);
    else if (!same) this.changed();
  }

  /** The focus came to something in a row. If a click brought it, the row is current already. */
  focused(id: string) {
    if (this.current === id) return;
    this.outlined = true;
    this.setCurrent(id);
  }

  private setCurrent(id: string) {
    this.current = id;
    this.tile = null;
    this.rangeEnd = null;
    this.focusOn = null;
    this.changed();
  }

  /**
   * Whether a key may act on the current row. If it isn't outlined, or has been scrolled out of view, the
   * key only shows it: nothing acts on an email the person can't see that it will act on.
   */
  currentInView(): boolean {
    const id = this.current ?? this.order?.[this.screen.first];
    if (id === undefined) return false;
    if (this.current === null || !this.outlined) {
      this.goTo(id);
      return false;
    }
    return this.bringIntoView(id);
  }

  /** Whether a row is in view already. If not, it is brought back. */
  bringIntoView(id: string): boolean {
    const place = this.index.get(id);
    if (
      this.current !== null &&
      (id === this.arriving || (place !== undefined && this.isShown(place)))
    )
      return true;
    this.goTo(id);
    return false;
  }

  private inView(id: string): boolean {
    if (id === this.arriving) return true; // keys pressed quickly are ahead of the scrolling
    const place = this.index.get(id);
    return (
      place !== undefined &&
      place >= this.screen.first &&
      place <= this.screen.last
    );
  }

  /** ↑ and ↓. From a row out of view, start again from the rows on screen. */
  move(by: 1 | -1, extend = false) {
    if (!this.order?.length) return;
    const from = this.current;
    if (!from || !this.inView(from)) {
      this.goTo(this.order[this.screen.first]);
      return;
    }
    const place = this.index.get(from)! + by;
    const to = this.order[place];
    if (!to) return;
    if (extend) {
      // The range grows and shrinks from where it started.
      if (this.rangeStart === null || this.rangeEnd !== from)
        this.rangeStart = from;
      for (const id of this.between(this.rangeStart, from))
        this.selected.delete(id);
      for (const id of this.between(this.rangeStart, to)) this.select(id);
    }
    this.goTo(to);
    if (extend) this.rangeEnd = to;
    else this.startRange(to);
  }

  private goTo(id: string) {
    if (this.current !== id) this.tile = null;
    this.current = id;
    this.outlined = true;
    const place = this.index.get(id);
    this.arriving = place !== undefined && this.isShown(place) ? null : id;
    this.reveal = { id };
    this.focusOn = id;
    this.changed();
  }

  /** ← and →, through the current row's attachments. */
  moveTile(by: 1 | -1) {
    const count = this.current
      ? (this.rows.get(this.current)?.attachments.length ?? 0)
      : 0;
    if (!count) return;
    const next = this.tile === null ? 0 : this.tile + by;
    this.tile = Math.max(0, Math.min(count - 1, next));
    this.changed();
  }

  /** Whether this row should take the keyboard focus, once. A row far away asks when it appears. */
  takeFocus(id: string): boolean {
    if (this.focusOn !== id) return false;
    this.focusOn = null;
    return true;
  }

  // Marking

  /** Mark emails and show what changed. Throws if it couldn't be saved. */
  async mark(
    ids: string[],
    status: Choice,
    downsize?: DownsizeSettings,
  ): Promise<Marked> {
    const before = new Map<string, Status>();
    for (const id of ids) {
      const had = this.statusOf(id);
      if (had) before.set(id, had);
    }
    const repeated =
      this.view === "review" && status === "remove" && this.filters.repeated;
    const save = saveInTurn(() =>
      markEmails(ids, status, downsize, repeated || undefined),
    );
    if (this.view === "review") {
      // Before it's saved, so that a list asked for meanwhile keeps them.
      for (const id of ids) if (this.matching.has(id)) this.marked.add(id);
      if (this.relisting) void this.relist(); // the one on its way doesn't know of them
    }
    const result = await save;
    if (result.undo != null) this.undo.set(result.undo, before);
    const skipped = new Set(result.skipped);
    for (const id of ids)
      if (!skipped.has(id)) {
        this.decided.set(id, status);
        this.selected.delete(id);
      }
    this.folds += 1;
    if (this.view === "queue")
      await this.relist(); // the Queue shows only what is queued
    else {
      this.refreshRows();
      this.changed();
    }
    // An open preview shows its email's status even if the email has left the list.
    if (ids.length === 1 && !this.index.has(ids[0])) await this.fetch(ids);
    return result;
  }

  /** A mark was undone, here or in another list. */
  async undone(mark: number) {
    for (const [id, had] of this.undo.get(mark) ?? []) {
      this.decided.set(id, had);
      if (this.rows.has(id)) this.stale.add(id);
    }
    this.undo.delete(mark);
    this.folds += 1;
    await this.relist();
  }

  private changed() {
    // Whatever has changed, the selection holds only listed emails that may be selected.
    for (const id of this.selected)
      if (!this.index.has(id) || !this.canSelect(id)) this.selected.delete(id);
    this.version += 1;
    for (const listener of this.listeners) listener();
  }
}

function withPreview(row: Row, preview: Preview): Row {
  return {
    ...row,
    text_start: preview.text_start,
    attachments: row.attachments.map((a) =>
      String(a.id) in preview.thumbnails
        ? { ...a, thumbnail: preview.thumbnails[String(a.id)] ?? null }
        : a,
    ),
  };
}

const LATER = 200; // rows to fill in once scrolling stops: the most the app takes

/** What to fetch from Gmail first: the screen, two screens ahead, the one behind, then what's next. */
export function previewWindow(
  order: string[],
  first: number,
  last: number,
  direction: "down" | "up",
): Omit<Window, "pictures"> {
  const screen = order.slice(first, last + 1).slice(0, 100);
  const size = screen.length;
  const above = order
    .slice(Math.max(0, first - 2 * size - LATER), first)
    .reverse();
  const below = order.slice(first + size, first + 3 * size + LATER);
  const [ahead, behind] =
    direction === "down" ? [below, above] : [above, below];
  return {
    screen,
    ahead: ahead.slice(0, 2 * size),
    behind: behind.slice(0, size),
    later: ahead.slice(2 * size, 2 * size + LATER),
  };
}
