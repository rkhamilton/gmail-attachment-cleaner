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
import { emails, VIDEO_QUALITIES, VIDEO_SIZES } from "./marks";

const MEGAPIXELS = [1, 2, 4] as const;
const QUALITIES = [60, 70, 80, 90];

/** How small the photos and videos in some emails become. Enter accepts, so by keyboard it is D, then
 * Enter. */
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
  const [estimate, setEstimate] = useState<Estimate | "unknown" | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    estimateDownsize(ids, settings, controller.signal).then(
      setEstimate,
      // Without it, the dialog only says less.
      () => controller.signal.aborted || setEstimate("unknown"),
    );
    return () => controller.abort();
  }, [ids, settings]);

  const known = estimate === "unknown" ? null : estimate;
  const photos = estimate !== null && known?.photos !== 0;
  const videos = estimate !== null && known?.videos !== 0;
  const n = known?.emails ?? ids.length;
  const others = ids.length - n;
  const change = (changes: Partial<DownsizeSettings>) =>
    setSettings({ ...settings, ...changes });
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
              <p>
                These emails have no large photos or videos that can be made
                smaller.
              </p>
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
              {photos && (
                <SizeAndQuality
                  title="Photos"
                  sizes={MEGAPIXELS.map((mp) => [mp, `${mp} MP`])}
                  size={settings.megapixels}
                  onSize={(megapixels) => change({ megapixels })}
                  qualities={[...new Set([...QUALITIES, settings.quality])]
                    .sort((a, b) => a - b)
                    .map((quality) => [quality, `${quality}%`])}
                  quality={settings.quality}
                  onQuality={(quality) => change({ quality })}
                />
              )}
              {videos && (
                <SizeAndQuality
                  title="Videos"
                  sizes={VIDEO_SIZES}
                  size={settings.video_size}
                  onSize={(video_size) => change({ video_size })}
                  qualities={VIDEO_QUALITIES}
                  quality={settings.video_quality}
                  onQuality={(video_quality) => change({ video_quality })}
                />
              )}
              {known?.untouched.map((kind) => (
                <p key={kind}>
                  {kind === "picture" ? "Pictures" : "Videos"} stay as they are:
                  they're small already, or a kind the app can't make smaller.
                </p>
              ))}
              <p aria-live="polite">{known && <Result estimate={known} />}</p>
              <p className="small">
                {photos &&
                  "Photos look the same on a phone or laptop, with less detail if you zoom in or print. Ones with a short video inside become still photos. "}
                {videos &&
                  "Each video can take a few minutes, and how much smaller it gets varies a lot. "}
                {estimate !== null &&
                  "Files that wouldn't get much smaller stay as they are."}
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
      {estimate.photos > 0 &&
        `Each photo becomes about ${size(estimate.photo_size)}. `}
      Cleaning{" "}
      {estimate.emails === 1 ? "this email" : `these ${count(estimate.emails)}`}{" "}
      frees <strong>about {size(estimate.frees)}</strong>.
    </>
  );
}

/** The choices for one kind of file. Each choice has its value and what it's called. */
function SizeAndQuality<
  Size extends string | number,
  Quality extends string | number,
>({
  title,
  sizes,
  size,
  onSize,
  qualities,
  quality,
  onQuality,
}: {
  title: string;
  sizes: [Size, string][];
  size: Size;
  onSize: (size: Size) => void;
  qualities: [Quality, string][];
  quality: Quality;
  onQuality: (quality: Quality) => void;
}) {
  return (
    <fieldset className="option">
      <legend>{title}</legend>
      <div className="option-choices">
        <span role="radiogroup" aria-label="Size">
          Size
          {sizes.map(([value, name]) => (
            <label key={value}>
              <input
                type="radio"
                name={`${title} size`}
                checked={size === value}
                onChange={() => onSize(value)}
              />
              {name}
            </label>
          ))}
        </span>
        <label>
          Quality
          <select
            value={quality}
            onChange={(event) =>
              onQuality(qualities[event.target.selectedIndex][0])
            }
          >
            {qualities.map(([value, name]) => (
              <option key={value} value={value}>
                {name}
              </option>
            ))}
          </select>
        </label>
      </div>
    </fieldset>
  );
}
