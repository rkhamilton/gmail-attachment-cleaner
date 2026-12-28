import {
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { Input, SearchField } from "react-aria-components";
import {
  type AppState,
  type DownsizeSettings,
  RequestFailed,
  type Facets,
  type Filters,
  type NamedView,
  type Place,
  type Queue,
  type Row,
  type Sort,
  type Choice,
  type ThumbnailSize,
  type View,
  deleteView,
  getFacets,
  getPlace,
  getViews,
  gmailLink,
  onPreviews,
  renameView,
  runSeen,
  savePlace,
  saveView,
  undoMark,
} from "../api/client";
import { Header } from "../components/Header";
import { Icon } from "../components/Icon";
import { count, size } from "../format";
import { Banner, Checked } from "./Banner";
import { Cleaned } from "./Cleaned";
import { DownsizeDialog } from "./DownsizeDialog";
import { FilterPanels, PEOPLE_SHOWN, type PeopleOptions } from "./FilterPanels";
import { chips, noFilters, onlyPerson, sentTo } from "./filters";
import { Help } from "./Help";
import { EmailListStore, saveInTurn } from "./list";
import { ListBar } from "./ListBar";
import { emails, markedText, queued, whyNot } from "./marks";
import { MessageList } from "./MessageList";
import { Notice, type NoticeData } from "./Notice";
import { Preview } from "./Preview";
import { ReadySummary } from "./ReadyToClean";
import { RunCard } from "./RunCard";
import { slowed } from "./runs";
import { type Page, Steps } from "./Steps";
import { useShortcuts } from "./useShortcuts";

const TIP_HIDDEN = "tip-hidden"; // in the browser's storage, once the first tip is dismissed
const DEFAULT_DOWNSIZE: DownsizeSettings = {
  megapixels: 2,
  quality: 80,
  video_size: "1080p",
  video_quality: "balanced",
};
const NOTHING_QUEUED: Queue = {
  remove: 0,
  downsize: 0,
  frees: 0,
  adds: 0,
  download: 0,
  seconds: 0,
  days: 1,
};

/** The main screen: the three steps, from choosing emails to what has been cleaned. */
export function Browse({ state }: { state: AppState }) {
  const [place, setPlace] = useState<Place | null>(null);

  // Where the person was last time, before showing anything.
  useEffect(() => {
    getPlace().then(setPlace, () =>
      setPlace({
        filters: noFilters,
        sort: "biggest",
        thumbnail_size: "small",
        first_email: null,
        year: null,
      }),
    );
  }, []);

  if (place === null) return null;
  return <Browsing state={state} saved={place} />;
}

/** The list for a view and its filters. Other filters, or the other view, make a new one. */
function useList(
  view: View,
  filters: Filters,
  sort: Sort,
  index: string,
): EmailListStore {
  const query = JSON.stringify([view, filters]);
  const store = useMemo(
    () => new EmailListStore(view, filters, sort),
    // `query` stands for the view and filters. Another sort order keeps the list, with its selection.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [query],
  );
  useSyncExternalStore(store.subscribe, store.getVersion);
  // At first, and when a scan finds or drops emails, or what is ready to clean changes.
  useEffect(() => void store.relist(), [store, index]);
  useEffect(() => onPreviews((previews) => store.preview(previews)), [store]);
  return store;
}

/** A whole list was decided on at once: what to say in its place. */
interface Done {
  status: Choice;
  emails: number;
  size: number;
}

/** Emails to downsize, while the person chooses how small their pictures and videos become. */
interface Downsizing {
  ids: string[];
  initial: DownsizeSettings | null; // null for those used last
  all?: Done;
  then?: () => void;
}

function Browsing({ state, saved }: { state: AppState; saved: Place }) {
  const account = state.account ?? "";
  const [page, setPage] = useState<Page>("choose");
  const view: View = page === "ready" ? "queue" : "review";
  const [filters, setFilters] = useState<Filters>({
    ...noFilters,
    ...saved.filters,
  });
  const [sorts, setSorts] = useState<Record<View, Sort>>({
    review: saved.sort ?? "biggest",
    queue: "biggest",
  });
  const sort = sorts[view];
  const [thumbnailSize, setThumbnailSize] = useState<ThumbnailSize>(
    saved.thumbnail_size ?? "small",
  );
  const [year, setYear] = useState<string | null>(saved.year ?? null);
  const [search, setSearch] = useState(filters.search ?? "");
  const [people, setPeople] = useState<PeopleOptions>({
    by: "people",
    find: "",
    limit: PEOPLE_SHOWN,
  });
  const [counted, setCounted] = useState<{
    filters: Filters;
    facets: Facets;
  } | null>(null);
  const facets = counted?.facets ?? null;
  // People's and labels' names, for the title and chips. All those seen, because the filters may list
  // companies by now, while a person is still chosen.
  const [names, setNames] = useState<Record<string, string>>({});
  const [views, setViews] = useState<NamedView[]>([]);
  const [preview, setPreview] = useState<{ row: Row; index: number } | null>(
    null,
  );
  const [notice, setNotice] = useState<NoticeData | null>(null);
  const [done, setDone] = useState<Done | null>(null);
  const [downsizing, setDownsizing] = useState<Downsizing | null>(null);
  const [help, setHelp] = useState(false);
  const [tip, setTip] = useState(() => !localStorage.getItem(TIP_HIDDEN));
  const scroller = useRef<HTMLElement>(null);
  const searchBox = useRef<HTMLInputElement>(null);

  // Where the emails to choose from start when shown: last time's place, or the top after a filter changes.
  const [startAt, setStartAt] = useState(saved.first_email ?? null);
  const choosePlace = useRef(startAt);

  const run = state.run ?? null;
  const cleaning = run?.kind === "clean" ? run : null;
  const queue = state.review?.queue ?? NOTHING_QUEUED;
  const ready = queued(queue); // for the next clean, without those being cleaned now

  // Rows also change when a run starts, because its emails can't be marked, and when it ends.
  const indexVersion = `${state.totals?.messages}:${state.totals?.last_checked}:${cleaning !== null}`;
  // Ready to clean always lists exactly what will be cleaned, wherever it was marked.
  const store = useList(
    view,
    filters,
    sort,
    view === "queue"
      ? `${indexVersion}:${JSON.stringify(state.review?.queue)}`
      : indexVersion,
  );

  /** If what had the focus has gone, put it on the page, so Tab goes on from there. */
  const keepFocus = useCallback(
    () =>
      requestAnimationFrame(() => {
        if (document.activeElement === document.body)
          scroller.current?.focus({ preventScroll: true });
      }),
    [],
  );

  const changeFilters = useCallback(
    (next: Filters) => {
      // People chosen with only "Sent by you" chosen are recipients; otherwise senders. A switch clears them.
      if (sentTo(next) !== sentTo(filters)) next = { ...next, people: [] };
      setFilters(next);
      setSearch(next.search ?? "");
      if (!next.period) setYear(null);
      setStartAt(null);
      setDone(null);
    },
    [filters],
  );

  const changePage = (next: Page) => {
    if (next === page) return;
    setStartAt(next === "choose" ? choosePlace.current : null);
    setPage(next);
    setPreview(null);
    setDone(null);
    setNotice(null);
    // Cleaned says how the latest clean went, so its card isn't needed any more.
    if (next === "cleaned" && state.run_ended?.kind === "clean")
      void runSeen().catch(() => {});
    keepFocus();
  };
  const showAll = () => {
    changeFilters(noFilters);
    // What had the focus has gone, and so has the list's place.
    choosePlace.current = null;
    keepFocus();
  };

  // The search box filters as the person types, after a short pause.
  useEffect(() => {
    if (search === (filters.search ?? "")) return;
    const timer = setTimeout(() => changeFilters({ ...filters, search }), 250);
    return () => clearTimeout(timer);
  }, [search, filters, changeFilters]);

  // What each filter value would give, counting the other filters. Marking changes it too.
  const reviewVersion = JSON.stringify(state.review);
  useEffect(() => {
    if (page !== "choose") return;
    const controller = new AbortController();
    // A moment later, so marking quickly doesn't count everything again for each email.
    const timer = setTimeout(() => {
      getFacets(
        {
          filters,
          people_by: people.by,
          people_find: people.find,
          people_limit: people.limit,
          year,
        },
        controller.signal,
      ).then(
        (found) => {
          setCounted({ filters, facets: found });
          setNames((names) => ({
            ...names,
            ...Object.fromEntries(
              [...found.people, ...found.labels].map((c) => [c.value, c.label]),
            ),
          }));
        },
        () => {},
      );
    }, 100);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [page, filters, people, year, indexVersion, reviewVersion]);

  const loadViews = () => getViews().then(setViews, () => {});
  useEffect(() => void loadViews(), []);

  // Remember where the person is among the emails to choose from, a moment after it changes.
  const remember = useCallback(() => {
    void savePlace({
      filters,
      sort: sorts.review,
      thumbnail_size: thumbnailSize,
      first_email: choosePlace.current,
      year,
    }).catch(() => {});
  }, [filters, sorts.review, thumbnailSize, year]);
  const rememberSoon = useRef<ReturnType<typeof setTimeout> | null>(null);
  const scheduleRemember = useCallback(() => {
    if (rememberSoon.current) clearTimeout(rememberSoon.current);
    rememberSoon.current = setTimeout(remember, 500);
  }, [remember]);
  useEffect(scheduleRemember, [scheduleRemember]);
  const onScrolled = useCallback(() => {
    if (store.view !== "review") return;
    choosePlace.current = store.place();
    scheduleRemember();
  }, [store, scheduleRemember]);

  /** Say something other than what a mark did. The latest mark can still be undone. */
  const say = (text: string) =>
    setNotice((before) => ({
      text,
      undo: before?.undo ?? null,
      earlier: true,
      queued: false,
    }));
  // When a clean or an undo starts or ends, the buttons for it come and go, and so may a dialog. What was
  // marked before a clean can't be undone any more.
  const busy = run?.kind ?? null;
  const shown = useRef(busy);
  useEffect(() => {
    if (shown.current === busy) return;
    shown.current = busy;
    if (busy === "clean") setNotice(null);
    const timer = setTimeout(keepFocus, 300);
    return () => clearTimeout(timer);
  }, [busy, keepFocus]);

  const mark = async (
    ids: string[],
    status: Choice,
    { all, downsize }: { all?: Done; downsize?: DownsizeSettings } = {},
  ) => {
    try {
      const result = await store.mark(ids, status, downsize);
      const text = markedText(status, result, {
        ready: store.view === "queue",
        cleaning: cleaning !== null,
      });
      if (result.undo == null) say(text);
      else
        setNotice({
          text,
          undo: result.undo,
          earlier: false,
          queued: status === "remove" || status === "downsize",
        });
      // If some were skipped, the list stays, because it still has them.
      if (all && result.marked === ids.length) {
        setDone(all);
        choosePlace.current = null;
        scroller.current?.scrollTo({ top: 0 });
      }
    } catch {
      say(
        "Your choice couldn't be saved. Check that the app is still running, then try again.",
      );
    }
    keepFocus();
  };
  /** Mark one email, if the mark can apply to it. Downsize asks how small first. `then` follows the mark. */
  const markRow = (row: Row, status: Choice, then?: () => void) => {
    const reason = whyNot(row, status);
    if (reason) return say(reason);
    if (status === "downsize")
      return setDownsizing({ ids: [row.id], initial: row.downsize, then });
    void mark([row.id], status);
    then?.();
  };
  const markSelected = (status: Choice) => {
    const ids = [...store.selected];
    const all =
      page === "choose" &&
      ids.length > 1 &&
      store.allSelected() &&
      status !== "unreviewed" &&
      filters.status !== "all";
    const done = all
      ? { status, emails: ids.length, size: store.selectedSize() }
      : undefined;
    const then = () => store.clearSelection();
    if (status === "downsize")
      return setDownsizing({ ids, initial: null, all: done, then });
    void mark(ids, status, { all: done });
    then();
  };
  const undo = async (id: number) => {
    try {
      await saveInTurn(() => undoMark(id));
      setNotice({ text: "Undone.", undo: null, earlier: false, queued: false });
      setDone(null);
      await store.undone(id);
    } catch (error) {
      if (error instanceof RequestFailed && error.status === 410)
        setNotice({
          text: "This choice can no longer be undone.",
          undo: null,
          earlier: false,
          queued: false,
        });
      else say("Undo failed. Check that the app is still running.");
    }
    keepFocus();
  };

  const openPreview = (id: string, index: number) => {
    const row = store.row(id);
    if (!row?.attachments[index]) return;
    setPreview({ row, index });
    setNotice(null); // it may be about another email
  };

  const shortcuts = {
    mark: (status: Choice) => {
      if (store.selected.size > 0) return markSelected(status);
      const row = store.row(store.current!);
      if (row) markRow(row, status, () => store.move(1));
    },
    preview: openPreview,
    openInGmail: (id: string) => {
      const row = store.row(id);
      if (row)
        window.open(gmailLink(account, row.thread_id), "_blank", "noopener");
    },
    search: () => searchBox.current?.focus(),
    help: () => setHelp(true),
  };
  useShortcuts(store, shortcuts, page !== "cleaned" && done === null);

  const person = onlyPerson(filters);
  const from = person && (names[person.toLowerCase()] ?? person);
  const active = chips(filters, names);
  const total = store.order?.length ?? null;
  const unreviewed = state.review?.unreviewed ?? 0;

  // How many emails match. The list may also show some already decided on, and the rest of open
  // conversations, so the count comes from the filters, which count exactly those that match.
  const matching =
    counted?.filters === filters
      ? counted.facets.status.find((c) => c.value === filters.status)
      : null;
  const left = matching?.messages ?? total;
  const summary = left
    ? `${emails(left)}, ${size(matching?.size ?? store.totalSize())}`
    : "";

  const list = (
    <>
      <ListBar
        store={store}
        from={page === "choose" ? from : null}
        filtered={page === "choose" && active.length > 0}
        sort={sort}
        thumbnailSize={thumbnailSize}
        onSort={(next) => {
          setSorts({ ...sorts, [view]: next });
          store.sortBy(next);
          scroller.current?.scrollTo({ top: 0 });
        }}
        onThumbnailSize={setThumbnailSize}
        onMark={markSelected}
        onClear={() => {
          store.clearSelection();
          keepFocus();
        }}
      />
      <MessageList
        key={JSON.stringify([view, filters])}
        store={store}
        account={account}
        thumbnailSize={thumbnailSize}
        loading={!state.paused_until && !state.thumbnails_resume}
        cleaning={cleaning !== null}
        scroller={scroller}
        startAt={startAt}
        onScrolled={onScrolled}
        onOpen={openPreview}
        onMark={markRow}
      />
    </>
  );

  const ended = state.run_ended ?? null;
  const justCleaned = ended?.kind === "clean" && ended.done > 0;
  let content: ReactNode;
  if (page === "cleaned")
    content = state.savings && (
      <Cleaned
        state={state}
        savings={state.savings}
        busy={run !== null}
        onChoose={() => changePage("choose")}
      />
    );
  else if (page === "ready")
    content = (
      <>
        <h1>Ready to clean</h1>
        <ReadySummary state={state} queue={queue} run={cleaning} />
        {total === 0 && cleaning ? null : total === 0 ? (
          <Empty
            done={justCleaned}
            title={justCleaned ? "Cleaning complete" : "No emails to clean"}
            text={
              justCleaned
                ? "There are no more emails to clean."
                : "To add emails to this list, choose Remove files or Downsize on the Choose emails page."
            }
          >
            <button
              type="button"
              className="primary"
              onClick={() => changePage("choose")}
            >
              Choose emails
            </button>
          </Empty>
        ) : (
          list
        )}
      </>
    );
  else {
    const showOthers = unreviewed > 0 && active.length > 0 && (
      <button
        type="button"
        className={done && done.status !== "keep" ? "" : "primary"}
        onClick={showAll}
      >
        Show all {emails(unreviewed)}
      </button>
    );
    content = (
      <>
        <div className="title">
          <h1>
            {filters.status === "failed"
              ? "Emails that couldn't be cleaned"
              : filters.status === "skipped"
                ? "Skipped emails"
                : from
                  ? `Emails from ${from}`
                  : "Emails with attachments"}
          </h1>
          <span className="title-count" aria-live="polite">
            {done ? "" : summary}
          </span>
          <Checked state={state} />
        </div>
        {tip && active.length === 0 && !done && (
          <div className="tip">
            <Icon name="shield" size={26} />
            <p>
              <strong>
                Your emails are kept. Only their attachments are removed or
                downsized.
              </strong>
              <br />
              Choose emails to add them to Ready to clean. Nothing changes in
              Gmail until you click Clean, and you can undo for up to 30 days.
            </p>
            <button
              type="button"
              className="icon-button"
              aria-label="Hide this tip"
              onClick={() => {
                localStorage.setItem(TIP_HIDDEN, "yes");
                setTip(false);
                keepFocus();
              }}
            >
              <Icon name="close" />
            </button>
          </div>
        )}
        <div className="search-row">
          <SearchField
            className="search"
            aria-label="Search people, subjects and file names"
            value={search}
            onChange={setSearch}
          >
            <Icon name="search" />
            <Input
              ref={searchBox}
              placeholder="Search people, subjects and file names"
            />
          </SearchField>
          {active.length > 0 && (
            <div className="chips" role="group" aria-label="Active filters">
              {active.map((chip) => (
                <button
                  key={chip.key}
                  type="button"
                  className="chip"
                  aria-label={`Remove filter: ${chip.label}`}
                  onClick={() => {
                    changeFilters(chip.remove(filters));
                    keepFocus();
                  }}
                >
                  {chip.label}
                  <Icon name="close" size={16} />
                </button>
              ))}
              <button type="button" className="link" onClick={showAll}>
                Show all emails
              </button>
            </div>
          )}
        </div>
        {done ? (
          <Empty
            done
            title={
              done.status === "keep"
                ? `${emails(done.emails)}${from ? ` from ${from}` : ""} will keep ${done.emails === 1 ? "its" : "their"} files`
                : `${emails(done.emails)}${from ? ` from ${from}` : ""} added to Ready to clean`
            }
            text={
              done.status === "keep"
                ? "Nothing changes in Gmail."
                : `${done.status === "remove" ? `Total: ${size(done.size)}. ` : ""}Nothing changes in Gmail until you clean them.`
            }
          >
            {done.status !== "keep" && (
              <button
                type="button"
                className="primary"
                onClick={() => changePage("ready")}
              >
                Go to Ready to clean
              </button>
            )}
            {showOthers}
          </Empty>
        ) : total === 0 ? (
          <NothingLeft
            from={from}
            filtered={active.length > 0}
            facets={counted?.filters === filters ? counted.facets : null}
            ready={ready}
            onReady={() => changePage("ready")}
            onCleaned={() => changePage("cleaned")}
          >
            {showOthers}
          </NothingLeft>
        ) : (
          list
        )}
      </>
    );
  }

  const said = (
    <Notice
      notice={notice}
      onUndo={(id) => void undo(id)}
      onReady={page === "ready" ? null : () => changePage("ready")}
      onDismiss={() => {
        setNotice(null);
        keepFocus();
      }}
    />
  );

  return (
    <div className="app">
      {page !== "cleaned" && (
        <button
          type="button"
          className="primary skip"
          onClick={() => store.move(1)}
        >
          Skip to emails
        </button>
      )}
      <Header state={state} help={<Help open={help} onOpen={setHelp} />}>
        <Steps page={page} ready={ready} onPage={changePage} />
      </Header>
      <Banner state={state} />
      {/* Before the emails, so that Tab reaches them without going through every row. */}
      <RunCard
        run={page === "ready" && cleaning ? null : run}
        suggest={!!run && slowed(run, state)}
        next={ready}
        ended={ended}
        carryOn={state.carry_on ?? null}
        pageAsks={page === "ready"}
        onCleaned={page === "cleaned" ? null : () => changePage("cleaned")}
        onDismiss={() => {
          void runSeen().catch(() => {});
          setTimeout(keepFocus, 300); // once the app has said it's gone
        }}
        onShow={(status) => {
          choosePlace.current = null;
          changePage("choose");
          changeFilters({ ...noFilters, status });
        }}
      />
      {!preview && said}
      <div className="workspace">
        {page === "choose" && (
          <FilterPanels
            facets={facets}
            filters={filters}
            people={people}
            year={year}
            views={views}
            onFilters={changeFilters}
            onPeople={setPeople}
            onYear={setYear}
            onSaveView={(name) => void saveView(name, filters).then(loadViews)}
            onRenameView={(saved, name) =>
              void renameView(saved.id, name).then(loadViews)
            }
            onDeleteView={(saved) => void deleteView(saved.id).then(loadViews)}
          />
        )}
        <main key={page} className="content" ref={scroller} tabIndex={-1}>
          <div className={page === "choose" ? "column" : "column narrow"}>
            {content}
          </div>
        </main>
      </div>
      {preview && (
        <Preview
          row={store.row(preview.row.id) ?? preview.row}
          index={preview.index}
          account={account}
          onIndex={(index) => setPreview({ ...preview, index })}
          onMark={(status) =>
            markRow(store.row(preview.row.id) ?? preview.row, status)
          }
          onClose={() => setPreview(null)}
          notice={said}
          covered={downsizing !== null}
        />
      )}
      {downsizing && (
        <DownsizeDialog
          ids={downsizing.ids}
          initial={
            downsizing.initial ?? state.last_downsize ?? DEFAULT_DOWNSIZE
          }
          limits={state.limits}
          onDone={(downsize) => {
            const { ids, all, then } = downsizing;
            setDownsizing(null);
            void mark(ids, "downsize", { all, downsize });
            then?.();
          }}
          onClose={() => setDownsizing(null)}
        />
      )}
    </div>
  );
}

/** In place of a list with nothing in it. */
function Empty({
  title,
  text,
  done = false,
  children,
}: {
  title: string;
  text: string;
  done?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="empty">
      {done && (
        <span className="empty-done">
          <Icon name="check" size={28} />
        </span>
      )}
      <h2>{title}</h2>
      <p>{text}</p>
      <div className="empty-actions">{children}</div>
    </div>
  );
}

/** No emails match the filters: perhaps because the person has been through them all. */
function NothingLeft({
  from,
  filtered,
  facets,
  ready,
  onReady,
  onCleaned,
  children,
}: {
  from: string | null;
  filtered: boolean;
  facets: Facets | null; // for these filters, once they're counted
  ready: number;
  onReady: () => void;
  onCleaned: () => void;
  children: ReactNode;
}) {
  if (!from && filtered)
    return (
      <Empty
        title="No emails match"
        text="Try fewer filters, or a different search."
      >
        {children}
      </Empty>
    );
  const cleaned = facets?.cleaned ?? 0;
  const kept = facets?.status.find((c) => c.value === "keep")?.messages ?? 0;
  const became = [
    [facets?.cleaning ?? 0, "being cleaned now"],
    [facets?.queued ?? 0, "in Ready to clean"],
    [cleaned, "cleaned"],
    [kept, "with files kept"],
  ] as const;
  const said = became
    .filter(([n]) => n > 0)
    .map(([n, what], i) => `${i ? count(n) : emails(n)} ${what}`);
  return (
    <Empty
      done
      title={`No more emails${from ? ` from ${from}` : ""} to review`}
      text={
        said.length
          ? `${said.join(", ")}.`
          : "New emails with attachments will appear here."
      }
    >
      {children}
      {ready > 0 && (
        <button type="button" onClick={onReady}>
          Go to Ready to clean ({count(ready)})
        </button>
      )}
      {cleaned > 0 && (
        <button type="button" onClick={onCleaned}>
          View cleaned emails
        </button>
      )}
    </Empty>
  );
}
