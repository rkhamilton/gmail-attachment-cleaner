import { useEffect, useRef } from "react";
import { Icon } from "../components/Icon";

/** What the latest mark did, with Undo. It leaves by itself, unless the person is using it. */
export interface NoticeData {
  text: string;
  undo: number | null;
  earlier: boolean; // Undo is for the mark before, because this message is about something else
  queued: boolean; // it added to Ready to clean, so offer to go there
}

const SHOWN_FOR = 10_000; // ms

export function Notice({
  notice,
  onUndo,
  onReady,
  onDismiss,
}: {
  notice: NoticeData | null;
  onUndo: (mark: number) => void;
  onReady: (() => void) | null; // null when already there
  onDismiss: () => void;
}) {
  const area = useRef<HTMLDivElement>(null);
  const dismiss = useRef(onDismiss);
  useEffect(() => {
    dismiss.current = onDismiss;
  });
  useEffect(() => {
    if (!notice) return;
    const inUse = () =>
      area.current?.matches(":hover") ||
      area.current?.contains(document.activeElement);
    let timer = setTimeout(function leave() {
      if (inUse()) timer = setTimeout(leave, 2000);
      else dismiss.current();
    }, SHOWN_FOR);
    return () => clearTimeout(timer);
  }, [notice]);

  return (
    // Always in the page, so screen readers announce what appears in it.
    <div className="notice-area" ref={area}>
      <div role="status">
        {notice && <span className="notice">{notice.text}</span>}
      </div>
      {notice && (
        <div className="notice-actions">
          {notice.undo !== null && (
            <button type="button" onClick={() => onUndo(notice.undo!)}>
              {notice.earlier ? "Undo the last choice" : "Undo"}
            </button>
          )}
          {notice.queued && onReady && (
            <button type="button" onClick={onReady}>
              View
            </button>
          )}
          <button type="button" aria-label="Dismiss" onClick={onDismiss}>
            <Icon name="close" size={16} />
          </button>
        </div>
      )}
    </div>
  );
}
