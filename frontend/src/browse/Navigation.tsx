import type { Review, Savings, View } from "../api/client";
import { count, size } from "../format";
import { toFree } from "./marks";

export type Page = View | "history";

/** The app's only navigation: Review, the Queue card, which stands out when it has emails, and History. */
export function Navigation({
  page,
  review,
  savings,
  onPage,
}: {
  page: Page;
  review: Review | null;
  savings: Savings | null;
  onPage: (page: Page) => void;
}) {
  const queue = review?.queue ?? { remove: 0, downsize: 0, frees: 0 };
  const queued = queue.remove + queue.downsize;
  return (
    <nav aria-label="Main" className="navigation">
      <button
        type="button"
        className="nav-review"
        aria-current={page === "review" ? "page" : undefined}
        onClick={() => onPage("review")}
      >
        <span>Review</span>
        {review && (
          <span className="nav-count">{count(review.unreviewed)} left</span>
        )}
      </button>
      <button
        type="button"
        className={queued ? "nav-queue full" : "nav-queue"}
        aria-current={page === "queue" ? "page" : undefined}
        onClick={() => onPage("queue")}
      >
        <span className="nav-queue-top">
          <span>Queue</span>
          <span className="nav-queue-count">{count(queued)}</span>
        </span>
        <span className="nav-queue-line">
          {queued ? capitalize(toFree(queue)) : "Nothing queued yet"}
        </span>
        {queued > 0 && page !== "queue" && (
          <span className="nav-queue-line">Review and run →</span>
        )}
      </button>
      <button
        type="button"
        className="nav-review"
        aria-current={page === "history" ? "page" : undefined}
        onClick={() => onPage("history")}
      >
        <span>History</span>
        {!!savings?.emails && (
          <span className="nav-count">
            {size(savings.freed + savings.in_trash)} cleaned
          </span>
        )}
      </button>
    </nav>
  );
}

/** At the top of the Queue and History, because those pages take the filters' place. */
export function BackToReview({ onClick }: { onClick: () => void }) {
  return (
    <button type="button" className="back" onClick={onClick}>
      ← Back to Review
    </button>
  );
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}
