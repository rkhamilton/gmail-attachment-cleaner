import type { Kind, Row, ThumbnailSize, Tile, View } from "../api/client";
import type { IconName } from "../components/Icon";

/**
 * Sizes in px of a row and what is in it, matching rows.css, so the list knows every row's height
 * before it is drawn and never jumps.
 */
export const TILE_SIZES: Record<
  ThumbnailSize,
  { width: number; file: number; height: number }
> = {
  small: { width: 88, file: 148, height: 66 },
  large: { width: 200, file: 200, height: 150 },
};
const GAP = 8; // between tiles
const MORE = 48; // the "+3" tile
const PADDING = 14; // above and below a row's contents
const WORDS = 62; // sender, subject, and date with the start of the text
const FOLDED = 52;

export const BAR = 60; // the bar that stays above the rows as they scroll

export interface RowLayout {
  size: ThumbnailSize;
  beside: boolean; // the files are beside the words, not under them
  room: number; // for the files
}

/** How rows are laid out in a list of this width. */
export function rowLayout(
  width: number,
  size: ThumbnailSize,
  view: View,
): RowLayout {
  // The columns other than the files: the checkbox, words, size and buttons, with their gaps.
  const others = view === "queue" ? 708 : 816;
  const beside = size === "small" && width - others >= 244; // a file and a picture
  return { size, beside, room: beside ? width - others : width - 78 };
}

export function rowHeight({ size, beside }: RowLayout): number {
  const tiles = TILE_SIZES[size].height;
  const contents = beside ? tiles + 4 : WORDS + 10 + tiles;
  return PADDING + contents + PADDING + 1; // and the line under it
}

export const foldedHeight = FOLDED + 1;

/** How many of an email's files to show, so that they and a "+3" for the rest fit on one line. */
export function tilesShown(tiles: Tile[], { size, room }: RowLayout): number {
  const width = (tile: Tile) =>
    isSeen(tile) ? TILE_SIZES[size].width : TILE_SIZES[size].file;
  let used = -GAP;
  let shown = 0;
  while (shown < tiles.length) {
    used += GAP + width(tiles[shown]);
    if (used > room) break;
    shown += 1;
  }
  if (shown === tiles.length) return shown;
  // A picture has the "+3" over it. After a file, whose name must stay readable, it needs its own room.
  while (shown > 1 && !isSeen(tiles[shown - 1])) {
    const taken = tiles
      .slice(0, shown)
      .reduce((sum, tile) => sum + width(tile) + GAP, 0);
    if (taken + MORE <= room) break;
    shown -= 1;
  }
  return Math.max(1, shown);
}

/** Pictures and videos are recognised by sight, and other files by name. */
export function isSeen(tile: Tile): boolean {
  return tile.kind === "picture" || tile.kind === "video";
}

export const KIND_ICONS: Record<Kind, IconName> = {
  picture: "picture",
  video: "play",
  document: "file",
  other: "attachment",
};

const UNNAMED: Record<Kind, string> = {
  picture: "Picture",
  video: "Video",
  document: "Document",
  other: "File",
};

/** The name to show: the file's own, or its kind if it has none. */
export function tileName(tile: Tile): string {
  return tile.name || UNNAMED[tile.kind];
}

/** "PDF", "DOCX" and so on, from the name or else the type. */
export function extension(tile: Tile): string {
  const dot = tile.name.lastIndexOf(".");
  if (dot > 0 && tile.name.length - dot <= 6)
    return tile.name.slice(dot + 1).toUpperCase();
  return tile.content_type.split("/")[1]?.toUpperCase().slice(0, 4) ?? "";
}

export function personName(person: { name: string; address: string }): string {
  return person.name || person.address;
}

/** "Pat Doe", "Pat Doe and Sam Roe" or "Pat Doe and 2 others". */
export function recipientsText(row: Row): string {
  const [first, second] = row.recipients;
  if (!first) return "(no recipients)";
  if (row.recipient_count === 1) return personName(first);
  if (row.recipient_count === 2 && second)
    return `${personName(first)} and ${personName(second)}`;
  return `${personName(first)} and ${row.recipient_count - 1} others`;
}
