"use client";

import { AnimatePresence, motion } from "motion/react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { api, KIND_LABEL, type OutboxItem } from "@/lib/api";
import { Spinner } from "./CheckMark";
import { LoadError, useLoad } from "./LoadError";
import { NextStep } from "./NextStep";
import { PageHead } from "./PageHead";
import { useToast } from "./Toast";
import { glide } from "./glide";

/** Anything unusual about this email, in words. `attempts` counts hand-overs to the mail provider, not retries. */
function outcome(o: OutboxItem) {
  const verb = o.kind === "task_note" ? "Saved" : "Delivered";
  const times = (n: number) => (n === 1 ? "once" : n === 2 ? "twice" : `${n} times`);
  if (o.deliveries > 1) return `${verb} ${times(o.deliveries)}`;
  if (o.state === "sent") return null;
  if (o.state === "failed") return `Tried ${times(o.attempts)}`;
  return o.attempts > 0 ? `Attempt ${o.attempts}` : null;
}

function recovery(o: OutboxItem) {
  const what = o.kind === "task_note" ? "note" : "email";
  const how = o.kind === "task_note" ? ["saving", "was already saved", "save"] : ["sending", "had already gone", "send"];
  return `The app crashed after ${how[0]}. It restarted, saw the ${what} ${how[1]}, and didn't ${how[2]} it again.`;
}

type Outbox = { items: OutboxItem[]; duplicates: number };

export function useOutbox() {
  const [data, setData] = useState<Outbox | null>(null);
  const { error, busy, load } = useLoad(() => api.outbox().then(setData));
  useEffect(() => {
    // keep watching while something is on its way; quicker at first, then gently
    const open = data?.items.filter((o) => o.state === "queued" || o.state === "sending") ?? [];
    if (!open.length) return;
    const youngest = Math.min(...open.map((o) => Date.now() - Date.parse(o.created_at)));
    const t = setTimeout(load, youngest < 60_000 ? 1500 : 8000);
    return () => clearTimeout(t);
  }, [data, load]);
  return { data, error, busy, load };
}

/** The emails, as rows for a pane. `simple` is for the home page: what went to whom, and a retry only for one that failed. */
export function OutboxList({ items, load, simple, onSkipped }: { items: OutboxItem[]; load: () => Promise<unknown>; simple?: boolean; onSkipped?: (row: Element | null) => void }) {
  const [open, setOpen] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [skipped, setSkipped] = useState<string | null>(null);
  const toast = useToast();

  async function retry(o: OutboxItem, row: Element | null) {
    setBusy(o.idempotency_key);
    try {
      const r = await api.retry(o.idempotency_key);
      if (r.status === "already_sent") {
        setSkipped(o.idempotency_key);
        onSkipped?.(row);
        setTimeout(() => setSkipped(null), 6000);
      } else toast({ title: r.message, tone: "neutral" });
      await load();
    } catch (e) {
      toast({ title: "Couldn't retry", detail: (e as Error).message, tone: "warn" });
    } finally {
      setBusy(null);
    }
  }

  return (
    <ul className="divide-y divide-line">
      {items.map((o) => (
        <li key={o.idempotency_key} className="px-6 py-5 sm:px-8" data-testid="outbox-item" data-state={o.state}>
          <div className="flex flex-wrap items-center gap-3">
            {simple && o.state === "sent" ? <span className="text-good self-start w-2"><span aria-hidden>✓</span><span className="sr-only">Sent:</span></span>
              : <span className={`w-2 h-2 rounded-full ${o.state === "sent" ? "bg-good" : o.state === "failed" ? "bg-warn" : "bg-accent motion-safe:animate-pulse"}`} />}
            <div className="flex-1 min-w-48 [overflow-wrap:anywhere]">
              <div className="font-semibold">{o.subject}</div>
              <div className="text-[15px] text-muted">
                {simple ? <>to {o.to_name || "the ops lead"}</> : <>
                  {KIND_LABEL[o.kind]} → {o.to_name || "Ops lead"} {o.to_email && <span className="text-faint">· {o.to_email}</span>}
                </>}
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-3 w-full sm:w-auto pl-5 sm:pl-0">
            <div className={`text-sm text-muted tabular sm:text-right basis-full sm:basis-auto ${simple && o.state === "sent" ? "hidden" : ""}`}>
              {o.state === "sent" ? <span className="text-good">✓ {o.kind === "task_note" ? "Saved" : "Sent"}</span>
                : o.state === "failed" ? <span className="text-warn">Not sent</span>
                : <span>{o.state === "queued" ? "Queued…" : "Sending…"}</span>}
              <div className="text-sm text-faint">
                {[outcome(o), !simple && o.skipped_retries > 0 && `${o.skipped_retries} repeat${o.skipped_retries === 1 ? "" : "s"} blocked`]
                  .filter(Boolean).join(" · ")}
              </div>
            </div>
            {(!simple || o.state === "failed") && (
              <button className="btn btn-ghost" onClick={(e) => retry(o, e.currentTarget.closest("li"))} disabled={busy === o.idempotency_key} data-testid="retry-send">
                {busy === o.idempotency_key && <Spinner />} {o.state === "sent" ? "Try sending it again" : "Retry send"}
              </button>
            )}
            <button className={`btn btn-quiet ${simple && o.state === "failed" ? "" : "max-sm:-ml-[1.15rem]"}`} onClick={(e) => {
              const row = e.currentTarget.closest("li");
              if (open === o.idempotency_key) glide.close(e.currentTarget);
              else glide.open(e.currentTarget, () => row);
              setOpen(open === o.idempotency_key ? null : o.idempotency_key);
            }} aria-expanded={open === o.idempotency_key}>
              {open === o.idempotency_key ? "Hide" : o.kind === "task_note" ? "Read note" : "Read email"}
            </button>
            </div>
          </div>
          {o.reconciled && o.state === "sent" && o.deliveries === 1 && (
            <p className="mt-3 pl-5 text-sm text-muted" data-testid="recovery">{recovery(o)}</p>
          )}
          {o.state !== "sent" && o.last_error && (
            <p className="mt-3 text-sm text-muted [overflow-wrap:anywhere]">
              {o.state === "failed" ? "Gave up: " : "Last attempt: "}{o.last_error}
              {o.state === "failed" && " Retry checks for an earlier delivery before sending again."}
            </p>
          )}
          <AnimatePresence>
            {skipped === o.idempotency_key && (
              <motion.div initial={{ opacity: 0, y: -4 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }}
                className="mt-3 pl-5 text-sm text-good" role="status" data-testid="skipped-safely">
                {o.kind === "task_note" ? "It was already saved, so nothing was saved again." : "It had already gone, so nothing was sent again."}
              </motion.div>
            )}
            {open === o.idempotency_key && (
              <motion.div initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }} className="overflow-hidden">
                <p className="mt-4 whitespace-pre-wrap [overflow-wrap:anywhere] leading-relaxed panel p-5">{o.body}</p>
                {!simple && <p className="mt-2 text-xs text-faint font-mono break-all">Message-ID {o.message_id} · key {o.idempotency_key.slice(0, 16)}…</p>}
              </motion.div>
            )}
          </AnimatePresence>
        </li>
      ))}
    </ul>
  );
}

export function OutboxView() {
  const { data, error, busy, load } = useOutbox();
  const next = useRef<HTMLDivElement>(null);
  const latest = data?.items.reduce<OutboxItem | null>((a, o) => (a && a.created_at > o.created_at ? a : o), null);
  return (
    <div className="space-y-6">
      <PageHead title="Outbox" aside={data && (
        <div>
          <div className="text-4xl font-semibold tabular" data-testid="dup-count">{data.duplicates}</div>
          <div className="label">sent twice</div>
        </div>
      )}>
        Every email you approved. None is ever sent twice, even if the app crashes. Try it: press “Try sending it again”.
      </PageHead>
      {error && <LoadError message={error} busy={busy} onRetry={load} />}
      {data?.items.length === 0 && (
        <div className="card p-8 text-muted">
          Nothing approved yet. <Link href="/approvals" className="text-accent-text underline underline-offset-4">Review drafts</Link>
        </div>
      )}
      {!!data?.items.length && <div className="card"><OutboxList items={data.items} load={load}
        onSkipped={(row) => glide.reveal(() => row, () => next.current)} /></div>}
      {latest && <div ref={next}><NextStep step="trace" runId={latest.run_id} /></div>}
    </div>
  );
}
