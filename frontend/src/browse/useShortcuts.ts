import { useEffect, useRef } from "react";
import type { Choice } from "../api/client";
import type { EmailListStore } from "./list";
import { OFFERED } from "./marks";

export const MARK_KEYS: Record<string, Choice> = Object.fromEntries(
  Object.entries({
    k: "keep",
    r: "remove",
    d: "downsize",
    u: "unreviewed",
  } as const).filter(([, mark]) => OFFERED.includes(mark)),
);

interface Actions {
  /** Mark the selection, or else the current row, then move to the next. */
  mark: (status: Choice) => void;
  preview: (id: string, attachment: number) => void;
  openInGmail: (id: string) => void;
  search: () => void;
  help: () => void;
}

/** The list's keyboard controls. They work wherever the focus is, except while typing or in a dialog. */
export function useShortcuts(
  store: EmailListStore,
  actions: Actions,
  enabled: boolean, // false where the list isn't shown
) {
  const latest = useRef(actions);
  useEffect(() => {
    latest.current = actions;
  });

  useEffect(() => {
    if (!enabled) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey) return;
      if (event.altKey || isTyping(event.target) || isDialogOpen()) return;
      if (handle(event, store, latest.current)) event.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [store, enabled]);
}

/** Returns whether the key was one of ours. */
function handle(
  event: KeyboardEvent,
  store: EmailListStore,
  actions: Actions,
): boolean {
  const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
  const status = MARK_KEYS[key];
  if (status) {
    if (event.repeat) return true; // holding a key down marks one email, not a run of them
    if (store.selected.size > 0 || store.currentInView()) actions.mark(status);
    return true;
  }
  switch (key) {
    case "ArrowDown":
    case "ArrowUp":
      store.move(key === "ArrowDown" ? 1 : -1, event.shiftKey);
      return true;
    case "ArrowRight":
    case "ArrowLeft":
      if (store.currentInView()) store.moveTile(key === "ArrowRight" ? 1 : -1);
      return true;
    case " ":
      // It presses the button the focus is on, if the person can see it.
      if (isControl(event.target)) return bringBack(event.target, store);
      if (store.currentInView()) store.toggle(store.current!);
      return true;
    case "Enter":
      if (isControl(event.target)) return bringBack(event.target, store);
      if (store.currentInView())
        actions.preview(store.current!, store.tile ?? 0);
      return true;
    case "Escape":
      store.clearSelection();
      return true;
    case "g":
      if (store.currentInView()) actions.openInGmail(store.current!);
      return true;
    case "/":
      actions.search();
      return true;
    case "?":
      actions.help();
      return true;
  }
  return false;
}

/** Bring a control's row back into view if it has been scrolled away. Returns whether it had been. */
function bringBack(control: Element, store: EmailListStore): boolean {
  const id = control.closest<HTMLElement>("article[data-id]")?.dataset.id;
  return id !== undefined && !store.bringIntoView(id);
}

export function isTyping(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    target.matches(
      "input:not([type=checkbox]), textarea, select, [contenteditable]",
    )
  );
}

function isControl(target: EventTarget | null): target is HTMLElement {
  return (
    target instanceof HTMLElement &&
    target.matches("button, a, input, [role=button], [role=menuitem]")
  );
}

function isDialogOpen(): boolean {
  return (
    document.querySelector("[role=dialog], [role=alertdialog], [role=menu]") !==
    null
  );
}
