import {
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
  RequestFailed,
  type Facets,
  type Filters,
  type NamedView,
  type Place,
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
  savePlace,
  saveView,
  undoMark,
} from "../api/client";
import { Header } from "../components/Header";
import { count, size } from "../format";
import { FilterPanels, PEOPLE_SHOWN, type PeopleOptions } from "./FilterPanels";
import { chips, isActive, noFilters, sentTo } from "./filters";
import { EmailListStore, saveInTurn } from "./list";
import { emails, markedText, whyNot } from "./marks";
import { MessageList } from "./MessageList";
import { History } from "./History";
import { BackToReview, Navigation, type Page } from "./Navigation";
import { Notice, type NoticeData } from "./Notice";
import { Preview } from "./Preview";
import { QueueBanner } from "./QueueBanner";
import { RunStatus } from "./RunStatus";
import { SelectionBar } from "./SelectionBar";
import { Shortcuts } from "./Shortcuts";
import { StatusLine } from "./StatusLine";
import { useShortcuts } from "./useShortcuts";

const SORTS: { value: Sort; label: string }[] = [
  { value: "biggest", label: "Biggest first" },
  { value: "newest", label: "Newest first" },
  { value: "oldest", label: "Oldest first" },
  { value: "sender", label: "Sender A–Z" },
];

const THUMBNAILS: { value: ThumbnailSize; label: string; name: string }[] = [
  { value: "small", label: "S", name: "Small thumbnails" },
  { value: "medium", label: "M", name: "Medium thumbnails" },
  { value: "large", label: "L", name: "Large thumbnails" },
];

/** The main screen: Review and the Queue, the filters that narrow Review, and the preview. */
export function Browse({ state }: { state: AppState }) {
  const [place, setPlace] = useState<Place | null>(null);

  // Where the person was last time, before showing anything.
  useEffect(() => {
    getPlace().then(setPlace, () =>
      setPlace({
        filters: noFilters,
        sort: "biggest",
        thumbnail_size: "medium",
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
  // At first, and when a scan finds or drops emails, or the queue changes.
  useEffect(() => void store.relist(), [store, index]);
  useEffect(() => onPreviews((previews) => store.preview(previews)), [store]);
  return store;
}

function Browsing({ state, saved }: { state: AppState; saved: Place }) {
  const account = state.account ?? "";
  const [page, setPage] = useState<Page>("review");
  const view: View = page === "queue" ? "queue" : "review";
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
    saved.thumbnail_size ?? "medium",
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
  const [views, setViews] = useState<NamedView[]>([]);
  const [preview, setPreview] = useState<{ row: Row; index: number } | null>(
    null,
  );
  const [notice, setNotice] = useState<NoticeData | null>(null);
  const [help, setHelp] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const searchBox = useRef<HTMLInputElement>(null);

  // Where Review starts when shown: last time's place, or the top after its filters change.
  const [startAt, setStartAt] = useState(saved.first_email ?? null);
  const reviewPlace = useRef(startAt);

  // Rows also change when a run starts, because its emails can't be marked, and when it ends.
  const cleaning = state.run?.kind === "clean";
  const indexVersion = `${state.totals?.messages}:${state.totals?.last_checked}:${cleaning}`;
  // The Queue always lists exactly what is queued, wherever it was marked.
  const store = useList(
    view,
    filters,
    sort,
    view === "queue"
      ? `${indexVersion}:${JSON.stringify(state.review?.queue)}`
      : indexVersion,
  );

  const changeFilters = useCallback(
    (next: Filters) => {
      // People chosen with only "Me" chosen are recipients; otherwise senders. A switch clears them.
      if (sentTo(next) !== sentTo(filters)) next = { ...next, people: [] };
      setFilters(next);
      setSearch(next.search ?? "");
      if (!next.period) setYear(null);
      setStartAt(null);
    },
    [filters],
  );

  const changePage = (next: Page) => {
    if (next === page) return;
    setStartAt(next === "review" ? reviewPlace.current : null);
    setPage(next);
    setPreview(null);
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
    if (view !== "review") return;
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
        (found) => setCounted({ filters, facets: found }),
        () => {},
      );
    }, 100);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [view, filters, people, year, indexVersion, reviewVersion]);

  useEffect(() => {
    getViews().then(setViews, () => {});
  }, []);

  // Remember where the person is in Review, a moment after it changes.
  const remember = useCallback(() => {
    void savePlace({
      filters,
      sort: sorts.review,
      thumbnail_size: thumbnailSize,
      first_email: reviewPlace.current,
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
    reviewPlace.current = store.place();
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
  /** If what had the focus has gone, put it on the list, so Tab goes on from there. */
  const keepFocus = () =>
    requestAnimationFrame(() => {
      if (document.activeElement === document.body)
        scroller.current?.focus({ preventScroll: true });
    });

  const mark = async (ids: string[], status: Choice) => {
    try {
      const result = await store.mark(ids, status);
      const text = markedText(status, result);
      if (result.undo == null) say(text);
      else
        setNotice({
          text,
          undo: result.undo,
          earlier: false,
          queued: status === "remove" || status === "downsize",
        });
    } catch {
      say(
        "That couldn't be saved. Check that the app is still running, then try again.",
      );
    }
    keepFocus();
  };
  /** Mark one email, if the mark can apply to it. Returns whether it can. */
  const markRow = (row: Row, status: Choice): boolean => {
    const reason = whyNot(row, status);
    if (reason) say(reason);
    else void mark([row.id], status);
    return reason === null;
  };
  const markSelected = (status: Choice) => {
    void mark([...store.selected], status);
    store.clearSelection();
    keepFocus();
  };
  const undo = async (id: number) => {
    try {
      await saveInTurn(() => undoMark(id));
      setNotice({ text: "Undone.", undo: null, earlier: false, queued: false });
      await store.relist();
    } catch (error) {
      if (error instanceof RequestFailed && error.status === 410)
        setNotice({
          text: "That can't be undone any more.",
          undo: null,
          earlier: false,
          queued: false,
        });
      else say("That couldn't be undone. Check that the app is still running.");
    }
    keepFocus();
  };

  const openPreview = (id: string, index: number) => {
    const row = store.row(id);
    if (row?.attachments[index]) setPreview({ row, index });
  };

  const shortcuts = {
    mark: (status: Choice) => {
      if (store.selected.size > 0) return markSelected(status);
      const row = store.row(store.current!);
      if (row && markRow(row, status)) store.move(1);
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
  useShortcuts(store, shortcuts, page !== "history");

  // Names to show in chips: people's and labels' names from the panels.
  const names = useMemo(() => {
    const found: Record<string, string> = {};
    for (const c of [...(facets?.people ?? []), ...(facets?.labels ?? [])])
      found[c.value] = c.label;
    return found;
  }, [facets]);
  const inHistory = page === "history";
  const inQueue = view === "queue";
  const run = state.run ?? null;
  const active = inQueue ? [] : chips(filters, names);
  const total = store.order?.length ?? null;

  // How many emails match. In Review the list may also show marked rows that no longer do, and the rest
  // of open conversations, so the count comes from the Status panel, which counts exactly those that match.
  const matching =
    !inQueue && counted?.filters === filters
      ? counted.facets.status.find((c) => c.value === filters.status)
      : null;
  const summary = inQueue
    ? "" // the banner says it
    : matching
      ? `${emails(matching.messages)}, ${size(matching.size)}`
      : total === null
        ? ""
        : `${emails(total)}, ${size(store.totalSize())}`;

  const said = (
    <Notice
      notice={notice}
      onUndo={(id) => void undo(id)}
      onViewQueue={
        inQueue
          ? null
          : () => {
              changePage("queue");
            }
      }
      onDismiss={() => {
        setNotice(null);
        keepFocus();
      }}
    />
  );

  return (
    <div className="browse">
      <Header account={account}>
        {page === "review" && (
          <SearchField
            className="search"
            aria-label="Search people, subjects and file names"
            value={search}
            onChange={setSearch}
          >
            <Input
              ref={searchBox}
              placeholder="Search people, subjects and file names"
            />
          </SearchField>
        )}
        <div className="stat">
          <span className="stat-label">Attachment storage</span>
          <span className="stat-value">
            {size(state.totals?.attachment_bytes ?? 0)}
          </span>
        </div>
        {state.review && (
          <div className="stat">
            <span className="stat-label">Progress</span>
            <span className="stat-value">
              {count(state.review.reviewed)} of{" "}
              {count(state.review.reviewed + state.review.unreviewed)} reviewed
            </span>
          </div>
        )}
        {!!state.savings?.emails && (
          <div className="stat">
            <span className="stat-label">Saved so far</span>
            <span className="stat-value">
              {size(state.savings.freed)}
              {state.savings.in_trash > 0 &&
                `, and ${size(state.savings.in_trash)} in Trash`}
            </span>
          </div>
        )}
        <Shortcuts open={help} onOpen={setHelp} />
      </Header>
      <StatusLine state={state} />
      <RunStatus
        run={run}
        brief={inQueue && cleaning}
        ended={state.run_ended ?? null}
        onHistory={() => changePage("history")}
        onFailed={() => {
          changeFilters({ ...noFilters, status: "failed" });
          reviewPlace.current = null;
          changePage("review");
        }}
      />
      <div className="workspace">
        <aside className="sidebar">
          <Navigation
            page={page}
            review={state.review ?? null}
            savings={state.savings ?? null}
            run={run?.kind === "clean" ? run : null}
            onPage={changePage}
          />
          {page === "review" && (
            <FilterPanels
              facets={facets}
              filters={filters}
              people={people}
              year={year}
              views={views}
              onFilters={changeFilters}
              onPeople={setPeople}
              onYear={setYear}
              onSaveView={(name) =>
                void saveView(name, filters).then(() =>
                  getViews().then(setViews),
                )
              }
              onRenameView={(saved, name) =>
                void renameView(saved.id, name).then(() =>
                  getViews().then(setViews),
                )
              }
              onDeleteView={(saved) =>
                void deleteView(saved.id).then(() => getViews().then(setViews))
              }
            />
          )}
        </aside>
        {inHistory && state.savings && (
          <main className="list-pane">
            <History
              account={account}
              savings={state.savings}
              busy={run !== null}
              onBack={() => changePage("review")}
            />
          </main>
        )}
        <main className="list-pane" hidden={inHistory}>
          {inQueue && <BackToReview onClick={() => changePage("review")} />}
          {store.selected.size > 0 ? (
            <SelectionBar
              count={store.selected.size}
              size={store.selectedSize()}
              onMark={markSelected}
              onClear={() => {
                store.clearSelection();
                keepFocus();
              }}
            />
          ) : (
            <div className="list-head">
              <h1>{inQueue ? "Queue" : "Emails with attachments"}</h1>
              <span className="list-summary" aria-live="polite">
                {summary}
              </span>
              <span className="list-tools">
                {!!total && (
                  <button type="button" onClick={() => store.selectAll()}>
                    Select all
                  </button>
                )}
                <label className="sort">
                  Sort
                  <select
                    value={sort}
                    onChange={(event) => {
                      const next = event.target.value as Sort;
                      setSorts({ ...sorts, [view]: next });
                      store.sortBy(next);
                      scroller.current?.scrollTo({ top: 0 });
                    }}
                  >
                    {SORTS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                </label>
                <div
                  className="switch thumbnails"
                  role="group"
                  aria-label="Thumbnail size"
                >
                  {THUMBNAILS.map((option) => (
                    <button
                      key={option.value}
                      type="button"
                      aria-pressed={thumbnailSize === option.value}
                      aria-label={option.name}
                      title={option.name}
                      onClick={() => setThumbnailSize(option.value)}
                    >
                      {option.label}
                    </button>
                  ))}
                </div>
              </span>
            </div>
          )}
          {inQueue && (!!total || run?.kind === "clean") && state.review && (
            <QueueBanner
              queue={state.review.queue}
              run={run?.kind === "clean" ? run : null}
              undoing={run?.kind === "undo"}
            />
          )}
          {active.length > 0 && (
            <div className="chips" role="group" aria-label="Active filters">
              {active.map((chip) => (
                <button
                  key={chip.key}
                  type="button"
                  className="chip"
                  aria-label={`Remove filter: ${chip.label}`}
                  onClick={() => changeFilters(chip.remove(filters))}
                >
                  {chip.label}
                  <span aria-hidden="true"> ×</span>
                </button>
              ))}
              <button
                type="button"
                className="link-button"
                onClick={() => changeFilters(noFilters)}
              >
                Clear all
              </button>
            </div>
          )}
          {total === 0 ? (
            <Empty
              view={view}
              filtered={isActive(filters)}
              onClear={() => changeFilters(noFilters)}
            />
          ) : (
            <div className="list-scroll" ref={scroller} tabIndex={-1}>
              <MessageList
                key={JSON.stringify([view, filters])}
                store={store}
                account={account}
                thumbnailSize={thumbnailSize}
                scroller={scroller}
                startAt={startAt}
                onScrolled={onScrolled}
                onOpen={openPreview}
                onMark={markRow}
              />
            </div>
          )}
        </main>
      </div>
      {!preview && said}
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
        />
      )}
    </div>
  );
}

function Empty({
  view,
  filtered,
  onClear,
}: {
  view: View;
  filtered: boolean;
  onClear: () => void;
}) {
  return (
    <div className="empty">
      {view === "queue" ? (
        <>
          <p className="big">Nothing is queued.</p>
          <p>
            Mark emails Remove attachments in Review, and they will wait here.
          </p>
        </>
      ) : filtered ? (
        <>
          <p className="big">No emails match these filters.</p>
          <button type="button" className="primary" onClick={onClear}>
            Clear all filters
          </button>
        </>
      ) : (
        <p className="big">There are no emails left to review.</p>
      )}
    </div>
  );
}
