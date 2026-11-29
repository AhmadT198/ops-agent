"use client";

import { useEffect, useMemo, useState } from "react";

/** The zone this device is set to, or null if the browser won't say. */
export function deviceZone(): string | null {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || null;
  } catch {
    return null;
  }
}

const REGION: Record<string, string> = { America: "Americas", Atlantic: "Atlantic Ocean", Indian: "Indian Ocean", Pacific: "Pacific Ocean" };
// browsers still list some cities under an old spelling
const RENAMED: Record<string, string> = {
  Calcutta: "Kolkata", Katmandu: "Kathmandu", Kiev: "Kyiv", Rangoon: "Yangon", Saigon: "Ho Chi Minh City",
};

/** "America/Argentina/Buenos_Aires" -> "Buenos Aires, Argentina" */
export function city(zone: string) {
  const [, ...rest] = zone.split("/");
  const names = rest.reverse().map((n) => RENAMED[n] ?? n.replaceAll("_", " "));
  return names.join(", ") || zone;
}

/** Some zones have two names (Asia/Kolkata, Asia/Calcutta) and browsers differ in which they list. */
function canonical(zone: string) {
  try {
    return new Intl.DateTimeFormat("en", { timeZone: zone }).resolvedOptions().timeZone;
  } catch {
    return zone;
  }
}

/** "UTC+2", "UTC+5:30", "UTC+0". Null for a name this browser doesn't know. */
function offset(zone: string, at: Date) {
  try {
    const part = new Intl.DateTimeFormat("en-US", { timeZone: zone, timeZoneName: "shortOffset" }).formatToParts(at)
      .find((p) => p.type === "timeZoneName")?.value;
    return part ? part.replace(/^(GMT|UTC)$/, "UTC+0").replace("GMT", "UTC") : null;
  } catch {
    return null;
  }
}

function label(zone: string, at: Date) {
  const o = offset(zone, at);
  return zone === "UTC" ? "UTC" : o ? `${city(zone)} (${o})` : zone;
}

function localTime(zone: string, at: Date) {
  try {
    return at.toLocaleString(undefined, { timeZone: zone, weekday: "long", hour: "numeric", minute: "2-digit" });
  } catch {
    return null;
  }
}

function groups(first: string[], at: Date) {
  const listed = new Set(first.map(canonical));
  const rest = (typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [])
    .filter((z) => z.includes("/") && !z.startsWith("Etc/") && !listed.has(canonical(z)));
  const by = new Map<string, string[]>([["Suggested", first]]);
  for (const z of rest) {
    const name = REGION[z.split("/")[0]] ?? z.split("/")[0];
    by.set(name, [...(by.get(name) ?? []), z]);
  }
  return [...by].map(([name, zones]) => ({
    name,
    options: zones.map((value) => ({ value, text: label(value, at) }))
      .sort((a, b) => (name === "Suggested" ? 0 : a.text.localeCompare(b.text))),
  }));
}

export function TimezoneField({ value, saved, onChange, className }: {
  value: string;
  saved: string | null; // what the server has; null when none was ever chosen
  onChange: (zone: string) => void;
  className: string;
}) {
  const [device] = useState(deviceZone);
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 10_000);
    return () => clearInterval(t);
  }, []);

  // the saved zone is always on the list, under the name it was saved with and even if this browser doesn't know it:
  // opening the page must not change it
  const hour = Math.floor(now.getTime() / 3_600_000); // offsets move with daylight saving, so not every tick
  const list = useMemo(
    () => groups([...new Map([device, "UTC", saved].filter((z): z is string => !!z).map((z) => [canonical(z), z])).values()], new Date(hour * 3_600_000)),
    [device, saved, hour],
  );
  const time = localTime(value, now);

  return (
    <div className="space-y-1">
      <label className="block space-y-1">
        <span className="text-sm text-muted">Timezone</span>
        <span className="relative block">
          <select className={`${className} appearance-none pr-10`} value={value} onChange={(e) => onChange(e.target.value)} aria-describedby="tz-help">
            {list.map((g) => (
              <optgroup key={g.name} label={g.name}>
                {g.options.map((o) => <option key={o.value} value={o.value}>{o.text}</option>)}
              </optgroup>
            ))}
          </select>
          <svg className="absolute right-4 top-1/2 -translate-y-1/2 pointer-events-none text-faint" width="12" height="12" viewBox="0 0 12 12"
            fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M2.5 4.5 6 8l3.5-3.5" /></svg>
        </span>
      </label>
      <p id="tz-help" className="text-xs text-faint" data-testid="tz-help">
        {time && <>It&apos;s {time} there now. </>}
        {value !== (saved ?? "") && (
          <span className="text-accent-text">{saved === null && value === device ? "Taken from this device. " : ""}Save to apply it. </span>
        )}
        Decides when a task counts as overdue and when the automatic run starts.
      </p>
      {device && canonical(value) !== canonical(device) && (
        <button type="button" className="text-sm text-accent-text hover:underline" onClick={() => onChange(device)}>
          Use this device&apos;s timezone ({city(device)})
        </button>
      )}
    </div>
  );
}
