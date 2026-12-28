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
  type Limits,
  estimateDownsize,
} from "../api/client";
import { size } from "../format";
import { LongWarning } from "./LongWarning";
import { emails, VIDEO_QUALITIES, VIDEO_SIZES } from "./marks";

const MEGAPIXELS = [1, 2, 4] as const;
const QUALITIES = [60, 70, 80, 90];

/** How small the photos and videos in some emails become. Enter accepts, so by keyboard it is D, then
 * Enter. */
export function DownsizeDialog({
  ids,
  initial,
  limits,
  onDone,
  onClose,
}: {
  ids: string[];
  initial: DownsizeSettings;
  limits?: Limits | null;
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
                These emails have no photos or videos that can be downsized.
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
                  {kind === "picture" ? "Pictures" : "Videos"} will not be
                  changed. They are already small, or in a format that can't be
                  downsized.
                </p>
              ))}
              <p aria-live="polite">{known && <Result estimate={known} />}</p>
              {known && known.frees > 0 && (
                <LongWarning
                  what={`Cleaning ${n === 1 ? "this email" : "these emails"}`}
                  time={known}
                  limits={limits}
                />
              )}
              <p className="small">
                {photos &&
                  "Downsized photos look the same on a phone or laptop, but have less detail when zoomed in or printed. Motion photos become still photos. "}
                {videos &&
                  "Each video can take a few minutes, and the space saved varies. "}
                {estimate !== null &&
                  "Files that would not be at least 20% smaller will not be changed."}
                {others > 0 &&
                  ` The other ${others === 1 ? "email" : emails(others)} you selected can't be downsized and will not be changed.`}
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
    return (
      <>
        These photos are already about this size. Downsizing will not free
        space.
      </>
    );
  return (
    <>
      {estimate.photos > 0 &&
        `Each photo will be about ${size(estimate.photo_size)}. `}
      Downsizing will free <strong>about {size(estimate.frees)}</strong>.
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
