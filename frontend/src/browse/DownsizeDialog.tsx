import { useEffect, useState } from "react";
import {
  Button,
  Dialog,
  Heading,
  Modal,
  ModalOverlay,
} from "react-aria-components";
import {
  type DownsizeSettings,
  type Estimate,
  estimateDownsize,
} from "../api/client";
import { count, size } from "../format";
import { emails } from "./marks";

const MEGAPIXELS = [1, 2, 4] as const;
const QUALITIES = [60, 70, 80, 90];

/** How small the pictures in some emails become. Enter accepts, so by keyboard it is D, then Enter. */
export function DownsizeDialog({
  ids,
  initial,
  onDone,
  onClose,
}: {
  ids: string[];
  initial: DownsizeSettings;
  onDone: (settings: DownsizeSettings) => void;
  onClose: () => void;
}) {
  const [settings, setSettings] = useState(initial);
  const [estimate, setEstimate] = useState<Estimate | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    // Without it, the dialog only says less.
    estimateDownsize(ids, settings, controller.signal).then(
      setEstimate,
      () => {},
    );
    return () => controller.abort();
  }, [ids, settings]);

  const n = estimate?.emails ?? ids.length;
  const others = ids.length - n;
  return (
    <ModalOverlay
      isOpen
      onOpenChange={(open) => !open && onClose()}
      isDismissable
    >
      <Modal>
        <Dialog>
          {n === 0 ? (
            <>
              <Heading slot="title">Nothing to downsize</Heading>
              <p>These emails have no large photos to make smaller.</p>
              <div className="dialog-actions">
                <Button className="primary" onPress={onClose} autoFocus>
                  Close
                </Button>
              </div>
            </>
          ) : (
            <form
              onSubmit={(event) => {
                event.preventDefault();
                onDone(settings);
              }}
            >
              <Heading slot="title">Downsize {emails(n)}</Heading>
              <PictureSize settings={settings} onChange={setSettings} />
              <p aria-live="polite">
                {estimate && <Result estimate={estimate} />}
              </p>
              <p className="small">
                Photos look the same on a phone or laptop, with less detail if
                you zoom in or print. Ones that are small already stay as they
                are, and ones with a short video inside become still photos.
                {others > 0 &&
                  ` The other ${others === 1 ? "email" : emails(others)} you selected can't be made smaller, and ${others === 1 ? "stays as it is" : "stay as they are"}.`}
              </p>
              <div className="dialog-actions">
                <Button onPress={onClose}>Cancel</Button>
                <Button type="submit" className="primary" autoFocus>
                  Downsize
                </Button>
              </div>
            </form>
          )}
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

function Result({ estimate }: { estimate: Estimate }) {
  if (estimate.frees === 0)
    return <>These photos are about this small already, so nothing is freed.</>;
  return (
    <>
      Each photo becomes about {size(estimate.photo_size)}. Cleaning{" "}
      {estimate.emails === 1 ? "this email" : `these ${count(estimate.emails)}`}{" "}
      frees <strong>about {size(estimate.frees)}</strong>.
    </>
  );
}

function PictureSize({
  settings,
  onChange,
}: {
  settings: DownsizeSettings;
  onChange: (settings: DownsizeSettings) => void;
}) {
  const qualities = QUALITIES.includes(settings.quality)
    ? QUALITIES
    : [...QUALITIES, settings.quality].sort((a, b) => a - b);
  return (
    <fieldset className="option">
      <legend>Photos</legend>
      <div className="option-choices">
        <span role="radiogroup" aria-label="Size">
          Size
          {MEGAPIXELS.map((megapixels) => (
            <label key={megapixels}>
              <input
                type="radio"
                name="megapixels"
                checked={settings.megapixels === megapixels}
                onChange={() => onChange({ ...settings, megapixels })}
              />
              {megapixels} MP
            </label>
          ))}
        </span>
        <label>
          Quality
          <select
            value={settings.quality}
            onChange={(event) =>
              onChange({ ...settings, quality: Number(event.target.value) })
            }
          >
            {qualities.map((quality) => (
              <option key={quality} value={quality}>
                {quality}%
              </option>
            ))}
          </select>
        </label>
      </div>
    </fieldset>
  );
}
