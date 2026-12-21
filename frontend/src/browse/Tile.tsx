import { useEffect, useRef } from "react";
import {
  type Kind,
  type ThumbnailSize,
  type Tile as TileData,
  thumbnailUrl,
} from "../api/client";
import { size } from "../format";
import { TILE_SIZES, extension, tileName } from "./display";

/**
 * One attachment in a row's strip. It shows its name, size and kind at once; a picture's thumbnail
 * fills in on top when it arrives, without moving anything.
 */
export function Tile({
  tile,
  thumbnailSize,
  current,
  onOpen,
}: {
  tile: TileData;
  thumbnailSize: ThumbnailSize;
  current: boolean; // the arrow keys are on it
  onOpen: () => void;
}) {
  const { width, height } = TILE_SIZES[thumbnailSize];
  const name = tileName(tile);
  const button = useRef<HTMLButtonElement>(null);
  // The strip scrolls to follow the arrow keys.
  useEffect(() => {
    if (current)
      button.current?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [current]);
  return (
    <button
      ref={button}
      type="button"
      data-current={current || undefined}
      className={`tile tile-${tile.kind} tile-${thumbnailSize}`}
      style={{ width, height }}
      onClick={onOpen}
      aria-label={`${name}, ${size(tile.size)}${tile.repeat ? ", also in an earlier message" : ""}. Opens a preview`}
      title={`${name}, ${size(tile.size)}`}
    >
      <span className="tile-art" aria-hidden="true">
        <KindIcon kind={tile.kind} />
        {tile.kind !== "picture" && tile.kind !== "video" && (
          <span className="tile-ext">{extension(tile)}</span>
        )}
      </span>
      {tile.thumbnail === "ready" && (
        <img
          className="tile-thumbnail"
          src={thumbnailUrl(tile.id)}
          alt=""
          decoding="async"
        />
      )}
      {tile.repeat && (
        <span
          className="tile-repeat"
          aria-hidden="true"
          title="Also in an earlier message"
        >
          Repeat
        </span>
      )}
      <span className="tile-caption" aria-hidden="true">
        <span className="tile-name">{name}</span>
        <span className="tile-size">{size(tile.size)}</span>
      </span>
    </button>
  );
}

export function KindIcon({ kind }: { kind: Kind }) {
  const common = {
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.8,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
    className: "kind-icon",
  };
  switch (kind) {
    case "picture":
      return (
        <svg {...common}>
          <rect x="3" y="5" width="18" height="14" rx="2" />
          <circle cx="15.5" cy="9.5" r="1.5" />
          <path d="M3 17l5-5 4 4 3-3 6 6" />
        </svg>
      );
    case "video":
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="9" />
          <path d="M10 8.5l5 3.5-5 3.5z" fill="currentColor" />
        </svg>
      );
    case "document":
      return (
        <svg {...common}>
          <path d="M7 3h7l4 4v14H7z" />
          <path d="M14 3v4h4M9.5 12h6M9.5 15.5h6" />
        </svg>
      );
    default:
      return (
        <svg {...common}>
          <path d="M21 11.5l-8.6 8.6a5.5 5.5 0 0 1-7.8-7.8l8.6-8.6a3.7 3.7 0 0 1 5.2 5.2l-8.6 8.6a1.8 1.8 0 0 1-2.6-2.6l7.9-7.9" />
        </svg>
      );
  }
}
