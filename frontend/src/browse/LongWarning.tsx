import type { Limits } from "../api/client";
import { Icon } from "../components/Icon";
import { type Time, isLong, takes, upTo } from "./runs";

/** A warning about anything expected to take more than an hour. Nothing for the rest. */
export function LongWarning({
  what,
  time,
  limits,
}: {
  what: string;
  time: Time;
  limits?: Limits | null; // for what may take days
}) {
  if (!isLong(time)) return null;
  return (
    <p className="long-warning">
      <Icon name="warning" size={20} />
      <span>
        <strong>
          {what} will take {takes(time)}.
        </strong>{" "}
        {time.days > 1
          ? `${limits ? `To stay within Google's limits, the app ${upTo(limits)} a day. ` : ""}It resumes automatically each day if the app is open and the computer is awake.`
          : "Keep the app open and the computer awake until it finishes."}
      </span>
    </p>
  );
}
