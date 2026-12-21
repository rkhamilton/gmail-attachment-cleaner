import { useState } from "react";
import {
  Button,
  Dialog,
  Heading,
  Input,
  Label,
  Menu,
  MenuItem,
  MenuTrigger,
  Modal,
  ModalOverlay,
  Popover,
  TextField,
} from "react-aria-components";
import type { Count, Facets, Filters, NamedView, Period } from "../api/client";
import { count, size } from "../format";
import { type ListKey, choose, isActive } from "./filters";
import { Timeline } from "./Timeline";

export interface PeopleOptions {
  by: "people" | "domains";
  find: string;
  limit: number;
}

export const PEOPLE_SHOWN = 10;

/** The filter panels, for Review only. Each value shows what choosing it would give, counting the other filters. */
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
  const pick = (key: ListKey) => (value: string, several: boolean) =>
    onFilters(choose(filters, key, value, several));

  return (
    <section className="filters" aria-label="Filters">
      <p className="panel-hint">Ctrl or ⌘-click to choose more than one.</p>
      <FacetList
        title="Status"
        values={facets?.status ?? []}
        chosen={[filters.status]}
        onPick={(status) =>
          onFilters({ ...filters, status: status as Filters["status"] })
        }
      />
      <FacetList
        title="Who sent it"
        values={facets?.who ?? []}
        chosen={filters.who ?? []}
        onPick={pick("who")}
      />
      <PeoplePanel
        facets={facets}
        chosen={filters.people ?? []}
        options={people}
        onOptions={onPeople}
        onPick={pick("people")}
      />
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
      <FacetList
        title="File type"
        values={facets?.kinds ?? []}
        chosen={filters.kinds ?? []}
        onPick={pick("kinds")}
      />
      <FacetList
        title="Size"
        values={facets?.sizes ?? []}
        chosen={filters.sizes ?? []}
        onPick={pick("sizes")}
      />
      <FacetList
        title="Labels"
        values={(facets?.labels ?? []).filter(
          (c) => c.messages > 0 || filters.labels?.includes(c.value),
        )}
        chosen={filters.labels ?? []}
        onPick={pick("labels")}
      />
      <SavedViews
        views={views}
        canSave={isActive(filters)}
        onApply={(view) => onFilters(view.filters)}
        onSave={onSaveView}
        onRename={onRenameView}
        onDelete={onDeleteView}
      />
    </section>
  );
}

function FacetList({
  title,
  values,
  chosen,
  onPick,
}: {
  title: string;
  values: Count[];
  chosen: string[];
  onPick: (value: string, several: boolean) => void;
}) {
  const id = `panel-${title.replace(/\W+/g, "-").toLowerCase()}`;
  return (
    <section className="panel" aria-labelledby={id}>
      <h2 id={id}>{title}</h2>
      <ul className="facets">
        {values.map((value) => (
          <li key={value.value}>
            <FacetButton
              value={value}
              chosen={chosen.includes(value.value)}
              onPick={onPick}
            />
          </li>
        ))}
      </ul>
    </section>
  );
}

function FacetButton({
  value,
  chosen,
  onPick,
}: {
  value: Count;
  chosen: boolean;
  onPick: (value: string, several: boolean) => void;
}) {
  return (
    <button
      type="button"
      className={value.messages === 0 && !chosen ? "facet no-emails" : "facet"}
      aria-pressed={chosen}
      title={value.label === value.value ? undefined : value.value}
      onClick={(event) => onPick(value.value, event.metaKey || event.ctrlKey)}
    >
      <span className="facet-label">{value.label}</span>
      <span
        className="facet-count"
        aria-label={`${count(value.messages)} ${value.messages === 1 ? "email" : "emails"}`}
      >
        {count(value.messages)}
      </span>
      <span className="facet-size">{size(value.size)}</span>
    </button>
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
  onPick: (value: string, several: boolean) => void;
}) {
  const sentTo = facets?.sent_to ?? false;
  const title = sentTo ? "Sent to" : "Senders";
  return (
    <section className="panel" aria-labelledby="panel-people">
      <div className="panel-head">
        <h2 id="panel-people">{title}</h2>
        <div className="switch" role="group" aria-label="Group by">
          {(["people", "domains"] as const).map((by) => (
            <button
              key={by}
              type="button"
              aria-pressed={options.by === by}
              onClick={() => onOptions({ ...options, by, limit: PEOPLE_SHOWN })}
            >
              {by === "people" ? "People" : "Domains"}
            </button>
          ))}
        </div>
      </div>
      <TextField
        className="find"
        aria-label={sentTo ? "Find a recipient" : "Find a sender"}
        value={options.find}
        onChange={(find) =>
          onOptions({ ...options, find, limit: PEOPLE_SHOWN })
        }
      >
        <Input placeholder={sentTo ? "Find a recipient" : "Find a sender"} />
      </TextField>
      <ul className="facets">
        {(facets?.people ?? []).map((value) => (
          <li key={value.value}>
            <FacetButton
              value={value}
              chosen={chosen.includes(value.value)}
              onPick={onPick}
            />
          </li>
        ))}
      </ul>
      {facets?.people.length === 0 && (
        <p className="panel-hint">No one matches.</p>
      )}
      {facets?.more_people && (
        <button
          type="button"
          className="link-button small"
          onClick={() => onOptions({ ...options, limit: options.limit + 40 })}
        >
          Show more
        </button>
      )}
    </section>
  );
}

function SavedViews({
  views,
  canSave,
  onApply,
  onSave,
  onRename,
  onDelete,
}: {
  views: NamedView[];
  canSave: boolean;
  onApply: (view: NamedView) => void;
  onSave: (name: string) => void;
  onRename: (view: NamedView, name: string) => void;
  onDelete: (view: NamedView) => void;
}) {
  const [naming, setNaming] = useState<{ view: NamedView | null } | null>(null);
  const [deleting, setDeleting] = useState<NamedView | null>(null);

  return (
    <section className="panel" aria-labelledby="panel-views">
      <h2 id="panel-views">Saved views</h2>
      <ul className="facets">
        {views.map((view) => (
          <li key={view.id} className="view">
            <button
              type="button"
              className="facet"
              onClick={() => onApply(view)}
            >
              <span className="facet-label">{view.name}</span>
            </button>
            <MenuTrigger>
              <Button
                className="view-menu"
                aria-label={`More for ${view.name}`}
              >
                ⋯
              </Button>
              <Popover>
                <Menu
                  onAction={(key) =>
                    key === "rename" ? setNaming({ view }) : setDeleting(view)
                  }
                >
                  <MenuItem id="rename">Rename</MenuItem>
                  <MenuItem id="delete">Delete</MenuItem>
                </Menu>
              </Popover>
            </MenuTrigger>
          </li>
        ))}
      </ul>
      {views.length === 0 && !canSave && (
        <p className="panel-hint">
          Choose some filters, then save them here to come back to.
        </p>
      )}
      {canSave && (
        <button
          type="button"
          className="link-button small"
          onClick={() => setNaming({ view: null })}
        >
          + Save current filters
        </button>
      )}

      <NameDialog
        open={naming !== null}
        title={naming?.view ? "Rename this view" : "Save these filters"}
        initial={naming?.view?.name ?? ""}
        action={naming?.view ? "Rename" : "Save"}
        onClose={() => setNaming(null)}
        onDone={(name) => {
          if (naming?.view) onRename(naming.view, name);
          else onSave(name);
          setNaming(null);
        }}
      />

      <ModalOverlay
        isOpen={deleting !== null}
        onOpenChange={(open) => !open && setDeleting(null)}
        isDismissable
      >
        <Modal>
          <Dialog role="alertdialog">
            {({ close }) => (
              <>
                <Heading slot="title">Delete “{deleting?.name}”?</Heading>
                <p>Only the saved filters are deleted. No emails change.</p>
                <div className="actions">
                  <Button
                    className="primary"
                    onPress={() => {
                      if (deleting) onDelete(deleting);
                      close();
                    }}
                  >
                    Delete
                  </Button>
                  <Button onPress={close}>Cancel</Button>
                </div>
              </>
            )}
          </Dialog>
        </Modal>
      </ModalOverlay>
    </section>
  );
}

function NameDialog({
  open,
  title,
  initial,
  action,
  onClose,
  onDone,
}: {
  open: boolean;
  title: string;
  initial: string;
  action: string;
  onClose: () => void;
  onDone: (name: string) => void;
}) {
  return (
    <ModalOverlay
      isOpen={open}
      onOpenChange={(isOpen) => !isOpen && onClose()}
      isDismissable
    >
      <Modal>
        <Dialog>
          {open && (
            <NameForm
              key={initial}
              title={title}
              initial={initial}
              action={action}
              onClose={onClose}
              onDone={onDone}
            />
          )}
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

function NameForm({
  title,
  initial,
  action,
  onClose,
  onDone,
}: {
  title: string;
  initial: string;
  action: string;
  onClose: () => void;
  onDone: (name: string) => void;
}) {
  const [name, setName] = useState(initial);
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (name.trim()) onDone(name.trim());
      }}
    >
      <Heading slot="title">{title}</Heading>
      <TextField className="field" value={name} onChange={setName} autoFocus>
        <Label>Name</Label>
        <Input placeholder="For example, Big videos before 2020" />
      </TextField>
      <div className="actions">
        <Button type="submit" className="primary" isDisabled={!name.trim()}>
          {action}
        </Button>
        <Button onPress={onClose}>Cancel</Button>
      </div>
    </form>
  );
}
