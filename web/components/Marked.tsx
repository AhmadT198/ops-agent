import type { ReactNode } from "react";
import type { TaskFact } from "@/lib/api";

const MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split(" ");
const MONTH = "(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)";
const DAY = "(?:Mon|Tues?|Wed(?:nes)?|Thu(?:rs)?|Fri|Sat(?:ur)?|Sun)(?:day)?";
const DATE = `\\b(?:${DAY},? )?(?:\\d{1,2} ${MONTH}|${MONTH} \\d{1,2})(?:,? 20\\d\\d)?\\b|\\b20\\d\\d-\\d\\d-\\d\\d\\b`;

/** "Sat 19 Dec" and "2026-12-19" -> "12-19": enough to compare with a due date */
function monthDay(text: string): string {
  const iso = text.match(/^20\d\d-(\d\d-\d\d)$/);
  if (iso) return iso[1];
  const month = MONTHS.indexOf(text.match(new RegExp(MONTH, "i"))![0].slice(0, 3).toLowerCase()) + 1;
  const day = text.replace(/20\d\d/, "").match(/\d{1,2}/)![0];
  return `${String(month).padStart(2, "0")}-${day.padStart(2, "0")}`;
}

/** The name as the tracker has it, and without its tail: "Product photo retouching — 24 shots" is often shortened. */
function names(tasks: string[]): string[] {
  const all = tasks.flatMap((t) => [t, t.split(/\s+[—–(]/)[0]]).filter((t) => t.length > 5);
  return [...new Set(all)].sort((a, b) => b.length - a.length).map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
}

/** A draft's text with its task names in bold and its dates marked: coral for a missed one, teal for the rest.
 *  Only on screen. What gets sent is the plain text. */
export function Marked({ text, tasks, facts }: { text: string; tasks: string[]; facts: TaskFact[] }) {
  const missed = new Set(facts.filter((f) => f.days_late && f.due).map((f) => f.due!.slice(5)));
  const find = new RegExp(`(${[...names(tasks), DATE].join("|")})`, "gi");
  const isDate = new RegExp(`^(?:${DATE})$`, "i");
  const mark = (line: string): ReactNode[] => line.split(find).map((part, i) =>
    i % 2 === 0 ? part
      : isDate.test(part) ? <span key={i} className={`mark ${missed.has(monthDay(part)) ? "mark-late" : ""}`}>{part}</span>
      : <strong key={i} className="font-bold">{part}</strong>);
  return (
    <div className="message" data-testid="message">
      {text.split(/\n{2,}/).map((p, i) => <p key={i}>{mark(p)}</p>)}
    </div>
  );
}
