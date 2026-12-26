const PATHS = {
  back: "M10 3 5 8l5 5",
  check: "m3.5 8.5 3 3 6-7",
  download: "M8 2.5v7.5m-3.5-3L8 10.5 11.5 7M3 13.5h10",
  flag: "M4 14V2.5h8L10 6l2 3.5H4",
  info: "M8 7.5v4M8 4.6v.1M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12Z",
  look: "M8 6v3.5M8 11.7v.1M8 2.2l6.2 11.3H1.8z",
};

/** Always next to words that say the same, so it is hidden from screen readers. */
export function Icon({ name }: { name: keyof typeof PATHS }) {
  return (
    <svg className="icon" viewBox="0 0 16 16" aria-hidden="true">
      <path d={PATHS[name]} />
    </svg>
  );
}
