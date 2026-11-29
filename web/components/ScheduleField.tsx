"use client";

import { AnimatePresence, motion } from "motion/react";
import { useEffect, useState } from "react";
import { DAY, daysText, DEFAULT, nextDay, parse, sameDays, timeText, toCron, WEEK, type Schedule } from "@/lib/schedule";
import { city } from "./TimezoneField";

const PRESETS: [string, number[]][] = [["Every day", WEEK], ["Mon–Fri", [1, 2, 3, 4, 5]], ["Sun–Thu", [0, 1, 2, 3, 4]]];
const two = (n: number) => String(n).padStart(2, "0");

export function ScheduleField({ value, saved, zone, hasTracker, onChange, className }: {
  value: string; // cron; "" is off
  saved: string;
  zone: string;
  hasTracker: boolean;
  onChange: (cron: string) => void;
  className: string;
}) {
  const on = value !== "";
  const s = parse(value);
  const [last, setLast] = useState(value || toCron(DEFAULT)); // so off and on again loses nothing
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 10_000);
    return () => clearInterval(t);
  }, []);

  function set(cron: string) {
    if (cron) setLast(cron);
    onChange(cron);
  }
  const change = (part: Partial<Schedule>) => s && set(toCron({ ...s, ...part }));
  const place = zone === "UTC" ? "UTC" : `${city(zone)} time`;
  const next = s && nextDay(s, zone, now);
  const unsaved = value !== saved && <span className="text-accent-text">Save to apply it.</span>;

  return (
    <fieldset className="sm:col-span-2 rounded-panel border border-line p-4 sm:p-5" data-testid="schedule">
      <legend className="sr-only">Automatic run</legend>
      <div className="flex items-center gap-4">
        <div className="flex-1">
          <div className="font-medium">Automatic run</div>
          <p className="text-sm text-muted">The agent checks your tracker and prepares drafts on its own. Nothing is sent until you approve it.</p>
        </div>
        <button type="button" role="switch" aria-checked={on} aria-label="Automatic run" onClick={() => set(on ? "" : last)}
          className={`relative w-12 h-7 shrink-0 rounded-full transition-colors ${on ? "bg-accent" : "bg-[var(--faint)]/40"}`}>
          <span className={`absolute top-1 left-1 w-5 h-5 rounded-full bg-white shadow-sm transition-transform ${on ? "translate-x-5" : ""}`} />
        </button>
      </div>

      <AnimatePresence initial={false}>
        {on && (
          <motion.div key="on" initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }}
            transition={{ duration: 0.2, ease: "easeOut" }} className="overflow-hidden -mx-0.5">
            {s ? (
              <div className="pt-4 space-y-4 px-0.5 pb-0.5">
                <div className="flex flex-wrap gap-x-6 gap-y-4">
                  <label className="space-y-1">
                    <span className="block text-sm text-muted">Time</span>
                    <input type="time" required className={`${className} !w-auto min-w-32 tabular`} value={`${two(s.hour)}:${two(s.minute)}`}
                      onChange={(e) => {
                        const [h, m] = e.target.value.split(":").map(Number);
                        if (e.target.value) change({ hour: h, minute: m }); // half-typed times come through empty
                      }} />
                  </label>
                  <div className="space-y-1 w-full sm:w-auto">
                    <span className="block text-sm text-muted" id="days-label">Days</span>
                    <div className="grid grid-cols-7 gap-1 sm:flex sm:gap-1.5" role="group" aria-labelledby="days-label">
                      {WEEK.map((d) => {
                        const picked = s.days.includes(d);
                        const only = picked && s.days.length === 1;
                        return (
                          <button key={d} type="button" aria-pressed={picked} aria-label={DAY[d]} aria-disabled={only || undefined}
                            title={only ? "At least one day has to stay on" : DAY[d]}
                            onClick={() => !only && change({ days: picked ? s.days.filter((x) => x !== d) : [...s.days, d] })}
                            className={`w-full sm:w-10 h-10 rounded-control text-sm font-medium transition-colors ${picked ? "bg-accent text-white" : "bg-surface-2 text-muted hover:text-text"}`}>
                            {DAY[d].slice(0, 2)}
                          </button>
                        );
                      })}
                    </div>
                    <div className="flex flex-wrap gap-x-4 pt-1">
                      {PRESETS.map(([name, days]) => (
                        <button key={name} type="button" onClick={() => change({ days })} aria-pressed={sameDays(s.days, days)}
                          className={`text-sm py-1 ${sameDays(s.days, days) ? "text-text font-medium" : "text-accent-text hover:underline"}`}>
                          {name}
                        </button>
                      ))}
                    </div>
                  </div>
                </div>
              </div>
            ) : (
              <div className="pt-4 space-y-3 px-0.5 pb-0.5">
                <p className="text-sm text-muted">
                  This schedule was set by hand: <code className="font-mono text-text">{value}</code>. It keeps working as it is.
                </p>
                <button type="button" className="btn btn-ghost -ml-3" onClick={() => set(toCron(DEFAULT))}>Replace it with a simple one</button>
              </div>
            )}
            {!hasTracker && <p className="pt-2 text-sm text-warn">Add your Google Sheet above, or the run will have nothing to read.</p>}
          </motion.div>
        )}
      </AnimatePresence>
      {/* one line for every state, outside the part that animates: never two of them at once */}
      {(on ? s || unsaved : saved) && (
        <p className="pt-3 text-sm text-muted" role="status" data-testid="schedule-summary">
          {s && <>{daysText(s.days)} at {timeText(s)}, {place}. </>}
          {s && next && <>{value === saved ? "Next run:" : "First run:"} <b className="font-medium text-text">{next} at {timeText(s)}</b>. </>}
          {!on && <>It won&apos;t run on its own any more. </>}
          {unsaved}
        </p>
      )}
    </fieldset>
  );
}
