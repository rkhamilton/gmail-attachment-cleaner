/** What the latest mark did, with Undo. It stays until the next mark or until it's dismissed. */
export interface NoticeData {
  text: string;
  undo: number | null;
  earlier: boolean; // Undo is for the mark before, because this message is about something else
  queued: boolean; // it added to the queue, so offer to go there
}

export function Notice({
  notice,
  onUndo,
  onViewQueue,
  onDismiss,
}: {
  notice: NoticeData | null;
  onUndo: (mark: number) => void;
  onViewQueue: (() => void) | null; // null when already there
  onDismiss: () => void;
}) {
  return (
    // Always in the page, so screen readers announce what appears in it.
    <div className="notice-area">
      <div role="status">
        {notice && <span className="notice">{notice.text}</span>}
      </div>
      {notice && (
        <div className="notice-actions">
          {notice.undo !== null && (
            <button type="button" onClick={() => onUndo(notice.undo!)}>
              {notice.earlier ? "Undo the last mark" : "Undo"}
            </button>
          )}
          {notice.queued && onViewQueue && (
            <button type="button" onClick={onViewQueue}>
              View queue
            </button>
          )}
          <button type="button" aria-label="Dismiss" onClick={onDismiss}>
            ×
          </button>
        </div>
      )}
    </div>
  );
}
