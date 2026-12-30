"use client";

import Link from "next/link";
import { AnimatePresence, motion } from "motion/react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, type ApiError, modelLabel, money, type RunSummary, type TraceEvent } from "@/lib/api";
import { LoadError, useLoad } from "./LoadError";
import { Icon, type IconName } from "./Icon";
import { NextStep } from "./NextStep";
import { SummaryCard } from "./SummaryCard";
import { glide } from "./glide";

/** Every kind of step has its own colour (globals.css), icon and name, so a run can be read at a glance. */
const KIND: Record<string, { color: string; icon: IconName; label: string }> = {
  step: { color: "var(--k-step)", icon: "list-checks", label: "Step" },
  tool_start: { color: "var(--k-tool)", icon: "wrench", label: "Tool" },
  tool_end: { color: "var(--k-tool)", icon: "wrench", label: "Tool" },
  llm: { color: "var(--k-model)", icon: "sparkles", label: "AI model" },
  interrupt: { color: "var(--k-pause)", icon: "hourglass", label: "Waits for a person" },
  decision: { color: "var(--k-human)", icon: "user-check", label: "Person" },
  send: { color: "var(--k-sent)", icon: "send", label: "Sent" },
  skip: { color: "var(--k-skip)", icon: "shield-check", label: "Repeat blocked" },
  error: { color: "var(--k-problem)", icon: "triangle-alert", label: "Problem" },
};
const DECISION_ICON: Record<string, IconName> = { reject: "user-x", edit: "user-pen" };

function clip(t: string, n: number): string {
  if (t.length <= n) return t;
  const cut = t.slice(0, n);
  return cut.slice(0, Math.max(cut.lastIndexOf(" "), n - 20)).trimEnd() + "…";
}

function kindLabel(e: TraceEvent): string {
  if (e.kind === "error" && e.label.includes("trying the next model")) return "Fallback";
  if (e.kind === "error" && e.label.startsWith("Rejected draft")) return "Guardrail";
  return (KIND[e.kind] ?? KIND.step).label;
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

/** A tool is recorded twice: what it was given when it starts, what it returned when it ends. Show one row with both. */
function withInputs(events: TraceEvent[]): TraceEvent[] {
  const given = new Map<string, unknown>(); // tool name -> the input of its call that hasn't finished
  const rows: TraceEvent[] = [];
  for (const e of events) {
    if (e.kind === "tool_start") {
      if (e.name && e.input && Object.keys(e.input as object).length) given.set(e.name, e.input);
      continue;
    }
    if (e.name && given.has(e.name) && (e.kind === "tool_end" || e.kind === "error")) {
      rows.push({ ...e, input: e.input ?? given.get(e.name) } as TraceEvent);
      given.delete(e.name);
    } else rows.push(e);
  }
  return rows;
}

const BOX = "text-[15px] panel p-4 overflow-auto max-h-80 [overflow-wrap:anywhere]";

/** One AI reply in plain words: the newest thing it read (earlier messages are only counted), and what it decided. */
function ModelDetail({ e }: { e: TraceEvent }) {
  const read = (e.input ?? {}) as { history?: number; latest?: { from: string; text: string }[]; messages?: number };
  const said = (e.output ?? {}) as { tool_calls?: string[]; text?: string; tokens?: { input_tokens?: number; output_tokens?: number } | null };
  const calls = said.tool_calls ?? [];
  const { input_tokens: tin, output_tokens: tout } = said.tokens ?? {};
  return (
    <>
      <div className={BOX} data-testid="model-read">
        <b className="block text-faint text-[13px] mb-1">What it read</b>
        {read.latest ? (
          <>
            <p className="text-muted">{read.history ? `History: ${read.history} earlier messages` : "History: none, this is the first message"}</p>
            <p className="text-muted mt-2">Latest input:</p>
            <ul className="space-y-1">
              {read.latest.map((m, i) => (
                <li key={i}>{m.from !== "app" && <span className="font-mono text-[13px]">{m.from}: </span>}{m.text}</li>
              ))}
            </ul>
          </>
        ) : <p>{read.messages ?? 0} messages. Older runs saved only the count.</p>}
      </div>
      <div className={BOX} data-testid="model-decided">
        <b className="block text-faint text-[13px] mb-1">What it decided</b>
        <p>{calls.length ? <>Call <span className="font-mono text-[13px]">{calls.join(", ")}</span></> : "No more tools to call"}</p>
        {said.text && <p className="mt-2 whitespace-pre-wrap">“{said.text}”</p>}
        {tin != null && tout != null && <p className="text-muted mt-2">{tin.toLocaleString()} tokens read, {tout.toLocaleString()} written</p>}
      </div>
    </>
  );
}

export function RunsView() {
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [id, setId] = useState<string | null>(null);
  const [trace, setTrace] = useState<{ summary: RunSummary; events: TraceEvent[] } | null>(null);
  const [open, setOpen] = useState<number | null>(null);

  const [problem, setProblem] = useState<string | null>(null);
  const detail = useRef<HTMLElement>(null);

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

  // hide tool_start rows whose tool_end follows, which keeps the timeline calm. The latest comes first.
  const events = withInputs(trace?.events ?? []).reverse();
  const recorded = events.some((e) => e.kind === "llm" && e.name.startsWith("replay"));

  return (
    <div className="grid lg:grid-cols-[270px_1fr] gap-6 items-start">
      <aside className="card p-5">
        <h1 className="heading px-3 pt-1">Runs</h1>
        {error && <div className="mt-4"><LoadError message={error} busy={busy} onRetry={load} /></div>}
        <ul className="mt-4 space-y-1">
          {runs?.length === 0 && (
            <li className="text-muted space-y-3 px-3 pb-2">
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
                  glide.reveal(() => detail.current); // on a phone it is below this list
                }}
                aria-current={id === r.run_id ? "true" : undefined}
                className={`w-full text-left px-3 py-2 rounded-control text-[15px] transition-colors ${id === r.run_id ? "bg-surface-2" : "hover:bg-surface-2"}`}
              >
                <div className="font-medium">{new Date(r.started_at).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })} · {r.trigger}</div>
                <div className="text-sm text-muted">{r.drafted} drafted · {r.approved} approved{r.rejected ? ` · ${r.rejected} rejected` : ""} · {r.status.replace("_", " ")}</div>
              </button>
            </li>
          ))}
        </ul>
      </aside>

      <section ref={detail} className="space-y-6 min-w-0">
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
          <div className="card p-6 sm:p-8">
            <h2 className="heading">Trace</h2>
            <p className="text-muted mt-1">
              Every tool call, model decision and human approval, latest first. Click a row for its input and output.
              {" "}{trace.summary.llm_calls} model calls · {money(trace.summary.paid_cost_usd)} at paid rates.
            </p>
            {recorded && (
              <p className="text-muted mt-2" data-testid="recorded-note">
                This is a recorded run: the AI&apos;s answers were saved earlier, so the agent&apos;s steps all finished within a moment of each other. In a live run each answer takes a few seconds.
              </p>
            )}
            <ol className="mt-6 relative" data-testid="trace">
              {events.map((e) => {
                const st = KIND[e.kind] ?? KIND.step;
                const human = e.kind === "decision";
                const hasDetail = e.input != null || e.output != null;
                return (
                  <li key={e.seq} data-kind={e.kind}
                    className="relative pl-12 pb-5 last:pb-0 before:absolute before:left-[15px] before:top-9 before:bottom-1 before:w-0.5 before:rounded-full before:bg-line last:before:hidden">
                    <span className="absolute left-0 top-0.5 size-8 grid place-items-center rounded-full" data-testid="mark"
                      style={{ background: st.color, color: "var(--k-icon)" }}><Icon name={(human && DECISION_ICON[e.name]) || st.icon} size={16} /></span>
                    <button className={`text-left w-full ${human ? "rounded-control px-4 py-2.5 -mt-1.5" : ""}`}
                      style={human ? { background: `color-mix(in srgb, ${st.color} 13%, transparent)` } : undefined}
                      onClick={(ev) => {
                      const row = ev.currentTarget.closest("li");
                      if (open === e.seq) glide.close(ev.currentTarget);
                      else glide.open(ev.currentTarget, () => row);
                      setOpen(open === e.seq ? null : e.seq);
                    }}
                      aria-expanded={hasDetail ? open === e.seq : undefined} disabled={!hasDetail}>
                      <div className="text-sm text-faint">
                        <span className="font-bold" style={{ color: st.color }}>{kindLabel(e)}</span>
                        {e.kind !== "step" && e.name && <> · <span className="font-mono">{modelLabel(e.name)}</span></>}
                        {e.actor && <> · {e.actor}</>}
                        {e.duration_ms != null && !(e.kind === "llm" && e.name.startsWith("replay")) && <> · {e.duration_ms} ms</>}
                        {" · "}{new Date(e.created_at).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit", second: "2-digit" })}
                      </div>
                      <div className={`[overflow-wrap:anywhere] ${human ? "font-semibold" : ""}`}>{describe(e)}</div>
                    </button>
                    <AnimatePresence>
                      {open === e.seq && (
                        <motion.div initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }}
                          className="overflow-hidden">
                          <div className="mt-3 grid md:grid-cols-2 gap-3">
                            {e.kind === "llm" ? <ModelDetail e={e} /> : <>
                            {e.input != null && <pre className="text-[13px] panel p-4 overflow-auto max-h-80 whitespace-pre-wrap [overflow-wrap:anywhere]"><b className="block text-faint mb-1">input</b>{JSON.stringify(e.input, null, 2)}</pre>}
                            {e.output != null && <pre className="text-[13px] panel p-4 overflow-auto max-h-80 whitespace-pre-wrap [overflow-wrap:anywhere]"><b className="block text-faint mb-1">output</b>{JSON.stringify(e.output, null, 2)}</pre>}
                            </>}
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
        {trace?.summary.status === "complete" && <NextStep step="end" />}
      </section>
    </div>
  );
}
