// The dates drifting behind the demo. Always worked out from the visitor's own day, so they are never old:
// everything is within nine days of today, like the tracker's own dates (backend/.../fixtures/demo.yaml).

const MON = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const DAY = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const two = (n: number) => String(n).padStart(2, "0");
const mon = (d: Date) => MON[d.getMonth()].slice(0, 3);

/** The ways people type a date into a sheet. */
const TYPED: ((d: Date) => string)[] = [
  (d) => `${mon(d)} ${two(d.getDate())}`,
  (d) => `${two(d.getDate())}-${mon(d)}-${d.getFullYear()}`,
  (d) => `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`,
  (d) => `${two(d.getMonth() + 1)}/${two(d.getDate())}`,
  (d) => `${DAY[d.getDay()]} ${mon(d)} ${two(d.getDate())}`,
  (d) => `${MON[d.getMonth()]} ${d.getDate()}`,
  (d) => `${two(d.getDate())} ${mon(d)}`,
];

type Kind = "late" | "soon" | "done";
// days from today; the three late ones are the demo's three late tasks
const NEAR: [number, Kind][] = [[-5, "late"], [4, "soon"], [-9, "done"], [6, "soon"], [-3, "late"], [1, "soon"], [9, "soon"], [-7, "done"],
  [-2, "late"], [7, "soon"], [2, "soon"], [-8, "done"], [3, "soon"], [8, "soon"]];

export interface NearDate { typed: string; tidy: string; kind: Kind }

/** `day` is a local calendar day, "2026-12-23". */
export function nearbyDates(day: string): NearDate[] {
  const [y, m, d] = day.split("-").map(Number);
  return NEAR.map(([off, kind], i) => {
    const at = new Date(y, m - 1, d + off, 12); // noon, so a clock change can't move it to another day
    return { typed: TYPED[i % TYPED.length](at), tidy: `${at.getDate()} ${mon(at)}`, kind };
  });
}

export function localDay(at = new Date()): string {
  return `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())}`;
}
