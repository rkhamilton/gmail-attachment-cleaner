import { useEffect, useMemo, useSyncExternalStore } from "react";
import {
  type Filters,
  type Preview,
  type Row,
  type Sort,
  listMessages,
  onPreviews,
} from "../api/client";

export const PAGE = 50;

/** One list's rows, fetched a page at a time from the index as they come into view. */
class RowStore {
  total: number | null = null; // null until the first page arrives
  totalSize = 0;
  private rows = new Map<number, Row>();
  private pages = new Map<number, number>(); // page to the generation it was fetched in
  private loading = new Set<number>();
  private generation = 0; // bumped when the index changes, so pages are fetched again
  private version = 0;
  private listeners = new Set<() => void>();
  private stopped = false;
  private index: { known: boolean; version: unknown } = {
    known: false,
    version: null,
  };

  private readonly filters: Filters;
  private readonly sort: Sort;

  constructor(filters: Filters, sort: Sort) {
    this.filters = filters;
    this.sort = sort;
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getVersion = () => this.version;

  row = (index: number) => this.rows.get(index);

  /** Make sure the rows from `start` to `end` are loaded. */
  load = (start: number, end: number) => {
    const last = this.total === null ? 0 : Math.min(end, this.total - 1);
    for (
      let page = Math.floor(Math.max(0, start) / PAGE);
      page <= Math.floor(last / PAGE);
      page++
    )
      this.fetch(page);
  };

  /** Note which version of the index this is. When it changes, fetch the shown pages again. */
  indexIs(version: unknown) {
    if (this.index.known && this.index.version !== version) this.refresh();
    this.index = { known: true, version };
  }

  /** Their rows stay until the new ones come. */
  private refresh() {
    this.generation += 1;
    this.loading.clear();
    const shown = new Set([
      0,
      ...[...this.rows.keys()].map((i) => Math.floor(i / PAGE)),
    ]);
    for (const page of shown) this.fetch(page);
  }

  /** A row gained its text or thumbnails. */
  preview(previews: Preview[]) {
    const byId = new Map(previews.map((p) => [p.id, p]));
    let changed = false;
    for (const [index, row] of this.rows) {
      const preview = byId.get(row.id);
      if (preview) {
        this.rows.set(index, withPreview(row, preview));
        changed = true;
      }
    }
    if (changed) this.changed();
  }

  stop() {
    this.stopped = true;
  }

  private fetch(page: number) {
    if (this.loading.has(page) || this.pages.get(page) === this.generation)
      return;
    this.loading.add(page);
    const generation = this.generation;
    listMessages({
      filters: this.filters,
      sort: this.sort,
      offset: page * PAGE,
      limit: PAGE,
    })
      .then((result) => {
        this.loading.delete(page);
        if (this.stopped || generation !== this.generation) return;
        this.total = result.total;
        this.totalSize = result.total_size;
        this.pages.set(page, generation);
        result.rows.forEach((row, i) => this.rows.set(page * PAGE + i, row));
        for (const index of [...this.rows.keys()]) {
          if (index >= result.total) this.rows.delete(index);
        }
        this.changed();
      })
      .catch(() => this.loading.delete(page));
  }

  private changed() {
    this.version += 1;
    for (const listener of this.listeners) listener();
  }
}

export type Rows = Pick<RowStore, "total" | "totalSize" | "row" | "load">;

/**
 * The message list for some filters and sort order. `refresh` changes when the index does (after a
 * scan), and the pages on screen are fetched again.
 */
export function useRows(filters: Filters, sort: Sort, refresh: unknown): Rows {
  const query = JSON.stringify([filters, sort]);
  // A new store for each list. `query` stands for filters and sort, which are new objects each time.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const store = useMemo(() => new RowStore(filters, sort), [query]);
  useSyncExternalStore(store.subscribe, store.getVersion);

  useEffect(() => {
    store.load(0, 0);
    const stopListening = onPreviews((previews) => store.preview(previews));
    return () => {
      stopListening();
      store.stop();
    };
  }, [store]);

  useEffect(() => store.indexIs(refresh), [refresh, store]);

  return store;
}

export function withPreview(row: Row, preview: Preview): Row {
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
