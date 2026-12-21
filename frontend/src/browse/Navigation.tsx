import type { Review, View } from "../api/client";
import { count } from "../format";
import { toFree } from "./marks";

/** The app's only navigation: Review, and the Queue card, which stands out when it has emails. */
export function Navigation({
  view,
  review,
  onView,
}: {
  view: View;
  review: Review | null;
  onView: (view: View) => void;
}) {
  const queue = review?.queue ?? { remove: 0, downsize: 0, frees: 0 };
  const queued = queue.remove + queue.downsize;
  return (
    <nav aria-label="Main" className="navigation">
      <button
        type="button"
        className="nav-review"
        aria-current={view === "review" ? "page" : undefined}
        onClick={() => onView("review")}
      >
        <span>Review</span>
        {review && (
          <span className="nav-count">{count(review.unreviewed)} left</span>
        )}
      </button>
      <button
        type="button"
        className={queued ? "nav-queue full" : "nav-queue"}
        aria-current={view === "queue" ? "page" : undefined}
        onClick={() => onView("queue")}
      >
        <span className="nav-queue-top">
          <span>Queue</span>
          <span className="nav-queue-count">{count(queued)}</span>
        </span>
        <span className="nav-queue-line">
          {queued ? capitalize(toFree(queue)) : "Nothing queued yet"}
        </span>
        {queued > 0 && view !== "queue" && (
          <span className="nav-queue-line">Review and run →</span>
        )}
      </button>
    </nav>
  );
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}
