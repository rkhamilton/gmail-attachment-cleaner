import { useEffect, useRef, useState } from "react";
import { type AppState, chooseLimits } from "../api/client";
import { day } from "../format";
import { limitsAt, upTo } from "./runs";

const LEAST = 10;
const MOST = 100;
const HIGH = 80; // percent, above which it warns

/** How much of Google's daily limits cleaning may use, by slider or by number. Saved when the slider is let
 * go, or the number is finished. */
export function DailyLimit({ state }: { state: AppState }) {
  const percent = state.limits?.percent ?? null;
  const [draft, setDraft] = useState<string | null>(null); // while it's being changed
  const [failed, setFailed] = useState(false);
  const [saved, setSaved] = useState(percent);
  if (saved !== percent) {
    setSaved(percent);
    setDraft(null);
  }

  // The browser's own `change` event, because React's comes at every step of the slider.
  const area = useRef<HTMLFieldSetElement>(null);
  useEffect(() => {
    const element = area.current;
    const save = (event: Event) => {
      const typed = Math.round(
        (event.target as HTMLInputElement).valueAsNumber,
      );
      const chosen = Math.min(MOST, Math.max(LEAST, typed));
      if (Number.isNaN(chosen) || chosen === percent) {
        setDraft(null);
        return;
      }
      setDraft(String(chosen));
      setFailed(false);
      chooseLimits(chosen).catch(() => {
        setDraft(null);
        setFailed(true);
      });
    };
    element?.addEventListener("change", save);
    return () => element?.removeEventListener("change", save);
  }, [percent]);

  if (percent === null) return null;
  const typed = Number(draft ?? percent);
  const shown = typed >= LEAST && typed <= MOST ? typed : percent;
  return (
    <fieldset className="option daily-limit" ref={area}>
      <legend>Daily transfer limit</legend>
      <div className="option-choices">
        <input
          type="range"
          aria-label="Percent of Google's daily limits"
          min={LEAST}
          max={MOST}
          step={5}
          value={shown}
          onChange={(event) => setDraft(event.target.value)}
        />
        <label>
          <input
            type="number"
            aria-label="Percent of Google's daily limits, as a number"
            min={LEAST}
            max={MOST}
            value={draft ?? percent}
            onChange={(event) => setDraft(event.target.value)}
          />
          % of Google's limits
        </label>
      </div>
      {/* Together, because the browser stops dragging the slider if the fieldset itself gains an element. */}
      <div>
        <p className="small">The app {upTo(limitsAt(shown))} a day.</p>
        {shown > HIGH && (
          <p className="small caution-text">
            This leaves little room for other apps and services connected to
            your Gmail account. Google can lock an account for up to a day if it
            goes over the limits, and it doesn't publish them for personal
            accounts. These are its limits for business accounts.
          </p>
        )}
      </div>
      {state.slowed_at && (
        <p className="caution-text">
          Google asked the app to slow down on {day(state.slowed_at)}. Consider
          choosing a lower limit.
        </p>
      )}
      {failed && (
        <p className="problem" role="alert">
          The setting couldn't be changed. Check that the app is still running,
          then try again.
        </p>
      )}
    </fieldset>
  );
}
