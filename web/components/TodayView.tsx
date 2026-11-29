"use client";

import { AnimatePresence, motion } from "motion/react";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError, KIND_LABEL, startRun, type DemoState, type RunSummary, type TraceEvent } from "@/lib/api";
import { Spinner } from "./CheckMark";
import { LoadError, useLoad } from "./LoadError";
import { SummaryCard } from "./SummaryCard";
import { useToast } from "./Toast";
import { Turnstile, turnstileEnabled, type HumanProblem } from "./Turnstile";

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

const HUMAN_PROBLEM: Record<HumanProblem, string> = {
  load: "Cloudflare's bot check couldn't be downloaded. An ad blocker, a VPN or a weak connection can cause that.",
  connection: "Cloudflare's bot check didn't finish. This is usually a weak or slow connection, and trying again often works.",
  refused: "Cloudflare couldn't confirm this browser is used by a person. Another browser, or turning off a VPN, usually helps.",
  setup: "The bot check isn't set up correctly for this address. That's a problem on our side.",
};

export function TodayView() {
  const [state, setState] = useState<DemoState | null>(null);
  const [steps, setSteps] = useState<Step[]>([]);
  const [running, setRunning] = useState(false);
  const [summary, setSummary] = useState<RunSummary | null>(null);
  const [overdue, setOverdue] = useState<Overdue>(new Map());
  const [drafted, setDrafted] = useState<Record<string, string[]>>({}); // task id -> what the agent drafted for it
  const [notice, setNotice] = useState<string | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [humanOk, setHumanOk] = useState(false); // passed the check already (remembered for an hour)
  const [check, setCheck] = useState(0);
  const [confirmReset, setConfirmReset] = useState(false);
  const [problem, setProblem] = useState<HumanProblem | null>(null);
  // the bot check is usually invisible and instant; only explain it if it takes a while
  const [slowCheck, setSlowCheck] = useState(false);
  useEffect(() => {
    if (!turnstileEnabled) return;
    const t = setTimeout(() => setSlowCheck(true), 2500);
    return () => clearTimeout(t);
  }, []);
  const onToken = useCallback((t: string | null) => {
    setToken(t);
    if (t) setProblem(null); // Cloudflare retries by itself, so a problem can clear up
  }, []);
  const [showThreads, setShowThreads] = useState(false);
  const [showSteps, setShowSteps] = useState(false);
  const toast = useToast();

  // the tracker's signature: which rows the code found overdue, and what the agent drafted for each
  const annotate = useCallback(async (runId: string) => {
    const [t, r] = await Promise.all([api.trace(runId), api.run(runId)]);
    setOverdue(overdueFrom(t.events));
    const byTask: Record<string, string[]> = {};
    for (const p of r.proposals) {
      for (const id of p.task_ids) (byTask[id] ??= []).push(`${KIND_LABEL[p.kind]} → ${p.to_name.split(" ")[0] || "ops lead"}`);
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

  const onTrace = (e: TraceEvent) => {
    if (!e.label) return;
    setSteps((xs) => {
      // a tool result replaces its "…ing" line, so the list reads like a calm log
      const last = xs[xs.length - 1];
      if (e.kind === "tool_end" && last && last.kind === "tool_start" && !last.done) {
        return [...xs.slice(0, -1), { ...last, label: e.label, done: true, kind: e.kind }];
      }
      const next = xs.map((s) => (s.done ? s : { ...s, done: true }));
      return [...next, { key: `${e.seq}`, label: e.label, done: e.kind !== "tool_start", kind: e.kind }];
    });
    if (e.name === "find_overdue_tasks" && e.kind === "tool_end") {
      setOverdue(overdueFrom([e]));
    }
  };

  async function run() {
    setRunning(true);
    setNotice(null);
    let started = false;
    let ended = false;
    try {
      await startRun(token, (e) => {
        if (!started) {
          // clear the last run only once this one really starts: it may be refused
          started = true;
          setSteps([]);
          setSummary(null);
          setOverdue(new Map());
          setDrafted({});
        }
        if (e.type === "done" || e.type === "error") ended = true;
        if (e.type === "trace") onTrace(e);
        else if (e.type === "done") {
          setSummary(e);
          annotate(e.run_id).catch(() => {});
        }
        else if (e.type === "notice") {
          // a fallback to the recorded run starts its steps over
          setNotice(e.message);
          setSteps([]);
          setOverdue(new Map());
          setDrafted({});
        }
        else if (e.type === "error") toast({ title: "The run failed", detail: e.message, tone: "warn" });
      });
      setSteps((xs) => xs.map((s) => ({ ...s, done: true })));
      setHumanOk(true);
      if (!ended) throw new ApiError("The connection was lost before the run finished. Run it again.", 0);
    } catch (err) {
      const e = err as ApiError;
      setSteps((xs) => xs.map((s) => ({ ...s, done: true })));
      toast({ title: started ? "The run stopped" : "Couldn't start the run", detail: e.message, tone: "warn" });
      if (e.status === 400) setHumanOk(false); // the hour-long pass ran out: ask for a new check
      if (e.status !== 429) newCheck();
    } finally {
      setRunning(false);
    }
  }

  /** A check's token works once. Put up a fresh widget so the next Run now has one to use. */
  function newCheck() {
    setToken(null);
    setProblem(null);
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
    setOverdue(new Map());
    setDrafted({});
    await load();
    toast({ title: "Demo reset", detail: "Fresh sample data, empty outbox.", tone: "neutral" });
  }

  const annotated = !running && Object.keys(drafted).length > 0;
  const today = state ? new Date(state.today + "T12:00:00").toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" }) : "";

  return (
    <div className="space-y-10">
      <section className="flex flex-col sm:flex-row sm:items-end gap-6">
        <div className="flex-1">
          <p className="text-sm text-muted">{today}</p>
          <h1 className="text-4xl sm:text-5xl font-semibold tracking-tight mt-1">Today&apos;s ops run</h1>
          <p className="text-lg text-muted mt-3 max-w-2xl">
            The agent reads the project tracker and recent email threads, then drafts client updates and follow-ups.
            Nothing is sent without your click.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {confirmReset ? (
            <>
              <button className="btn btn-quiet" onClick={() => setConfirmReset(false)}>Keep it</button>
              <button className="btn btn-ghost" onClick={reset} autoFocus data-testid="confirm-reset">Clear everything</button>
            </>
          ) : (
            // nothing to lose on an unused demo, so nothing to confirm
            <button className="btn btn-quiet" onClick={() => (state?.latest_run || summary ? setConfirmReset(true) : reset())} disabled={running}>
              Reset demo
            </button>
          )}
          <button
            className="btn btn-primary px-6 py-3 text-base"
            onClick={run}
            disabled={running || (turnstileEnabled && !token && !humanOk)}
            data-testid="run-now"
          >
            {running ? <><Spinner /> Running…</> : "Run now"}
          </button>
        </div>
      </section>
      <Turnstile key={check} onToken={onToken} onProblem={setProblem} skip={humanOk} />
      {turnstileEnabled && !humanOk && !token && problem && (
        <div className="card px-5 py-4 flex flex-wrap items-center gap-x-4 gap-y-2" role="status" data-testid="human-problem">
          <p className="flex-1 min-w-60 text-sm text-muted">{HUMAN_PROBLEM[problem]}</p>
          <button className="btn btn-ghost" onClick={newCheck} disabled={running}>Try the check again</button>
          <a className="text-sm text-accent-text" href="/video">Watch the video instead</a>
        </div>
      )}
      {turnstileEnabled && !humanOk && !token && !problem && slowCheck && (
        <p className="text-sm text-muted -mt-6 sm:text-right" role="status">
          Run now unlocks once Cloudflare confirms you&apos;re not a bot. If a checkbox appears above, tick it.
        </p>
      )}

      {error && !running && <LoadError message={error} busy={busy} onRetry={load} />}

      {state && !state.budget_left && !notice && (
        <div className="card px-5 py-4 text-sm text-muted">
          Today&apos;s live AI budget is used up, so <b className="text-text">Run now</b> replays a recorded run. The approvals,
          outbox and trace are still fully live.
        </div>
      )}
      {notice && <div className="card px-5 py-4 text-sm text-muted" role="status">{notice}</div>}

      <AnimatePresence>
        {steps.length > 0 && (running || showSteps || !summary) && (
          <motion.section initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }} className="card p-6 overflow-hidden" data-testid="progress">
            <h2 className="text-sm font-medium text-muted mb-3">{running ? "What the agent is doing" : "What the agent did"}</h2>
            <ol className="space-y-1.5">
              {steps.map((s) => (
                <motion.li
                  key={s.key}
                  initial={{ opacity: 0, x: -6 }}
                  animate={{ opacity: 1, x: 0 }}
                  transition={{ duration: 0.25 }}
                  className="flex items-center gap-3 text-[15px]"
                >
                  {s.done ? <span className="w-3.5 text-good text-center" aria-hidden>✓</span> : <Spinner />}
                  <span className={s.done ? "text-text" : "text-muted"}>{s.label}</span>
                </motion.li>
              ))}
            </ol>
          </motion.section>
        )}
      </AnimatePresence>

      {state?.latest_run?.status === "failed" && !summary && !running && steps.length === 0 && (
        <SummaryCard s={state.latest_run} cta={{ href: `/runs?id=${state.latest_run.run_id}`, label: "Open trace" }} />
      )}
      {summary && !running && (
        <div>
          <SummaryCard
            s={summary}
            cta={summary.status === "complete" ? { href: `/runs?id=${summary.run_id}`, label: "Open trace" } : { href: "/approvals", label: "Review drafts" }}
          />
          {steps.length > 0 && (
            <button className="btn btn-quiet -ml-3 mt-3" onClick={() => setShowSteps((v) => !v)} aria-expanded={showSteps}>
              {showSteps ? "Hide" : "Show"} the {steps.length} steps the agent took
            </button>
          )}
        </div>
      )}

      {state && (
        <section className="space-y-4">
          <div className="flex items-baseline justify-between">
            <h2 className="text-xl font-semibold tracking-tight">Project tracker</h2>
            <span className="text-sm text-muted">{state.sheet.project} · read-only sample sheet</span>
          </div>
          <p className="text-sm text-muted -mt-2">
            Messy on purpose, like a real one: dates typed several ways, statuses like &ldquo;Done ✅&rdquo;, owners like
            &ldquo;Marco (freelance)&rdquo;. Which tasks are overdue is worked out in code, not guessed by the model.
          </p>
          <div className="card overflow-x-auto">
            <table role="table" className="w-full text-sm block lg:table" data-testid="sheet">
              <thead role="rowgroup" className="sr-only lg:not-sr-only lg:table-header-group">
                <tr role="row" className="text-left text-faint">
                  {state.sheet.columns.map((c) => (
                    <th key={c} role="columnheader" className="font-medium px-4 py-3 border-b border-line whitespace-nowrap">{c}</th>
                  ))}
                  {annotated && <th role="columnheader" className="font-medium px-4 py-3 border-b border-line whitespace-nowrap text-accent">Agent drafted</th>}
                </tr>
              </thead>
              <tbody role="rowgroup" className="block lg:table-row-group">
                {state.sheet.rows.map((r) => (
                  <tr key={r.ID} role="row" className={`block lg:table-row px-4 py-3 lg:p-0 border-b border-line last:border-0 transition-colors ${overdue.has(r.ID) ? "bg-accent-soft" : ""}`}>
                    {state.sheet.columns.map((c) => (
                      <td key={c} role="cell" className={`flex lg:table-cell gap-3 py-0.5 lg:px-4 lg:py-3 align-top ${!r[c] ? "hidden lg:table-cell" : ""} ${c === "Task" ? "font-medium" : "text-muted"} ${c === "ID" ? "tabular whitespace-nowrap" : ""}`}>
                        <span className="lg:hidden w-16 shrink-0 text-faint font-normal" aria-hidden>{c}</span>
                        <div className="min-w-0">
                        {r[c] || <span className="text-faint">—</span>}
                        {c === "Due" && overdue.has(r.ID) && (
                          <div className="text-xs font-medium text-accent-text mt-1 whitespace-nowrap" title={`Read by code from “${r[c] || "?"}”`}>
                            {lateness(overdue.get(r.ID)!, state.today)}
                          </div>
                        )}
                        </div>
                      </td>
                    ))}
                    {annotated && (
                      <td role="cell" className={`flex lg:table-cell gap-3 py-0.5 lg:px-4 lg:py-3 align-top lg:whitespace-nowrap ${!drafted[r.ID] ? "hidden lg:table-cell" : ""}`}>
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
          <button className="btn btn-quiet -ml-3" onClick={() => setShowThreads((v) => !v)} aria-expanded={showThreads}>
            {showThreads ? "Hide" : "Show"} {state.sheet.threads.length} email threads the agent reads
          </button>
          <AnimatePresence>
            {showThreads && (
              <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="grid sm:grid-cols-3 gap-4">
                {state.sheet.threads.map((t) => (
                  <div key={t.id} className="card p-5">
                    <div className="font-medium text-sm">{t.subject}</div>
                    {t.messages.map((m, i) => (
                      <div key={i} className="mt-3 text-sm">
                        <div className="text-xs text-faint">{m.sender} · {new Date(m.sent_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })}</div>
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
