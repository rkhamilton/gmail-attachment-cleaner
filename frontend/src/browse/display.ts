import type { Kind, Row, ThumbnailSize, Tile } from "../api/client";

/** Tile sizes for the thumbnail size setting, as in the mockup. */
export const TILE_SIZES: Record<
  ThumbnailSize,
  { width: number; height: number }
> = {
  small: { width: 84, height: 63 },
  medium: { width: 132, height: 99 },
  large: { width: 188, height: 141 },
};

/** Height of the attachment strip: its tiles and room for a scroll bar, so every strip is the same. */
export function stripHeight(thumbnailSize: ThumbnailSize): number {
  return TILE_SIZES[thumbnailSize].height + 14;
}

/** Height of a row before its text is expanded, so the list lays out at once and never jumps. */
export function rowHeight(thumbnailSize: ThumbnailSize): number {
  // Padding, the top line, the text line and its gaps, the strip, padding and the border.
  return 12 + 30 + 6 + 24 + 10 + stripHeight(thumbnailSize) + 12 + 1;
}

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
