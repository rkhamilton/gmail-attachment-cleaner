import type { Queue } from "../api/client";
import { count } from "../format";
import { emails, toFree } from "./marks";

/** The whole queue in one line: exactly the work that Run queue will do. */
export function QueueBanner({ queue }: { queue: Queue }) {
  return (
    <section className="queue-banner" aria-label="The queue">
      <div className="queue-banner-text">
        <p className="queue-banner-title">
          {emails(queue.remove + queue.downsize)}, {toFree(queue)}
        </p>
        <p>
          Nothing changes in Gmail until you run the queue. Mark an email Keep
          or Unreviewed to take it out.
        </p>
      </div>
      <dl>
        <div>
          <dt>Remove attachments</dt>
          <dd>{count(queue.remove)}</dd>
        </div>
        <div>
          <dt>Downsize</dt>
          <dd>{count(queue.downsize)}</dd>
        </div>
      </dl>
      {/* Running the queue is stage 4. */}
      <button type="button" className="primary" disabled>
        Run queue (coming soon)
      </button>
    </section>
  );
}
