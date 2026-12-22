import { Fragment } from "react";
import { Icon } from "../components/Icon";
import { count } from "../format";

export type Page = "choose" | "ready" | "cleaned";

const STEPS: { page: Page; name: string }[] = [
  { page: "choose", name: "Choose emails" },
  { page: "ready", name: "Ready to clean" },
  { page: "cleaned", name: "Cleaned" },
];

/** The app's only navigation: the job from start to finish. */
export function Steps({
  page,
  ready,
  onPage,
}: {
  page: Page;
  ready: number; // emails waiting for the next clean
  onPage: (page: Page) => void;
}) {
  return (
    <nav className="steps" aria-label="Steps">
      {STEPS.map((step, index) => (
        <Fragment key={step.page}>
          {index > 0 && <Icon name="right" size={16} />}
          <button
            type="button"
            className="step"
            aria-current={page === step.page ? "page" : undefined}
            onClick={() => onPage(step.page)}
          >
            <span className="step-number" aria-hidden="true">
              {index + 1}
            </span>
            {step.name}
            {step.page === "ready" && ready > 0 && (
              <span className="pill pill-count">{count(ready)}</span>
            )}
          </button>
        </Fragment>
      ))}
    </nav>
  );
}
