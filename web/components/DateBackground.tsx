"use client";

import { usePathname } from "next/navigation";
import { useEffect, useMemo, useSyncExternalStore } from "react";
import { localDay, nearbyDates, type NearDate } from "@/lib/dates";
import { Icon } from "./Icon";

// Whether the agent has read the dates on the home page. The background lives in the layout, the run in the page.
let read = false;
let paused = false; // the visitor stopped the drift
const listeners = new Set<() => void>();
const onRead = (f: () => void) => { listeners.add(f); return () => { listeners.delete(f); }; };

/** While `on`, the background shows the dates tidied into one format. */
export function useTidyDates(on: boolean) {
  useEffect(() => {
    read = on;
    listeners.forEach((f) => f());
    return () => { read = false; };
  }, [on]);
}

/** Stops and starts the drifting dates. Gone when nothing moves: once the dates are tidy, or with reduced motion on. */
export function PauseDates() {
  const done = useSyncExternalStore(onRead, () => read, () => false);
  const still = useSyncExternalStore(onRead, () => paused, () => false);
  if (done) return null;
  return (
    <button type="button" className="btn btn-quiet motion-reduce:hidden -my-3 -mr-3 !px-3 !text-sm" data-testid="pause-dates"
      onClick={() => { paused = !paused; listeners.forEach((f) => f()); }}>
      <Icon name={still ? "play" : "pause"} size={16} />
      <span className="max-sm:sr-only">{still ? "Play" : "Pause"} background</span>
    </button>
  );
}

// The page is built once and served for weeks, so the day may only be read in the browser. It is read again
// when the tab comes back and every minute, so a page left open past midnight moves on too.
function onDay(f: () => void) {
  const t = setInterval(f, 60_000);
  document.addEventListener("visibilitychange", f);
  return () => { clearInterval(t); document.removeEventListener("visibilitychange", f); };
}

const LINES = [0, 1, 2, 3, 4, 5, 6, 7];
const from = (xs: NearDate[], i: number) => [...xs.slice((i * 5) % xs.length), ...xs.slice(0, (i * 5) % xs.length)];

export function DateBackground() {
  const path = usePathname();
  const day = useSyncExternalStore(onDay, () => localDay(), () => null);
  const done = useSyncExternalStore(onRead, () => read, () => false);
  const still = useSyncExternalStore(onRead, () => paused, () => false);
  const dates = useMemo(() => (day ? nearbyDates(day) : []), [day]);
  if (path.startsWith("/admin") || !dates.length) return null; // the working page stays plain
  const tidy = done || path !== "/";
  return (
    <div className="dates" data-tidy={tidy} data-paused={still} data-testid="dates" aria-hidden>
      <div className="dates-typed">
        {LINES.map((i) => (
          <p key={i} style={{ animationDuration: `${110 + i * 16}s` }} className={i % 2 ? "back" : undefined}>
            {[0, 1].map((n) => from(dates, i).map((d) => <b key={`${n}${d.typed}`} className={d.kind}>{d.typed}</b>))}
          </p>
        ))}
      </div>
      <div className="dates-tidy">
        {LINES.map((i) => <p key={i}>{from(dates, i).map((d) => <b key={d.tidy} className={d.kind}>{d.tidy}</b>)}</p>)}
      </div>
    </div>
  );
}
