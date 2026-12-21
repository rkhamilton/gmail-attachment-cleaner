import { useVirtualizer } from "@tanstack/react-virtual";
import { type RefObject, useEffect, useLayoutEffect, useRef } from "react";
import type { Filters, Row, Sort, ThumbnailSize } from "../api/client";
import { showWindow } from "../api/client";
import { rowHeight } from "./display";
import { LoadingRow, MessageRow } from "./MessageRow";
import { PAGE, type Rows } from "./useRows";

const WINDOW_EVERY = 150; // ms between telling the app what's on screen while scrolling

/**
 * The message list. Only the rows near the screen exist in the page, so thousands cost nothing; every
 * row has its height from the start. As it scrolls, it tells the app which rows are on screen.
 */
export function MessageList({
  rows,
  filters,
  sort,
  account,
  thumbnailSize,
  scroller,
  firstRow,
  onFirstRow,
  onOpen,
}: {
  rows: Rows;
  filters: Filters;
  sort: Sort;
  account: string;
  thumbnailSize: ThumbnailSize;
  scroller: RefObject<HTMLElement | null>;
  firstRow: number; // where to start, when the list is first shown
  onFirstRow: (index: number) => void;
  onOpen: (row: Row, attachmentIndex: number) => void;
}) {
  const height = rowHeight(thumbnailSize);
  const listTop = useRef<HTMLDivElement>(null);
  const virtualizer = useVirtualizer({
    count: rows.total ?? 0,
    getScrollElement: () => scroller.current,
    estimateSize: () => height,
    overscan: 6,
    // A first guess at the pane's size, until it is measured: enough to show a screen of rows at once.
    initialRect: { width: 1000, height: 900 },
    scrollMargin: listTop.current?.offsetTop ?? 0,
    getItemKey: (index) => rows.row(index)?.id ?? `loading-${index}`,
  });

  // A new thumbnail size changes every row's height.
  useEffect(() => virtualizer.measure(), [height, virtualizer]);

  const items = virtualizer.getVirtualItems();
  const range = virtualizer.range;
  const first = range?.startIndex ?? 0;
  const last = range?.endIndex ?? 0;

  // Load the rows on screen, a page either side.
  useEffect(() => {
    if (rows.total) rows.load(first - PAGE / 2, last + PAGE / 2);
  }, [first, last, rows]);

  // Tell the app what's on screen, at most every WINDOW_EVERY ms, with the direction of scrolling.
  const previous = useRef({
    first: -1,
    sent: 0,
    timer: 0 as ReturnType<typeof setTimeout> | 0,
  });
  const query = JSON.stringify([filters, sort]);
  useEffect(() => {
    if (!rows.total) return;
    const state = previous.current;
    const direction = first < state.first ? "up" : "down";
    state.first = first;
    const send = () => {
      state.sent = Date.now();
      state.timer = 0;
      void showWindow({ filters, sort, first, last, direction }).catch(
        () => {},
      );
    };
    if (state.timer) clearTimeout(state.timer);
    const wait = WINDOW_EVERY - (Date.now() - state.sent);
    if (wait <= 0) send();
    else state.timer = setTimeout(send, wait);
    onFirstRow(first);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `query` stands for filters and sort
  }, [first, last, query, rows.total, onFirstRow]);

  // Go back to where the person was, once the list knows its length.
  const restored = useRef(false);
  useLayoutEffect(() => {
    if (restored.current || !rows.total) return;
    restored.current = true;
    if (firstRow > 0 && firstRow < rows.total)
      virtualizer.scrollToIndex(firstRow, { align: "start" });
  }, [rows.total, firstRow, virtualizer]);

  return (
    <div
      ref={listTop}
      className="list"
      style={{ height: virtualizer.getTotalSize() }}
      aria-label="Emails with attachments"
      role="feed"
      aria-busy={rows.total === null}
    >
      {items.map((item) => {
        const row = rows.row(item.index);
        return (
          <div
            key={item.key}
            data-index={item.index}
            ref={virtualizer.measureElement}
            className="list-item"
            style={{
              transform: `translateY(${item.start - virtualizer.options.scrollMargin}px)`,
            }}
            aria-posinset={item.index + 1}
            aria-setsize={rows.total ?? -1}
          >
            {row ? (
              <MessageRow
                row={row}
                account={account}
                thumbnailSize={thumbnailSize}
                onOpen={(index) => onOpen(row, index)}
              />
            ) : (
              <div style={{ height }}>
                <LoadingRow />
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
