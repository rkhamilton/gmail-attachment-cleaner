/** The app's icons, drawn as lines in the color of the text beside them. */
const PATHS = {
  attachment:
    "M20 11.5 12 19.4a5.2 5.2 0 0 1-7.4-7.3l8.2-8.2a3.5 3.5 0 0 1 5 4.9l-8.2 8.2a1.7 1.7 0 0 1-2.4-2.4l7.4-7.4",
  check: "m5 12.5 4.5 4.5L19 7.5",
  close: "M6 6l12 12M18 6 6 18",
  right: "m9 6 6 6-6 6",
  left: "m15 6-6 6 6 6",
  down: "m6 9 6 6 6-6",
  up: "m6 15 6-6 6 6",
  shrink: "M6 12h12",
  search: "M17.5 11a6.5 6.5 0 1 1-13 0 6.5 6.5 0 0 1 13 0zM16 16l4.5 4.5",
  refresh: "M20 11a8 8 0 1 0-2.3 6.6M20 4.5V11h-6.5",
  warning: "M12 4 2.8 20h18.4L12 4zM12 10v4.5M12 17.3v.2",
  trash: "M4 7h16M9 7V4.5h6V7M6.5 7l1 13h9l1-13",
  email:
    "M5 5.5h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2zM3.5 7l8.5 6.5L20.5 7",
  undo: "M9 7 4.5 11.5 9 16M5 11.5h9a5.5 5.5 0 0 1 0 8h-2",
  file: "M6 3h8l4 4v14H6zM14 3v4h4",
  clock: "M20.5 12a8.5 8.5 0 1 1-17 0 8.5 8.5 0 0 1 17 0zM12 7.5V12l3 2",
  rows: "M4 5h5v5H4zM4 14h5v5H4zM13 7.5h7M13 16.5h7",
  grid: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z",
  play: "M8 5.5v13l11-6.5z",
  picture:
    "M5 5h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2zM3 17l5-5 4 4 3-3 6 5M16 9.5h.01",
  shield:
    "M12 3 5 6v5.5c0 4.5 3 7.7 7 9.5 4-1.8 7-5 7-9.5V6zM9 12l2.2 2.2L15.3 10",
  more: "M6 12h.01M12 12h.01M18 12h.01",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 18 }: { name: IconName; size?: number }) {
  return (
    <svg
      className="icon"
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill={name === "play" ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth={name === "more" ? 3 : 1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
