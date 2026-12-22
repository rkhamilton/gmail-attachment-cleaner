import {
  type ThumbnailSize,
  type Tile as TileData,
  thumbnailUrl,
} from "../api/client";
import { Icon } from "../components/Icon";
import { size } from "../format";
import { KIND_ICONS, TILE_SIZES, extension, isSeen, tileName } from "./display";

/**
 * One of a row's files. A picture's thumbnail fills in on top when it arrives, without moving anything.
 * A document shows its name instead.
 */
export function Tile({
  tile,
  thumbnailSize,
  current,
  more,
  onOpen,
}: {
  tile: TileData;
  thumbnailSize: ThumbnailSize;
  current: boolean; // the arrow keys are on it
  more: number; // files after it with no room of their own
  onOpen: () => void;
}) {
  const seen = isSeen(tile);
  const { width, file, height } = TILE_SIZES[thumbnailSize];
  const name = tileName(tile);
  return (
    <button
      type="button"
      data-current={current || undefined}
      className={`tile tile-${tile.kind}`}
      style={{ width: seen ? width : file, height }}
      onClick={onOpen}
      aria-label={`${name}, ${size(tile.size)}${tile.repeat ? ", also in an earlier message" : ""}${more ? `, and ${more} more` : ""}. Opens a preview`}
      title={`${name}, ${size(tile.size)}`}
    >
      <Icon name={KIND_ICONS[tile.kind]} size={22} />
      {!seen && (
        <span className="tile-file" aria-hidden="true">
          <span className="tile-name">{name}</span>
          <span className="tile-details">
            {[extension(tile), size(tile.size)].filter(Boolean).join(", ")}
          </span>
        </span>
      )}
      {tile.thumbnail === "ready" && seen && (
        <img
          className="tile-thumbnail"
          src={thumbnailUrl(tile.id)}
          alt=""
          decoding="async"
        />
      )}
      {tile.kind === "video" && !more && (
        <span className="tile-video-size" aria-hidden="true">
          {size(tile.size)}
        </span>
      )}
      {tile.repeat && !more && (
        <span
          className="tile-repeat"
          aria-hidden="true"
          title="Also in an earlier message"
        >
          Repeat
        </span>
      )}
      {more > 0 && (
        <span className="tile-more" aria-hidden="true">
          +{more + 1}
        </span>
      )}
    </button>
  );
}

/** "+3", for files with no room in the row. It opens the first of them. */
export function MoreTile({
  count,
  thumbnailSize,
  current,
  onOpen,
}: {
  count: number;
  thumbnailSize: ThumbnailSize;
  current: boolean;
  onOpen: () => void;
}) {
  return (
    <button
      type="button"
      data-current={current || undefined}
      className="tile tile-rest"
      style={{ height: TILE_SIZES[thumbnailSize].height }}
      aria-label={`${count} more ${count === 1 ? "file" : "files"}. Opens a preview`}
      onClick={onOpen}
    >
      +{count}
    </button>
  );
}
