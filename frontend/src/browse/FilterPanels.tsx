import { type ReactNode, useState } from "react";
import { Input, TextField } from "react-aria-components";
import type { Count, Facets, Filters, NamedView, Period } from "../api/client";
import { count, size } from "../format";
import { type ListKey, choose, isActive } from "./filters";
import { STATUS_NAMES } from "./marks";
import { SavedViews } from "./SavedViews";
import { Timeline } from "./Timeline";

export interface PeopleOptions {
  by: "people" | "domains";
  find: string;
  limit: number;
}

export const PEOPLE_SHOWN = 5;

// The statuses that cleaning gives, not the person. Each has a filter of its own while there are any.
const BY_A_RUN = [
  { status: "failed", look: "pill-caution", hint: null },
  {
    status: "skipped",
    look: "",
    hint: "The app didn't change these emails, because cleaning them might have lost something, or because they changed in Gmail. Each email says why.",
  },
] as const;

/**
 * The filters beside the emails to choose from. Each value shows what choosing it would give, counting
 * the other filters.
 */
export function FilterPanels({
  facets,
  filters,
  people,
  year,
  views,
  onFilters,
  onPeople,
  onYear,
  onSaveView,
  onRenameView,
  onDeleteView,
}: {
  facets: Facets | null;
  filters: Filters;
  people: PeopleOptions;
  year: string | null;
  views: NamedView[];
  onFilters: (filters: Filters) => void;
  onPeople: (people: PeopleOptions) => void;
  onYear: (year: string | null) => void;
  onSaveView: (name: string) => void;
  onRenameView: (view: NamedView, name: string) => void;
  onDeleteView: (view: NamedView) => void;
}) {
  const pick = (key: ListKey) => (value: string) =>
    onFilters(choose(filters, key, value));
  const setStatus = (status: string) =>
    onFilters({ ...filters, status: status as Filters["status"] });
  const statuses = facets?.status ?? [];
  const [more, setMore] = useState(
    filters.status !== "unreviewed" ||
      !!filters.who?.length ||
      !!filters.labels?.length,
  );

  return (
    <aside className="sidebar" aria-label="Filters">
      {BY_A_RUN.map(({ status, look, hint }) => {
        const chosen = filters.status === status;
        const n = statuses.find((c) => c.value === status)?.messages ?? 0;
        if (n === 0 && !chosen) return null;
        return (
          <section
            key={status}
            className="panel"
            aria-label={STATUS_NAMES[status]}
          >
            <label className={chosen ? "facet chosen" : "facet"}>
              <input
                type="checkbox"
                checked={chosen}
                onChange={(event) =>
                  setStatus(event.target.checked ? status : "unreviewed")
                }
              />
              <span className="facet-label">{STATUS_NAMES[status]}</span>
              <span className={`pill ${look}`}>{count(n)}</span>
            </label>
            {chosen && hint && <p className="panel-hint">{hint}</p>}
          </section>
        );
      })}
      {(!!facets?.repeated.messages || filters.repeated) && (
        <section className="panel" aria-label="Repeated files">
          <FacetList
            values={facets ? [facets.repeated] : []}
            chosen={filters.repeated ? ["repeated"] : []}
            onPick={() =>
              onFilters({ ...filters, repeated: !filters.repeated })
            }
          />
          {filters.repeated && (
            <p className="panel-hint">
              Every file in these emails has the same name and size as one in an
              earlier email in the same conversation, which is not listed here.
              Before removing the files, the app checks that the earlier email
              still has them.
            </p>
          )}
        </section>
      )}
      <PeoplePanel
        facets={facets}
        chosen={filters.people ?? []}
        options={people}
        onOptions={onPeople}
        onPick={pick("people")}
      />
      <Panel title="Type of file">
        <FacetList
          values={facets?.kinds ?? []}
          chosen={filters.kinds ?? []}
          onPick={pick("kinds")}
        />
      </Panel>
      <Timeline
        years={facets?.years ?? []}
        months={facets?.months ?? []}
        year={year}
        period={filters.period ?? null}
        onChoose={(period: Period | null, zoom: string | null) => {
          onFilters({ ...filters, period });
          onYear(zoom);
        }}
        onAllYears={() => onYear(null)}
      />
      <Panel title="Size of email">
        <FacetList
          values={facets?.sizes ?? []}
          chosen={filters.sizes ?? []}
          onPick={pick("sizes")}
        />
      </Panel>
      <details
        className="more-filters"
        open={more}
        onToggle={(event) => setMore(event.currentTarget.open)}
      >
        <summary>More filters</summary>
        <Panel title="Sent or received">
          <FacetList
            values={facets?.who ?? []}
            chosen={filters.who ?? []}
            onPick={pick("who")}
          />
        </Panel>
        <Panel title="Your decision">
          <FacetList
            values={statuses.filter(
              (c) => !BY_A_RUN.some(({ status }) => status === c.value),
            )}
            chosen={[filters.status ?? "unreviewed"]}
            one
            onPick={setStatus}
          />
        </Panel>
        <Panel title="Gmail labels">
          <FacetList
            values={(facets?.labels ?? []).filter(
              (c) => c.messages > 0 || filters.labels?.includes(c.value),
            )}
            chosen={filters.labels ?? []}
            onPick={pick("labels")}
          />
        </Panel>
        <SavedViews
          views={views}
          canSave={isActive(filters)}
          onApply={(view) => onFilters(view.filters)}
          onSave={onSaveView}
          onRename={onRenameView}
          onDelete={onDeleteView}
        />
      </details>
    </aside>
  );
}

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="panel" aria-label={title}>
      <h2>{title}</h2>
      {children}
    </section>
  );
}

function FacetList({
  values,
  chosen,
  one = false,
  onPick,
}: {
  values: Count[];
  chosen: string[];
  one?: boolean; // choosing one takes the place of another
  onPick: (value: string) => void;
}) {
  return (
    <ul className="facets">
      {values.map((value) => {
        const on = chosen.includes(value.value);
        const none = value.messages === 0;
        return (
          <li key={value.value}>
            <label
              className={["facet", on && "chosen", none && "no-emails"]
                .filter(Boolean)
                .join(" ")}
              title={value.label === value.value ? undefined : value.value}
            >
              <input
                type={one ? "radio" : "checkbox"}
                checked={on}
                aria-label={`${value.label}, ${count(value.messages)} ${value.messages === 1 ? "email" : "emails"}, ${size(value.size)}`}
                onChange={() => onPick(value.value)}
              />
              <span className="facet-label">{value.label}</span>
              {none ? (
                <span className="facet-size">None</span>
              ) : (
                <>
                  <span className="facet-count">{count(value.messages)}</span>
                  <span className="facet-size">{size(value.size)}</span>
                </>
              )}
            </label>
          </li>
        );
      })}
    </ul>
  );
}

function PeoplePanel({
  facets,
  chosen,
  options,
  onOptions,
  onPick,
}: {
  facets: Facets | null;
  chosen: string[];
  options: PeopleOptions;
  onOptions: (options: PeopleOptions) => void;
  onPick: (value: string) => void;
}) {
  const sentTo = facets?.sent_to ?? false;
  const find = sentTo ? "Find a recipient" : "Find a sender";
  return (
    <section className="panel" aria-labelledby="panel-people">
      <div className="panel-head">
        <h2 id="panel-people">{sentTo ? "Sent to" : "Sender"}</h2>
        <div className="switch" role="group" aria-label="Group by">
          {(["people", "domains"] as const).map((by) => (
            <button
              key={by}
              type="button"
              aria-pressed={options.by === by}
              onClick={() => onOptions({ ...options, by, limit: PEOPLE_SHOWN })}
            >
              {by === "people" ? "People" : "Companies"}
            </button>
          ))}
        </div>
      </div>
      <TextField
        className="find"
        aria-label={find}
        value={options.find}
        onChange={(find) =>
          onOptions({ ...options, find, limit: PEOPLE_SHOWN })
        }
      >
        <Input placeholder={find} />
      </TextField>
      <FacetList
        values={facets?.people ?? []}
        chosen={chosen.map((person) => person.toLowerCase())}
        onPick={(value) =>
          onPick(chosen.find((c) => c.toLowerCase() === value) ?? value)
        }
      />
      {facets?.people.length === 0 && <p className="panel-hint">No matches.</p>}
      <div className="panel-links">
        {facets?.more_people && (
          <button
            type="button"
            className="link small"
            onClick={() => onOptions({ ...options, limit: options.limit + 40 })}
          >
            Show more
          </button>
        )}
        {options.limit > PEOPLE_SHOWN && (
          <button
            type="button"
            className="link small"
            onClick={() => onOptions({ ...options, limit: PEOPLE_SHOWN })}
          >
            Show fewer
          </button>
        )}
      </div>
    </section>
  );
}
