import { Icon } from "../components/Icon";
import { type Time, isLong, takes } from "./runs";

/** A warning about anything expected to take more than an hour. Nothing for the rest. */
export function LongWarning({ what, time }: { what: string; time: Time }) {
  if (!isLong(time)) return null;
  return (
    <p className="long-warning">
      <Icon name="warning" size={20} />
      <span>
        <strong>
          {what} will take {takes(time)}.
        </strong>{" "}
        {time.days > 1
          ? "To stay within Google's limits, the app downloads up to 1.5 GB and uploads up to 250 MB a day. It resumes automatically each day if the app is open and the computer is awake."
          : "Keep the app open and the computer awake until it finishes."}
      </span>
    </p>
  );
}
