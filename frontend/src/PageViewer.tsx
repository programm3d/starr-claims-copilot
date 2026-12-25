import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { PageInfo, Place } from "./api";
import { pageType } from "./format";

const ZOOMS = [1, 1.5, 2, 3];
/** Room around the text, in pixels of the scan, so the frame does not cover it. */
const MARGIN = 6;

/** `shown` is a new object on every click, so the same place can be found again after scrolling. */
export function PageViewer(props: {
  pages: PageInfo[];
  shown: Place | null;
  onPage: (place: Place) => void;
}) {
  const [zoom, setZoom] = useState(1);
  const [width, setWidth] = useState(0);
  const area = useRef<HTMLDivElement>(null);
  const mark = useRef<HTMLDivElement>(null);
  const page = props.pages.find((p) => p.id === props.shown?.page_id) ?? props.pages[0];
  const box = page && props.shown?.page_id === page.id ? props.shown.box : null;

  // A claim that is still being processed has no page yet, so this waits for the first one.
  const ready = page !== undefined;
  useLayoutEffect(() => {
    if (!ready || !area.current) return;
    setWidth(area.current.clientWidth);
    const watcher = new ResizeObserver(([entry]) => entry && setWidth(entry.contentRect.width));
    watcher.observe(area.current);
    return () => watcher.disconnect();
  }, [ready]);

  useEffect(() => {
    if (!props.shown || !width) return;
    if (mark.current) mark.current.scrollIntoView({ block: "center", inline: "center" });
    else area.current?.scrollTo(0, 0);
  }, [props.shown, zoom, width]);

  if (!page) return <div className="viewer empty">No pages yet.</div>;

  const turns = page.quarter_turns % 4;
  const sideways = turns % 2 === 1;
  const scale = (width * zoom) / (sideways ? page.height : page.width);
  const w = page.width * scale;
  const h = page.height * scale;
  // The scan and its mark turn together, so a box always lies on the words it came from.
  const turned = [
    "none",
    `translate(0, ${w}px) rotate(-90deg)`,
    `translate(${w}px, ${h}px) rotate(180deg)`,
    `translate(${h}px, 0) rotate(90deg)`,
  ][turns];
  const percent = (value: number, of: number) => `${(value / of) * 100}%`;

  return (
    <div className="viewer">
      <nav className="thumbs" aria-label="Pages">
        {props.pages.map((p, index) => (
          <button
            type="button"
            key={p.id}
            aria-current={p.id === page.id}
            title={p.file}
            onClick={() => props.onPage({ page_id: p.id, box: null })}
          >
            {index + 1}. {pageType(p.type)}
          </button>
        ))}
        <span className="zoom">
          <button
            type="button"
            aria-label="Zoom out"
            disabled={zoom === ZOOMS[0]}
            onClick={() => setZoom(ZOOMS[ZOOMS.indexOf(zoom) - 1] ?? 1)}
          >
            −
          </button>
          <button
            type="button"
            aria-label="Zoom in"
            disabled={zoom === ZOOMS.at(-1)}
            onClick={() => setZoom(ZOOMS[ZOOMS.indexOf(zoom) + 1] ?? zoom)}
          >
            +
          </button>
        </span>
      </nav>
      <div className="page-area" ref={area} tabIndex={0} aria-label="Page image">
        <div className="page" style={{ width: sideways ? h : w, height: sideways ? w : h }}>
          <div className="turned" style={{ width: w, height: h, transform: turned }}>
            <img
              key={page.id}
              src={`/api/pages/${page.id}/image`}
              alt={`${pageType(page.type)}, file ${page.file}`}
            />
            {box && (
              <div
                className="mark"
                ref={mark}
                style={{
                  left: percent(box[0] - MARGIN, page.width),
                  top: percent(box[1] - MARGIN, page.height),
                  width: percent(box[2] - box[0] + 2 * MARGIN, page.width),
                  height: percent(box[3] - box[1] + 2 * MARGIN, page.height),
                }}
              />
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
