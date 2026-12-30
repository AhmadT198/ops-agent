"use client";

import Link from "next/link";
import { AnimatePresence, motion } from "motion/react";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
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

/** A long text in a box of its own: the scrollbar always shows, and the text fades at the bottom while there is more. */
function ScrollBox({ label, children }: { label: string; children: ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  const [more, setMore] = useState(false);
  const look = useCallback(() => {
    const el = box.current;
    if (el) setMore(el.scrollHeight - el.clientHeight - el.scrollTop > 4);
  }, []);
  useEffect(() => {
    const seen = new ResizeObserver(look); // also runs once at the start
    if (box.current) seen.observe(box.current);
    return () => seen.disconnect();
  }, [look]);
  return (
    <div ref={box} onScroll={look} data-more={more || undefined} tabIndex={0} role="group" aria-label={label}
      className="scroll-box mt-1 max-h-96 overflow-auto space-y-4 pr-3">
      {children}
    </div>
  );
}

type Prompt = { from: string; text: string };

/** JSON as indented "name: value" lines, without brackets and quotes. */
function lines(v: unknown, pad = ""): string {
  if (Array.isArray(v)) {
    if (!v.length) return `${pad}none`;
    if (v.every((x) => x === null || typeof x !== "object")) return pad + v.join(", ");
    return v.map((x) => lines(x, pad)).join("\n\n");
  }
  if (v === null || typeof v !== "object") return pad + String(v ?? "none").replaceAll("\n", `\n${pad}`);
  return Object.entries(v).map(([k, x]) => {
    const name = pad + k.replaceAll("_", " ");
    const nested = x !== null && typeof x === "object" && Object.keys(x).length > 0
      && !(Array.isArray(x) && x.every((y) => y === null || typeof y !== "object"));
    if (nested || (typeof x === "string" && x.includes("\n"))) return `${name}:\n${lines(x, `${pad}  `)}`;
    return `${name}: ${lines(x)}`;
  }).join("\n");
}

/** A message the model was sent, made readable. Anything that isn't JSON stays exactly as it was. */
function readable(text: string): string {
  try {
    return lines(JSON.parse(text));
  } catch {
    return text.replace(/<(\w+)>\n([\s\S]*?)\n<\/\1>/g, (all, tag: string, json: string) => {
      try {
        return `${tag.replaceAll("_", " ").toUpperCase()}\n${lines(JSON.parse(json))}`;
      } catch {
        return all;
      }
    });
  }
}

/** What each model step read. Runs saved before the prompt was kept get it from the tool results just before the step. */
function promptOf(e: TraceEvent, all: TraceEvent[]): { history: number; prompt: Prompt[] } {
  const saved = (e.input ?? {}) as { history?: number; prompt?: Prompt[]; messages?: number };
  if (saved.prompt) return { history: saved.history ?? 0, prompt: saved.prompt };
  const before = all.filter((x) => x.seq < e.seq);
  const last = before.findLastIndex((x) => x.kind === "llm");
  const since = before.slice(last + 1);
  const results = since.filter((x) => x.kind === "tool_end" || (x.kind === "error" && x.label.startsWith("Rejected draft")));
  const prompt = last < 0
    ? [{ from: "app", text: "Today's data: the people, the project tracker and the client emails.\nPrepare today's drafts." }]
    : results.length
      ? results.map((x) => ({ from: x.name, text: JSON.stringify(x.output) }))
      : since.filter((x) => x.name === "coverage_check").map((x) => ({ from: "app", text: x.label }));
  return { history: last < 0 ? 1 : saved.messages ? saved.messages - prompt.length : saved.history ?? 0, prompt };
}

/** One AI reply: how much history was loaded, the latest prompt in full, and what the model decided. */
function ModelDetail({ e, all }: { e: TraceEvent; all: TraceEvent[] }) {
  const { history, prompt } = promptOf(e, all);
  const said = (e.output ?? {}) as { tool_calls?: string[]; text?: string; tokens?: { input_tokens?: number; output_tokens?: number } | null };
  const calls = said.tool_calls ?? [];
  const { input_tokens: tin, output_tokens: tout } = said.tokens ?? {};
  return (
    <>
      <div className="panel p-4 md:col-span-2" data-testid="model-read">
        <p className="text-[15px] text-muted">{history} {history === 1 ? "message" : "messages"} from the chat history loaded</p>
        <b className="block text-[15px] mt-3">Latest prompt</b>
        <ScrollBox label="Latest prompt">
          {prompt.map((m, i) => (
            <div key={i}>
              {m.from !== "app" && <p className="text-sm text-muted">Result of <span className="font-mono">{m.from}</span></p>}
              <p className="text-[15px] whitespace-pre-wrap [overflow-wrap:anywhere]">{readable(m.text)}</p>
            </div>
          ))}
        </ScrollBox>
      </div>
      <div className="text-[15px] panel p-4 md:col-span-2 [overflow-wrap:anywhere]" data-testid="model-decided">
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
                            {e.kind === "llm" ? <ModelDetail e={e} all={trace.events} /> : <>
                            {e.input != null && <pre className="text-[13px] panel scroll-box p-4 overflow-auto max-h-80 whitespace-pre-wrap [overflow-wrap:anywhere]"><b className="block text-faint mb-1">input</b>{JSON.stringify(e.input, null, 2)}</pre>}
                            {e.output != null && <pre className="text-[13px] panel scroll-box p-4 overflow-auto max-h-80 whitespace-pre-wrap [overflow-wrap:anywhere]"><b className="block text-faint mb-1">output</b>{JSON.stringify(e.output, null, 2)}</pre>}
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
