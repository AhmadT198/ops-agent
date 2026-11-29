/** A daily run in people's terms. Stored as cron, which nobody should have to read or write. */
export type Schedule = { days: number[]; hour: number; minute: number }; // days: 0 = Sunday, as in cron

export const WEEK = [1, 2, 3, 4, 5, 6, 0]; // the order they're shown in
export const DAY = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
export const DEFAULT: Schedule = { days: [1, 2, 3, 4, 5], hour: 8, minute: 0 };

const NAMES = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
const sorted = (days: number[]) => [...new Set(days)].sort((a, b) => a - b);

function dayNumber(s: string): number | null {
  const n = NAMES.indexOf(s.toLowerCase());
  return n >= 0 ? n : /^[0-7]$/.test(s) ? Number(s) : null;
}

function parseDays(field: string): number[] | null {
  if (field === "*") return [0, 1, 2, 3, 4, 5, 6];
  const out: number[] = [];
  for (const part of field.split(",")) {
    const [from, to, more] = part.split("-");
    const a = dayNumber(from);
    const b = to === undefined ? a : dayNumber(to);
    if (a === null || b === null || more !== undefined || b < a) return null;
    for (let d = a; d <= b; d++) out.push(d % 7); // 7 is Sunday too
  }
  return sorted(out);
}

/** Null when it can't be shown as "these days, at this time": then it must be left exactly as it is. */
export function parse(cron: string): Schedule | null {
  const f = cron.trim().split(/\s+/);
  if (f.length !== 5 || f[2] !== "*" || f[3] !== "*" || !/^\d{1,2}$/.test(f[0]) || !/^\d{1,2}$/.test(f[1])) return null;
  const [minute, hour] = [Number(f[0]), Number(f[1])];
  const days = parseDays(f[4]);
  return minute < 60 && hour < 24 && days ? { days, hour, minute } : null;
}

export function toCron({ days, hour, minute }: Schedule): string {
  const d = sorted(days);
  const run = d.length > 2 && d[d.length - 1] - d[0] === d.length - 1;
  return `${minute} ${hour} * * ${d.length === 7 ? "*" : run ? `${d[0]}-${d[d.length - 1]}` : d.join(",")}`;
}

export const sameDays = (a: number[], b: number[]) => sorted(a).join() === sorted(b).join();

export function timeText({ hour, minute }: Schedule): string {
  return new Date(2026, 0, 1, hour, minute).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}

/** "Every day", "Monday to Friday", "Monday, Wednesday and Friday" */
export function daysText(days: number[]): string {
  if (new Set(days).size === 7) return "Every day";
  if (sameDays(days, [0, 1, 2, 3, 4])) return "Sunday to Thursday";
  const at = WEEK.map((d, i) => (days.includes(d) ? i : -1)).filter((i) => i >= 0);
  const names = at.map((i) => DAY[WEEK[i]]);
  if (at.length > 2 && at[at.length - 1] - at[0] === at.length - 1) return `${names[0]} to ${names[names.length - 1]}`;
  return names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}` : (names[0] ?? "");
}

export const describe = (s: Schedule) => `${daysText(s.days)} at ${timeText(s)}`;

/** When it runs next, as someone in `zone` would say it: "today", "tomorrow" or a weekday. */
export function nextDay(s: Schedule, zone: string, now: Date): string | null {
  let parts: Record<string, string>;
  try {
    parts = Object.fromEntries(new Intl.DateTimeFormat("en-US", { timeZone: zone, weekday: "long", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
      .formatToParts(now).map((p) => [p.type, p.value]));
  } catch {
    return null; // a zone this browser doesn't know
  }
  const today = DAY.indexOf(parts.weekday);
  const passed = Number(parts.hour) * 60 + Number(parts.minute) >= s.hour * 60 + s.minute;
  for (let ahead = passed ? 1 : 0; ahead <= 7; ahead++) {
    const d = (today + ahead) % 7;
    if (s.days.includes(d)) return ahead === 0 ? "today" : ahead === 1 ? "tomorrow" : ahead === 7 ? `next ${DAY[d]}` : `on ${DAY[d]}`;
  }
  return null;
}
