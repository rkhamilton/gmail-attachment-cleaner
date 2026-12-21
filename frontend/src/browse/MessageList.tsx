import { useVirtualizer } from "@tanstack/react-virtual";
import {
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";
import type { Row, Choice, ThumbnailSize } from "../api/client";
import { showWindow } from "../api/client";
import { rowHeight } from "./display";
import { type EmailListStore, previewWindow } from "./list";
import { LoadingRow, MessageRow } from "./MessageRow";

const NONE: string[] = []; // while the list loads
const WINDOW_EVERY = 150; // ms between telling the app what's on screen while scrolling

/**
 * The message list. Only the rows near the screen exist in the page, so thousands cost nothing; every
 * row has its height from the start. As it scrolls, it tells the app which rows are on screen.
 */
export function MessageList({
  store,
  account,
  thumbnailSize,
  scroller,
  startAt,
  onScrolled,
  onOpen,
  onMark,
}: {
  store: EmailListStore;
  account: string;
  thumbnailSize: ThumbnailSize;
  scroller: RefObject<HTMLElement | null>;
  startAt: string | null; // the email to start from, when the list is first shown
  onScrolled: () => void;
  onOpen: (id: string, attachment: number) => void;
  onMark: (row: Row, status: Choice) => void;
}) {
  const height = rowHeight(thumbnailSize);
  const order = store.order ?? NONE;
  const virtualizer = useVirtualizer({
    count: order.length,
    getScrollElement: () => scroller.current,
    estimateSize: () => height,
    overscan: 6,
    // A first guess at the pane's size, until it is measured: enough to show a screen of rows at once.
    initialRect: { width: 1000, height: 900 },
    getItemKey: useCallback((index: number) => order[index], [order]),
  });

  // A mark key acts only on a row whose top line is on screen.
  useEffect(() => {
    store.isShown = (place) => {
      const row = virtualizer.measurementsCache[place];
      const pane = virtualizer.scrollRect?.height ?? 0;
      const top = (row?.start ?? 0) - (virtualizer.scrollOffset ?? 0);
      return row !== undefined && top + 12 >= 0 && top + 42 <= pane;
    };
  }, [store, virtualizer]);

  // A new thumbnail size changes every row's height.
  useEffect(() => virtualizer.measure(), [height, virtualizer]);

  const items = virtualizer.getVirtualItems();
  const first = virtualizer.range?.startIndex ?? 0;
  const last = virtualizer.range?.endIndex ?? 0;

  // Load the rows on screen, and tell the app what they are, at most every WINDOW_EVERY ms.
  const previous = useRef({
    first: -1,
    sent: 0,
    timer: 0 as ReturnType<typeof setTimeout> | 0,
  });
  useEffect(() => {
    if (!order.length) return;
    store.show(first, last);
    const state = previous.current;
    const direction = first < state.first ? "up" : "down";
    state.first = first;
    const send = () => {
      state.sent = Date.now();
      state.timer = 0;
      void showWindow(previewWindow(order, first, last, direction)).catch(
        () => {},
      );
    };
    if (state.timer) clearTimeout(state.timer);
    const wait = WINDOW_EVERY - (Date.now() - state.sent);
    if (wait <= 0) send();
    else state.timer = setTimeout(send, wait);
    onScrolled();
  }, [first, last, order, store, onScrolled]);

  // Start where the person was, once the list is known, or else at the top.
  const started = useRef(false);
  useLayoutEffect(() => {
    if (started.current || !store.order) return;
    started.current = true;
    const place = startAt === null ? undefined : store.indexOf(startAt);
    if (place) virtualizer.scrollToIndex(place, { align: "start" });
    else scroller.current?.scrollTo({ top: 0 });
  }, [store.order, store, startAt, virtualizer, scroller]);

  // When rows are added or taken out above the screen, keep the same emails in view.
  const { shift, reveal } = store;
  useLayoutEffect(() => {
    if (shift && scroller.current)
      scroller.current.scrollTop += shift.rows * height;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only for a new shift, not a new height
  }, [shift, scroller]);

  // The keyboard moved to a row.
  useLayoutEffect(() => {
    const place = reveal && store.indexOf(reveal.id);
    if (place != null) virtualizer.scrollToIndex(place, { align: "auto" });
  }, [reveal, store, virtualizer]);

  return (
    <div
      className="list"
      style={{ height: virtualizer.getTotalSize() }}
      aria-label={store.view === "queue" ? "Queued emails" : "Emails"}
      role="feed"
      aria-busy={store.order === null}
    >
      {items.map((item) => {
        const row = store.row(order[item.index]);
        return (
          <div
            key={item.key}
            data-index={item.index}
            ref={virtualizer.measureElement}
            className="list-item"
            style={{ transform: `translateY(${item.start}px)` }}
          >
            {row ? (
              <MessageRow
                row={row}
                store={store}
                account={account}
                thumbnailSize={thumbnailSize}
                position={item.index + 1}
                count={order.length}
                onOpen={(index) => onOpen(row.id, index)}
                onMark={(status) => onMark(row, status)}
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
