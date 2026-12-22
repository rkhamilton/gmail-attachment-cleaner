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
import type { NamedView } from "../api/client";
import { Icon } from "../components/Icon";

/** Sets of filters the person has named, to come back to. */
export function SavedViews({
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
    <section className="panel" aria-label="Saved filters">
      <h2>Saved filters</h2>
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
                className="icon-button"
                aria-label={`More for ${view.name}`}
              >
                <Icon name="more" />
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
        <div className="panel-links">
          <button
            type="button"
            className="link small"
            onClick={() => setNaming({ view: null })}
          >
            Save these filters
          </button>
        </div>
      )}

      <NameDialog
        open={naming !== null}
        title={naming?.view ? "Rename saved filters" : "Save these filters"}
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
                <div className="dialog-actions">
                  <Button onPress={close}>Cancel</Button>
                  <Button
                    className="primary"
                    onPress={() => {
                      if (deleting) onDelete(deleting);
                      close();
                    }}
                  >
                    Delete
                  </Button>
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
      <div className="dialog-actions">
        <Button onPress={onClose}>Cancel</Button>
        <Button type="submit" className="primary" isDisabled={!name.trim()}>
          {action}
        </Button>
      </div>
    </form>
  );
}
