"use client";

import Link from "next/link";
import { AnimatePresence, motion } from "motion/react";
import { useCallback, useEffect, useState } from "react";
import { api, type ApiError, modelLabel, money, type RunSummary, type TraceEvent } from "@/lib/api";
import { LoadError, useLoad } from "./LoadError";
import { SummaryCard } from "./SummaryCard";

const KIND_STYLE: Record<string, { dot: string; label: string }> = {
  step: { dot: "bg-faint", label: "Step" },
  tool_start: { dot: "bg-faint", label: "Tool call" },
  tool_end: { dot: "bg-accent", label: "Tool result" },
  llm: { dot: "bg-text", label: "Model" },
  interrupt: { dot: "bg-warn", label: "Paused for a human" },
  decision: { dot: "bg-good", label: "Human decision" },
  send: { dot: "bg-good", label: "Sent" },
  skip: { dot: "bg-good", label: "Skipped safely" },
  error: { dot: "bg-warn", label: "Problem" },
};

function clip(t: string, n: number): string {
  if (t.length <= n) return t;
  const cut = t.slice(0, n);
  return cut.slice(0, Math.max(cut.lastIndexOf(" "), n - 20)).trimEnd() + "…";
}

function kindLabel(e: TraceEvent): string {
  if (e.kind === "error" && e.label.includes("trying the next model")) return "Fallback";
  if (e.kind === "error" && e.label.startsWith("Rejected draft")) return "Guardrail";
  return (KIND_STYLE[e.kind] ?? KIND_STYLE.step).label;
}

function describe(e: TraceEvent): string {
  if (e.label) return e.label;
  if (e.kind === "llm") {
    const out = e.output as { tool_calls?: string[]; text?: string } | null;
    const calls = out?.tool_calls ?? [];
    return calls.length ? `${modelLabel(e.name)} decided to call ${calls.join(", ")}` : `${modelLabel(e.name)}: “${clip(out?.text ?? "", 120)}”`;
  }
  return e.name;
}

export function RunsView() {
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [id, setId] = useState<string | null>(null);
  const [trace, setTrace] = useState<{ summary: RunSummary; events: TraceEvent[] } | null>(null);
  const [open, setOpen] = useState<number | null>(null);

  const [problem, setProblem] = useState<string | null>(null);

  const { error, busy, load } = useLoad(async () => {
    const q = new URLSearchParams(window.location.search).get("id");
    const rs = await api.runs();
    setRuns(rs);
    setId((cur) => cur ?? q ?? rs[0]?.run_id ?? null);
  });

  const fetchTrace = useCallback(async (runId: string) => {
    try {
      setTrace(await api.trace(runId));
      setProblem(null);
    } catch (e) {
      setTrace(null);
      setProblem(
        (e as ApiError).status === 404
          ? "This run no longer exists. It was cleared by Reset demo or by the nightly cleanup."
          : (e as Error).message,
      );
    }
  }, []);

  useEffect(() => {
    if (!id) return;
    window.history.replaceState(null, "", `/runs?id=${id}`);
    const t = setTimeout(() => fetchTrace(id), 0);
    return () => clearTimeout(t);
  }, [id, fetchTrace]);

  // a run still in progress (or a send still on its way) keeps adding to its trace
  useEffect(() => {
    const s = trace?.summary;
    if (!s || s.run_id !== id || !(s.status === "running" || (s.status === "complete" && s.sent < s.approved))) return;
    const t = setTimeout(() => fetchTrace(s.run_id), 3000);
    return () => clearTimeout(t);
  }, [trace, id, fetchTrace]);

  // hide tool_start rows whose tool_end follows; keeps the timeline calm
  const events = (trace?.events ?? []).filter((e) => e.kind !== "tool_start");

  return (
    <div className="grid lg:grid-cols-[240px_1fr] gap-10">
      <aside>
        <h1 className="text-2xl font-semibold tracking-tight">Runs</h1>
        {error && <div className="mt-4"><LoadError message={error} busy={busy} onRetry={load} /></div>}
        <ul className="mt-4 space-y-1">
          {runs?.length === 0 && (
            <li className="text-sm text-muted space-y-3">
              <p>No runs yet. Each run and its full trace will show up here.</p>
              <Link href="/" className="btn btn-primary">Go to today&apos;s run</Link>
            </li>
          )}
          {runs?.map((r) => (
            <li key={r.run_id}>
              <button
                onClick={() => {
                  setOpen(null);
                  setId(r.run_id);
                }}
                aria-current={id === r.run_id ? "true" : undefined}
                className={`w-full text-left px-3 py-2 rounded-control text-sm transition-colors ${id === r.run_id ? "bg-surface-2" : "hover:bg-surface-2"}`}
              >
                <div className="font-medium">{new Date(r.started_at).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })} · {r.trigger}</div>
                <div className="text-xs text-muted">{r.drafted} drafted · {r.approved} approved{r.rejected ? ` · ${r.rejected} rejected` : ""} · {r.status.replace("_", " ")}</div>
              </button>
            </li>
          ))}
        </ul>
      </aside>

      <section className="space-y-8 min-w-0">
        {problem && (
          <div className="card p-6" role="alert" data-testid="trace-problem">
            <p className="text-muted">{problem}</p>
            {runs && runs.length > 0 && runs[0].run_id !== id && (
              <button className="btn btn-ghost -ml-3 mt-2" onClick={() => setId(runs[0].run_id)}>Show the latest run</button>
            )}
          </div>
        )}
        {trace && <SummaryCard key={trace.summary.run_id + trace.summary.status} s={trace.summary} />}
        {trace && (
          <div>
            <h2 className="text-xl font-semibold tracking-tight">Trace</h2>
            <p className="text-sm text-muted mt-1">
              Every tool call, model decision and human approval in order. Click a row for its input and output.
              {" "}{trace.summary.llm_calls} model calls · {money(trace.summary.paid_cost_usd)} at paid rates.
            </p>
            <ol className="mt-6 relative border-l border-line ml-1.5" data-testid="trace">
              {events.map((e) => {
                const st = KIND_STYLE[e.kind] ?? KIND_STYLE.step;
                const hasDetail = e.input != null || e.output != null;
                return (
                  <li key={e.seq} className="ml-6 pb-5 relative" data-kind={e.kind}>
                    <span className={`absolute -left-[31px] top-1.5 w-2.5 h-2.5 rounded-full ring-4 ring-bg ${st.dot}`} />
                    <button className="text-left w-full" onClick={() => hasDetail && setOpen(open === e.seq ? null : e.seq)}
                      aria-expanded={hasDetail ? open === e.seq : undefined} disabled={!hasDetail}>
                      <div className="text-xs text-faint">
                        {kindLabel(e)}
                        {e.kind !== "step" && e.name && <> · <span className="font-mono">{modelLabel(e.name)}</span></>}
                        {e.actor && <> · {e.actor}</>}
                        {e.duration_ms != null && <> · {e.duration_ms} ms</>}
                        {" · "}{new Date(e.created_at).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit", second: "2-digit" })}
                      </div>
                      <div className={`text-[15px] [overflow-wrap:anywhere] ${e.kind === "decision" ? "font-medium" : ""}`}>{describe(e)}</div>
                    </button>
                    <AnimatePresence>
                      {open === e.seq && (
                        <motion.div initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }}
                          className="overflow-hidden">
                          <div className="mt-3 grid md:grid-cols-2 gap-3">
                            {e.input != null && <pre className="text-xs bg-surface-2 rounded-panel p-4 overflow-auto max-h-80"><b className="block text-faint mb-1">input</b>{JSON.stringify(e.input, null, 2)}</pre>}
                            {e.output != null && <pre className="text-xs bg-surface-2 rounded-panel p-4 overflow-auto max-h-80"><b className="block text-faint mb-1">output</b>{JSON.stringify(e.output, null, 2)}</pre>}
                          </div>
                        </motion.div>
                      )}
                    </AnimatePresence>
                  </li>
                );
              })}
            </ol>
          </div>
        )}
      </section>
    </div>
  );
}
