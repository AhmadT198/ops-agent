"use client";

import { AnimatePresence, motion } from "motion/react";
import { useCallback, useRef, useState, type ReactNode } from "react";
import { api, ApiError, KIND_LABEL, startRun, type DemoState, type RunSummary, type StreamEvent, type TraceEvent } from "@/lib/api";
import { Spinner } from "./CheckMark";
import { LoadError, useLoad } from "./LoadError";
import { SummaryCard } from "./SummaryCard";
import { glide } from "./glide";
import { Guide } from "./Guide";
import { Icon } from "./Icon";
import { PauseDates, useTidyDates } from "./DateBackground";
import { useToast } from "./Toast";
import { HumanCheck } from "./HumanCheck";
import { turnstileEnabled, type HumanProblem } from "./Turnstile";
import { SOFT, Unfold } from "./Unfold";

type Step = { key: string; label: string; done: boolean; kind: string };

/** A run worth summarising: it paused for approval or completed (not mid-run, not failed). */
function finished(r: RunSummary | null | undefined): r is RunSummary {
  return !!r && (r.status === "awaiting_approval" || r.status === "complete");
}

/** task id -> ISO due date, as worked out by find_overdue_tasks (code, not the model) */
type Overdue = Map<string, string>;

function overdueFrom(events: TraceEvent[]): Overdue {
  const e = events.find((x) => x.name === "find_overdue_tasks" && x.kind === "tool_end");
  const out = e?.output as { overdue?: { id: string; due: string }[] } | null;
  return new Map((out?.overdue ?? []).map((t) => [t.id, t.due]));
}

function lateness(dueIso: string, todayIso: string) {
  const days = Math.round((Date.parse(todayIso) - Date.parse(dueIso)) / 86_400_000);
  const date = new Date(dueIso + "T12:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  return `${date} · ${days} day${days === 1 ? "" : "s"} late`;
}

/** task id -> how the tracker's due date was read, from the run's trace */
type DateRead = { id: string; due: string | null; by: "code" | "ai" | null; check: boolean };

function datesFrom(events: TraceEvent[]): Map<string, DateRead> {
  const e = events.find((x) => x.name === "read_tracker" && x.kind === "tool_end");
  const out = e?.output as { dates?: DateRead[] } | null;
  return new Map((out?.dates ?? []).map((d) => [d.id, d]));
}

const plainDate = (iso: string) => new Date(iso + "T12:00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });

const PHONE_COLUMNS = ["Task", "Owner", "Due"]; // until "Show all tasks"

function addStep(xs: Step[], e: TraceEvent): Step[] {
  // a tool result replaces its "…ing" line, so the list reads like a calm log
  const last = xs[xs.length - 1];
  if (e.kind === "tool_end" && last && last.kind === "tool_start" && !last.done) {
    return [...xs.slice(0, -1), { ...last, label: e.label, done: true, kind: e.kind }];
  }
  const next = xs.map((s) => (s.done ? s : { ...s, done: true }));
  return [...next, { key: `${xs.length}`, label: e.label, done: e.kind !== "tool_start", kind: e.kind }];
}

/** Has the run that took over only repeated what the list already says? (Its last line may still be under way.) */
function repeats(xs: Step[], before: Step[]) {
  return xs.length <= before.length && xs.every((s, i) => s.label === before[i].label || (!s.done && i === xs.length - 1));
}

/** The pace of the list. A recorded run, or a fast model, reports many steps in the same instant.
 *  Each line has finished arriving before the next one starts, so nothing overlaps or hurries. */
const LINE_MS = 780;
const LAST_MS = 1000; // the finished list, before it folds away
const FOLD_MS = 1300;
const ARRIVE = { height: { duration: 0.65, ease: SOFT }, opacity: { duration: 0.45, delay: 0.32, ease: "easeInOut" } } as const;

/** What changes in place fades from the old to the new. */
function Fade({ id, className, children }: { id: string; className?: string; children: ReactNode }) {
  return (
    <span className="grid">
      <AnimatePresence initial={false}>
        <motion.span key={id} initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.45, ease: "easeInOut" }}
          className={className} style={{ gridArea: "1 / 1" }}>{children}</motion.span>
      </AnimatePresence>
    </span>
  );
}

const wait = (ms: number) =>
  document.hidden || matchMedia("(prefers-reduced-motion: reduce)").matches ? Promise.resolve() : new Promise<void>((r) => setTimeout(r, ms));

export function TodayView() {
  const [state, setState] = useState<DemoState | null>(null);
  const [steps, setSteps] = useState<Step[]>([]);
  const [running, setRunning] = useState(false);
  const [summary, setSummary] = useState<RunSummary | null>(null);
  const [overdue, setOverdue] = useState<Overdue>(new Map());
  const [drafted, setDrafted] = useState<Record<string, string[]>>({}); // task id -> what the agent drafted for it
  const [dates, setDates] = useState<Map<string, DateRead>>(new Map());
  const [allTasks, setAllTasks] = useState(false); // phones start with a short list
  const [notice, setNotice] = useState<string | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [humanOk, setHumanOk] = useState(false); // passed the check already (remembered for an hour)
  const [check, setCheck] = useState(0);
  const [confirmReset, setConfirmReset] = useState(false);
  const [problem, setProblem] = useState<HumanProblem | null>(null);
  const [yourTurn, setYourTurn] = useState(false);
  const onToken = useCallback((t: string | null) => {
    setToken(t);
    if (t) setYourTurn(false);
    if (t) setProblem(null); // Cloudflare retries by itself, so a problem can clear up
  }, []);
  const [showThreads, setShowThreads] = useState(false);
  const [showSteps, setShowSteps] = useState(false);
  const toast = useToast();

  // the tracker's signature: which rows the code found overdue, and what the agent drafted for each
  const annotate = useCallback(async (runId: string) => {
    const [t, r] = await Promise.all([api.trace(runId), api.run(runId)]);
    setOverdue(overdueFrom(t.events));
    setDates(datesFrom(t.events));
    const byTask: Record<string, string[]> = {};
    for (const p of r.proposals) {
      for (const id of p.task_ids) (byTask[id] ??= []).push(`${KIND_LABEL[p.kind]} → ${p.to_name || "ops lead"}`);
    }
    setDrafted(byTask);
  }, []);

  const { error, busy, load } = useLoad(async () => {
    const s = await api.state();
    setState(s);
    setHumanOk(s.human_verified);
    if (finished(s.latest_run)) {
      setSummary(s.latest_run);
      annotate(s.latest_run.run_id).catch(() => {});
    }
  });

  // While the agent works, its newest step stays on screen. Then the steps fold away as the page moves on to the drafts:
  // only after a run started here, not on every visit.
  const guide = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLOListElement>(null);
  const progress = useRef<HTMLDivElement>(null);
  const threads = useRef<HTMLDivElement>(null);
  const allTasksBtn = useRef<HTMLButtonElement>(null);
  useTidyDates(!running && !!summary);

  async function run(recorded = false) {
    setRunning(true);
    setNotice(null);
    let started = false;
    let ended = false;
    let drafts = false;
    let shown = Promise.resolve(); // everything that arrived so far has been shown
    const waiting: StreamEvent[] = []; // arrived, not shown yet
    let lines: Step[] = [];
    let before: Step[] | null = null; // what a live run had shown when the recorded one took over
    glide.follow(() => list.current?.lastElementChild);
    try {
      const show = async (e: StreamEvent) => {
        waiting.shift();
        if (e.type === "trace") {
          if (!e.label) return;
          lines = addStep(lines, e);
          if (e.name === "find_overdue_tasks" && e.kind === "tool_end") setOverdue(overdueFrom([e]));
          if (before && repeats(lines, before)) return; // it is on screen already
          const next = waiting[0];
          // its result is already here: show that line once, finished, instead of changing it a moment later
          if (e.kind === "tool_start" && next?.type === "trace" && next.kind === "tool_end" && next.label) return;
          before = null;
          setSteps(lines);
          await wait(LINE_MS);
        } else if (e.type === "done") {
          setSteps((xs) => xs.map((s) => ({ ...s, done: true })));
          await wait(LAST_MS);
          setSummary(e);
          annotate(e.run_id).catch(() => {});
        } else if (e.type === "notice") {
          // the recorded run takes over and starts from the beginning: carry on from the lines they share
          setNotice(e.message);
          before = lines;
          lines = [];
        } else if (e.type === "error") toast({ title: "The run failed", detail: e.message, tone: "warn" });
      };
      await startRun(recorded ? null : token, (e) => {
        if (!started) {
          // clear the last run only once this one really starts: it may be refused
          started = true;
          setSteps([]);
          setSummary(null);
          setOverdue(new Map()); setDates(new Map());
          setDrafted({});
        }
        if (e.type === "done" || e.type === "error") ended = true;
        if (e.type === "done" && finished(e)) drafts = true;
        waiting.push(e);
        shown = shown.then(() => show(e));
      }, recorded).finally(() => shown);
      setSteps((xs) => xs.map((s) => ({ ...s, done: true })));
      if (!recorded) setHumanOk(true); // a recorded run proves nothing about the visitor
      if (!ended) throw new ApiError("The connection was lost before the run finished. Run it again.", 0);
    } catch (err) {
      const e = err as ApiError;
      setSteps((xs) => xs.map((s) => ({ ...s, done: true })));
      toast({ title: started ? "The run stopped" : "Couldn't start the run", detail: e.message, tone: "warn" });
      if (recorded) return; // it used no token, so the check stays as it was
      if (e.status === 400) setHumanOk(false); // the hour-long pass ran out: ask for a new check
      if (e.status !== 429) newCheck();
    } finally {
      setRunning(false);
      if (drafts) glide.land(() => guide.current, "top"); // and on to the first draft, once it is there
      else glide.stop();
    }
  }

  /** A check's token works once. Put up a fresh widget so the next Run now has one to use. */
  function newCheck() {
    setToken(null);
    setProblem(null);
    setYourTurn(false);
    setCheck((n) => n + 1);
  }

  async function reset() {
    setConfirmReset(false);
    try {
      await api.reset();
    } catch (e) {
      toast({ title: "Couldn't reset", detail: (e as Error).message, tone: "warn" });
      return;
    }
    setSteps([]);
    setSummary(null);
    setNotice(null);
    setOverdue(new Map()); setDates(new Map());
    setDrafted({});
    await load();
    toast({ title: "Demo reset", detail: "Fresh sample data, empty outbox.", tone: "neutral" });
  }

  const unverified = turnstileEnabled && !token && !humanOk;
  // /state hands out the visitor's sandbox cookie. A run sent before it arrives would get a second
  // sandbox, and its drafts would be in the one the browser doesn't keep.
  const noSandbox = !state;
  const annotated = !running && Object.keys(drafted).length > 0;
  // on a phone: the tasks that are late or whose date someone has to check, or the first three before a run has found any
  const brief = (id: string, i: number) => (overdue.size ? overdue.has(id) || !!dates.get(id)?.check : i < 3);
  const today = state ? new Date(state.today + "T12:00:00").toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" }) : "";

  return (
    <div className="space-y-6">
      <section className="card max-w-[640px] px-6 py-8 sm:px-11 sm:pt-12 sm:pb-10">
        <div className="flex items-center justify-between gap-3 min-h-6">
          <p className="text-muted">{today}</p>
          <PauseDates />
        </div>
        <h1 className="mt-2 text-[clamp(2.2rem,4.7vw,3.6rem)] font-[650] tracking-[-0.04em] leading-[1.04]">
          Hand the busywork to AI. Keep the final say.
        </h1>
        <p className="text-lg text-muted mt-5 max-w-[30em]">
          The agent reads your project tracker and client emails, spots what needs attention, and writes the updates and
          follow-ups. Nothing goes out until you approve it.
        </p>
        <div className="mt-7 flex flex-wrap items-center gap-2">
          <button
            className="btn btn-primary !px-7 !text-lg min-h-[58px] min-w-44"
            onClick={() => run()}
            disabled={running || unverified || noSandbox}
            data-testid="run-now"
          >
            {running ? <><Spinner /> Running…</> : (noSandbox && !error) || (unverified && !problem && !yourTurn) ? <><Spinner /> Getting ready…</> : <><Icon name="play" /> Run now</>}
          </button>
          {confirmReset ? (
            <>
              <button className="btn btn-ghost" onClick={reset} autoFocus data-testid="confirm-reset">Clear everything</button>
              <button className="btn btn-quiet" onClick={() => setConfirmReset(false)}>Keep it</button>
            </>
          ) : (
            // nothing to lose on an unused demo, so nothing to confirm
            <button className="btn btn-quiet" onClick={() => (state?.latest_run || summary ? setConfirmReset(true) : reset())} disabled={running || noSandbox}>
              Reset demo
            </button>
          )}
        </div>
        <HumanCheck key={check} passed={!unverified} skip={humanOk} problem={problem} yourTurn={yourTurn} onYourTurn={setYourTurn} onToken={onToken} onProblem={setProblem}
          onRetry={newCheck} onRecorded={() => run(true)} busy={running || noSandbox} />
        <AnimatePresence initial={false}>
          {steps.length > 0 && (running || showSteps || !summary) && (
            <motion.div ref={progress} initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} transition={{ duration: 0.65, ease: SOFT }}
              // after a run it folds slowly, because the page is moving on to the drafts at the same time
              exit={{ opacity: 0, height: 0, transition: { duration: running ? FOLD_MS / 1000 : 0.65, ease: SOFT } }} className="overflow-hidden" data-testid="progress">
              <h2 className="label mt-7 mb-2.5">{running ? "What the agent is doing" : "What the agent did"}</h2>
              <ol ref={list}>
                <AnimatePresence initial={false}>
                {steps.map((s, i) => (
                  <motion.li key={s.key} initial={running && i > 0 && { opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }}
                    transition={ARRIVE} className="overflow-hidden">
                    <div className="flex items-start gap-3 pb-1.5">
                      <Fade id={`${s.done}`} className={`w-4 h-6 grid place-items-center shrink-0 ${s.done ? "text-good" : ""}`}>
                        {s.done ? <Icon name="check" size={16} /> : <Spinner />}
                      </Fade>
                      <Fade id={s.label} className={s.done ? "text-text" : "text-muted"}>{s.label}</Fade>
                    </div>
                  </motion.li>
                ))}
                </AnimatePresence>
              </ol>
            </motion.div>
          )}
        </AnimatePresence>
        {summary && !running && steps.length > 0 && (
          <Unfold inside>
            <button className="btn btn-quiet -ml-4 mt-3" onClick={(e) => { if (showSteps) glide.close(e.currentTarget); else glide.open(e.currentTarget, () => progress.current); setShowSteps(!showSteps); }} aria-expanded={showSteps}>
              {showSteps ? "Hide" : "Show"} the {steps.length} steps the agent took
            </button>
          </Unfold>
        )}
      </section>

      {error && !running && <LoadError message={error} busy={busy} onRetry={load} />}

      {state && !state.budget_left && !notice && (
        <div className="card px-5 py-4 text-muted">
          Today&apos;s live AI budget is used up, so <b className="text-text">Run now</b> replays a recorded run. The approvals,
          outbox and trace are still fully live.
        </div>
      )}
      {notice && <Unfold><div className="card px-6 py-4 text-muted" role="status">{notice}</div></Unfold>}

      {state?.latest_run?.status === "failed" && !summary && !running && steps.length === 0 && (
        <SummaryCard s={state.latest_run} cta={{ href: `/runs?id=${state.latest_run.run_id}`, label: "Open trace" }} />
      )}
      {summary && !running && (
        <div ref={guide}><Guide key={summary.run_id} run={summary} arriving={steps.length > 0} /></div>
      )}

      {state && (
        <section className="card px-3 py-6 sm:px-6 sm:py-8">
          <div className="flex flex-wrap items-baseline justify-between gap-x-4 px-3">
            <h2 className="heading">The tracker it reads</h2>
            <span className="text-muted">{state.sheet.project}</span>
          </div>
          <p className="text-muted mt-2 mb-4 px-3 max-w-[75ch]">
            Sample data, messy on purpose. Late = the due date has passed and it isn&apos;t done.
          </p>
          <div className="overflow-x-auto">
            <table role="table" className="w-full text-[15px] block lg:table" data-testid="sheet">
              <thead role="rowgroup" className="sr-only lg:not-sr-only lg:table-header-group">
                <tr role="row" className="text-left text-faint">
                  {state.sheet.columns.map((c) => (
                    <th key={c} role="columnheader" className="font-medium px-3 py-3 border-b border-line whitespace-nowrap">{c}</th>
                  ))}
                  {annotated && <th role="columnheader" className="font-medium px-3 py-3 border-b border-line whitespace-nowrap text-accent-text">Agent drafted</th>}
                </tr>
              </thead>
              <tbody role="rowgroup" className="block lg:table-row-group">
                {state.sheet.rows.map((r, i) => (
                  <tr key={r.ID} role="row" className={`${allTasks || brief(r.ID, i) ? "block" : "hidden"} lg:table-row px-3 py-3 lg:p-0 border-b border-line last:border-0 transition-colors duration-700 ${overdue.has(r.ID) ? "bg-accent-soft" : ""}`}>
                    {state.sheet.columns.map((c) => (
                      <td key={c} role="cell" className={`flex lg:table-cell gap-3 py-0.5 lg:px-3 lg:py-3 align-top ${!r[c] || !(allTasks || PHONE_COLUMNS.includes(c)) ? "max-lg:hidden" : ""} ${c === "Task" ? "font-medium" : "text-muted"} ${c === "ID" ? "tabular whitespace-nowrap" : ""}`}>
                        <span className="lg:hidden w-16 shrink-0 text-faint font-normal" aria-hidden>{c}</span>
                        <div className="min-w-0">
                        {r[c] || <span className="text-faint">—</span>}
                        {c === "Due" && overdue.has(r.ID) && (
                          <div className="text-sm font-semibold text-accent-text mt-1 whitespace-nowrap" title={`Read by code from “${r[c] || "?"}”`}>
                            {lateness(overdue.get(r.ID)!, state.today)}
                          </div>
                        )}
                        {c === "Due" && !overdue.has(r.ID) && r[c] && dates.get(r.ID)?.due && (
                          <div className="text-sm text-faint mt-1" data-testid="date-read">
                            {plainDate(dates.get(r.ID)!.due!)}{dates.get(r.ID)!.by === "ai" && " · read by AI"}
                          </div>
                        )}
                        {c === "Due" && dates.get(r.ID)?.check && (
                          <div className="text-sm font-semibold text-accent-text mt-1" data-testid="date-check">Can&apos;t read this date. Please check it.</div>
                        )}
                        </div>
                      </td>
                    ))}
                    {annotated && (
                      <td role="cell" className={`flex lg:table-cell gap-3 py-0.5 lg:px-3 lg:py-3 align-top ${!drafted[r.ID] || !allTasks ? "max-lg:hidden" : ""}`}>
                        <span className="lg:hidden w-16 shrink-0 text-accent-text" aria-hidden>Drafted</span>
                        <div>
                        {(drafted[r.ID] ?? []).map((d) => <div key={d}>{d}</div>)}
                        {!drafted[r.ID] && <span className="text-faint">—</span>}
                        </div>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <button className="btn btn-quiet mt-3 lg:hidden" ref={allTasksBtn} onClick={() => { if (allTasks) glide.reveal(() => allTasksBtn.current); setAllTasks(!allTasks); }} aria-expanded={allTasks} data-testid="all-tasks">
            {allTasks ? "Show fewer tasks" : `Show all ${state.sheet.rows.length} tasks`}
          </button>
          <button className="btn btn-quiet mt-3 max-w-full whitespace-normal" onClick={(e) => { if (showThreads) glide.close(e.currentTarget); else glide.open(e.currentTarget, () => threads.current); setShowThreads(!showThreads); }} aria-expanded={showThreads}>
            {showThreads ? "Hide" : "Show"} {state.sheet.threads.length} email threads the agent reads
          </button>
          <AnimatePresence>
            {showThreads && (
              <motion.div ref={threads} initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="grid sm:grid-cols-3 gap-4 mt-3 px-3">
                {state.sheet.threads.map((t) => (
                  <div key={t.id} className="panel p-5">
                    <div className="font-semibold">{t.subject}</div>
                    {t.messages.map((m, i) => (
                      <div key={i} className="mt-3 text-[15px]">
                        <div className="text-sm text-faint">{m.sender} · {new Date(m.sent_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })}</div>
                        <p className="text-muted mt-0.5">{m.body}</p>
                      </div>
                    ))}
                  </div>
                ))}
              </motion.div>
            )}
          </AnimatePresence>
        </section>
      )}
    </div>
  );
}
