import { useVirtualizer } from "@tanstack/react-virtual";
import {
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { Row, Choice, ThumbnailSize } from "../api/client";
import { showWindow } from "../api/client";
import { BAR, foldedHeight, rowHeight, rowLayout, tilesShown } from "./display";
import { type EmailListStore, previewWindow } from "./list";
import { LoadingRow, MessageRow } from "./MessageRow";

const NONE: string[] = []; // while the list loads
const WINDOW_EVERY = 150; // ms between telling the app what's on screen while scrolling
const MOST_PICTURES = 500; // the most the app takes

/**
 * The message list. Only the rows near the screen exist in the page, so thousands cost nothing; every
 * row has its height from the start. As it scrolls, it tells the app which rows are on screen.
 */
export function MessageList({
  store,
  account,
  thumbnailSize,
  loading,
  cleaning,
  scroller,
  startAt,
  onScrolled,
  onOpen,
  onMark,
}: {
  store: EmailListStore;
  account: string;
  thumbnailSize: ThumbnailSize;
  loading: boolean; // thumbnails load by themselves
  cleaning: boolean; // so what is marked now waits for the next clean
  scroller: RefObject<HTMLElement | null>; // the whole page, of which the list is the last part
  startAt: string | null; // the email to start from, when the list is first shown
  onScrolled: () => void;
  onOpen: (id: string, attachment: number) => void;
  onMark: (row: Row, status: Choice) => void;
}) {
  // The list's width decides how its rows are laid out, and it starts below the page's title.
  const list = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState<{ width: number; top: number } | null>(null);
  const measureBox = useCallback(() => {
    if (!list.current) return;
    const { clientWidth: width, offsetTop: top } = list.current;
    setBox((box) =>
      box?.width === width && box.top === top ? box : { width, top },
    );
  }, []);
  useLayoutEffect(measureBox);
  useEffect(() => {
    const observer = new ResizeObserver(measureBox);
    observer.observe(list.current!.parentElement!);
    return () => observer.disconnect();
  }, [measureBox]);

  const layout = rowLayout(box?.width ?? 1000, thumbnailSize, store.view);
  const height = rowHeight(layout);
  const top = box?.top ?? 0;
  const order = store.order ?? NONE;
  const heightOf = (index: number) =>
    store.isFolded(order[index]) ? foldedHeight : height;
  const virtualizer = useVirtualizer({
    count: order.length,
    getScrollElement: () => scroller.current,
    estimateSize: heightOf,
    overscan: 6,
    scrollMargin: top,
    scrollPaddingStart: BAR,
    // A first guess at the pane's size, until it is measured: enough to show a screen of rows at once.
    initialRect: { width: 1000, height: 900 },
    getItemKey: useCallback((index: number) => order[index], [order]),
  });

  // A mark key acts only on a row whose top line is on screen, and not under the bar.
  useEffect(() => {
    store.isShown = (place) => {
      const row = virtualizer.measurementsCache[place];
      const pane = virtualizer.scrollRect?.height ?? 0;
      const at = (row?.start ?? 0) - (virtualizer.scrollOffset ?? 0);
      return row !== undefined && at + 12 >= BAR && at + 42 <= pane;
    };
  }, [store, virtualizer]);

  const items = virtualizer.getVirtualItems();
  const first = virtualizer.range?.startIndex ?? 0;
  const last = virtualizer.range?.endIndex ?? 0;

  // When rows above the screen are added, taken out or change height, keep the same emails in view.
  const { shift, reveal } = store;
  const heights = `${store.folds}:${height}`;
  const drawn = useRef({ heights, shift, tops: new Map<string, number>() });
  useLayoutEffect(() => {
    const before = drawn.current;
    const pane = scroller.current;
    const resized = heights !== before.heights;
    const moved = shift !== before.shift ? shift?.id : undefined;
    if (pane && (resized || moved)) {
      const { scrollTop } = pane;
      const hold =
        moved ??
        [...before.tops].find(([, at]) => at + top >= scrollTop + BAR)?.[0];
      if (resized) {
        virtualizer.measure();
        // Rows with their message open are taller than the rest.
        for (const row of list.current!.children)
          virtualizer.measureElement(row as HTMLElement);
      }
      virtualizer.getTotalSize(); // works out every row's place again
      const was = hold && before.tops.get(hold);
      const now = hold && store.indexOf(hold);
      if (was !== undefined && was !== "" && typeof now === "number") {
        const at = virtualizer.measurementsCache[now].start - top;
        pane.scrollTop = scrollTop + at - was;
      }
    }
    drawn.current = {
      heights,
      shift,
      tops: new Map(
        items.map(({ index, start }) => [order[index], start - top]),
      ),
    };
  });

  // The pictures that can be seen in the rows on screen, once those are loaded. As text, so that it changes
  // only when they do.
  const pictures = order
    .slice(first, last + 1)
    .flatMap((id) => {
      const files = store.isFolded(id)
        ? []
        : (store.row(id)?.attachments ?? []);
      return files
        .slice(0, files.length && tilesShown(files, layout))
        .filter((file) => file.kind === "picture");
    })
    .map((file) => file.id)
    .slice(0, MOST_PICTURES)
    .join();

  // Load the rows on screen, and tell the app what they are, at most every WINDOW_EVERY ms.
  const previous = useRef({
    first: -1,
    direction: "down" as "down" | "up",
    sent: 0,
    timer: 0 as ReturnType<typeof setTimeout> | 0,
  });
  useEffect(() => {
    if (!order.length) return;
    store.show(first, last);
    const state = previous.current;
    if (first !== state.first)
      state.direction = first < state.first ? "up" : "down";
    state.first = first;
    const send = () => {
      state.sent = Date.now();
      state.timer = 0;
      void showWindow({
        ...previewWindow(order, first, last, state.direction),
        pictures: pictures ? pictures.split(",").map(Number) : [],
      }).catch(() => {});
    };
    if (state.timer) clearTimeout(state.timer);
    const wait = WINDOW_EVERY - (Date.now() - state.sent);
    if (wait <= 0) send();
    else state.timer = setTimeout(send, wait);
    onScrolled();
  }, [first, last, order, pictures, store, onScrolled]);

  // Start where the person was, once the list is known, or else at the top.
  const started = useRef(false);
  const ready = store.order !== null && box !== null;
  useLayoutEffect(() => {
    if (started.current || !ready) return;
    started.current = true;
    const place = startAt === null ? undefined : store.indexOf(startAt);
    if (place) virtualizer.scrollToIndex(place, { align: "start" });
    else scroller.current?.scrollTo({ top: 0 });
  }, [ready, store, startAt, virtualizer, scroller]);

  // The keyboard moved to a row.
  useLayoutEffect(() => {
    const place = reveal && store.indexOf(reveal.id);
    if (place != null) virtualizer.scrollToIndex(place, { align: "auto" });
  }, [reveal, store, virtualizer]);

  const classes = [
    "list",
    `list-${thumbnailSize}`,
    layout.beside ? "beside" : "under",
    store.view === "queue" && "list-ready",
  ];
  return (
    <div
      ref={list}
      className={classes.filter(Boolean).join(" ")}
      style={{ height: virtualizer.getTotalSize() }}
      aria-label={store.view === "queue" ? "Emails ready to clean" : "Emails"}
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
            style={{ transform: `translateY(${item.start - top}px)` }}
          >
            {row ? (
              <MessageRow
                row={row}
                store={store}
                account={account}
                layout={layout}
                loading={loading}
                cleaning={cleaning}
                position={item.index + 1}
                count={order.length}
                onOpen={(index) => onOpen(row.id, index)}
                onMark={(status) => onMark(row, status)}
              />
            ) : (
              <LoadingRow height={heightOf(item.index)} />
            )}
          </div>
        );
      })}
    </div>
  );
}
