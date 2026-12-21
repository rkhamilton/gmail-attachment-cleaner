import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Input, SearchField } from "react-aria-components";
import {
  type AppState,
  type Facets,
  type Filters,
  type NamedView,
  type Place,
  type Row,
  type Sort,
  type ThumbnailSize,
  deleteView,
  getFacets,
  getPlace,
  getViews,
  renameView,
  savePlace,
  saveView,
} from "../api/client";
import { Header } from "../components/Header";
import { count, size } from "../format";
import { chips, noFilters, sentTo } from "./filters";
import { MessageList } from "./MessageList";
import { Preview } from "./Preview";
import { PEOPLE_SHOWN, type PeopleOptions, Sidebar } from "./Sidebar";
import { StatusLine } from "./StatusLine";
import { useRows } from "./useRows";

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

/** The main screen: the message list, the filters that narrow it, and the preview. */
export function Browse({ state }: { state: AppState }) {
  const [place, setPlace] = useState<Place | null>(null);

  // Where the person was last time, before showing anything.
  useEffect(() => {
    getPlace().then(setPlace, () =>
      setPlace({
        filters: noFilters,
        sort: "biggest",
        thumbnail_size: "medium",
        first_row: 0,
        year: null,
      }),
    );
  }, []);

  if (place === null) return null;
  return <Browsing state={state} saved={place} />;
}

function Browsing({ state, saved }: { state: AppState; saved: Place }) {
  const account = state.account ?? "";
  const [filters, setFilters] = useState<Filters>({
    ...noFilters,
    ...saved.filters,
  });
  const [sort, setSort] = useState<Sort>(saved.sort ?? "biggest");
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
  const [facets, setFacets] = useState<Facets | null>(null);
  const [views, setViews] = useState<NamedView[]>([]);
  const [preview, setPreview] = useState<{ row: Row; index: number } | null>(
    null,
  );
  // Where a list starts when shown: last time's place at first, the top after a change.
  const [startRow, setStartRow] = useState(saved.first_row ?? 0);
  const firstRow = useRef(startRow); // the first row on screen now
  const scroller = useRef<HTMLElement>(null);

  // The list changes when a scan finds or drops emails.
  const indexVersion = `${state.totals?.messages}:${state.totals?.last_checked}`;
  const rows = useRows(filters, sort, indexVersion);

  const changeFilters = useCallback(
    (next: Filters) => {
      // People chosen with only "Me" chosen are recipients; otherwise senders. A switch clears them.
      if (sentTo(next) !== sentTo(filters)) next = { ...next, people: [] };
      setFilters(next);
      setSearch(next.search ?? "");
      if (!next.period) setYear(null);
      firstRow.current = 0;
      setStartRow(0);
      scroller.current?.scrollTo({ top: 0 });
    },
    [filters],
  );

  // The search box filters as the person types, after a short pause.
  useEffect(() => {
    if (search === (filters.search ?? "")) return;
    const timer = setTimeout(() => changeFilters({ ...filters, search }), 250);
    return () => clearTimeout(timer);
  }, [search, filters, changeFilters]);

  // What each filter value would give, counting the other filters.
  useEffect(() => {
    const controller = new AbortController();
    getFacets(
      {
        filters,
        people_by: people.by,
        people_find: people.find,
        people_limit: people.limit,
        year,
      },
      controller.signal,
    ).then(setFacets, () => {});
    return () => controller.abort();
  }, [filters, people, year, indexVersion]);

  useEffect(() => {
    getViews().then(setViews, () => {});
  }, []);

  // Remember where the person is, a moment after it changes.
  const remember = useCallback(() => {
    void savePlace({
      filters,
      sort,
      thumbnail_size: thumbnailSize,
      first_row: firstRow.current,
      year,
    }).catch(() => {});
  }, [filters, sort, thumbnailSize, year]);
  const rememberSoon = useRef<ReturnType<typeof setTimeout> | null>(null);
  const scheduleRemember = useCallback(() => {
    if (rememberSoon.current) clearTimeout(rememberSoon.current);
    rememberSoon.current = setTimeout(remember, 500);
  }, [remember]);
  useEffect(scheduleRemember, [scheduleRemember]);
  const onFirstRow = useCallback(
    (index: number) => {
      if (firstRow.current === index) return;
      firstRow.current = index;
      scheduleRemember();
    },
    [scheduleRemember],
  );

  // Names to show in chips: people's and labels' names from the panels.
  const names = useMemo(() => {
    const found: Record<string, string> = {};
    for (const c of [...(facets?.people ?? []), ...(facets?.labels ?? [])])
      found[c.value] = c.label;
    return found;
  }, [facets]);
  const active = chips(filters, names);

  return (
    <div className="browse">
      <Header account={account}>
        <SearchField
          className="search"
          aria-label="Search people, subjects and file names"
          value={search}
          onChange={setSearch}
        >
          <Input placeholder="Search people, subjects and file names" />
        </SearchField>
        <div className="stat">
          <span className="stat-label">Attachment storage</span>
          <span className="stat-value">
            {size(state.totals?.attachment_bytes ?? 0)}
          </span>
        </div>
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
      </Header>
      <StatusLine state={state} />
      <div className="workspace">
        <Sidebar
          facets={facets}
          filters={filters}
          people={people}
          year={year}
          views={views}
          onFilters={changeFilters}
          onPeople={setPeople}
          onYear={setYear}
          onSaveView={(name) =>
            void saveView(name, filters).then(() => getViews().then(setViews))
          }
          onRenameView={(view, name) =>
            void renameView(view.id, name).then(() => getViews().then(setViews))
          }
          onDeleteView={(view) =>
            void deleteView(view.id).then(() => getViews().then(setViews))
          }
        />
        <main className="list-pane" ref={scroller} tabIndex={-1}>
          <div className="list-head">
            <h1>Emails with attachments</h1>
            <span className="list-summary" aria-live="polite">
              {rows.total === null
                ? ""
                : `${count(rows.total)} ${rows.total === 1 ? "email" : "emails"}, ${size(rows.totalSize)}`}
            </span>
            <label className="sort">
              Sort
              <select
                value={sort}
                onChange={(event) => {
                  setSort(event.target.value as Sort);
                  firstRow.current = 0;
                  setStartRow(0);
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
          </div>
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
          {rows.total === 0 ? (
            <div className="empty">
              <p className="big">No emails match these filters.</p>
              {active.length > 0 && (
                <button
                  type="button"
                  className="primary"
                  onClick={() => changeFilters(noFilters)}
                >
                  Clear all filters
                </button>
              )}
            </div>
          ) : (
            <MessageList
              key={JSON.stringify([filters, sort])}
              rows={rows}
              filters={filters}
              sort={sort}
              account={account}
              thumbnailSize={thumbnailSize}
              scroller={scroller}
              firstRow={startRow}
              onFirstRow={onFirstRow}
              onOpen={(row, index) => setPreview({ row, index })}
            />
          )}
        </main>
      </div>
      {preview && (
        <Preview
          row={preview.row}
          index={preview.index}
          account={account}
          onIndex={(index) => setPreview({ ...preview, index })}
          onClose={() => setPreview(null)}
        />
      )}
    </div>
  );
}
