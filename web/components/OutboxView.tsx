"use client";

import { AnimatePresence, motion } from "motion/react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api, KIND_LABEL, type OutboxItem } from "@/lib/api";
import { Spinner } from "./CheckMark";
import { LoadError, useLoad } from "./LoadError";
import { useToast } from "./Toast";

export function OutboxView() {
  const [data, setData] = useState<{ items: OutboxItem[]; duplicates: number } | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [skipped, setSkipped] = useState<string | null>(null);
  const toast = useToast();

  const { error, busy: loading, load } = useLoad(() => api.outbox().then(setData));
  useEffect(() => {
    // keep watching while something is on its way; quicker at first, then gently
    const open = data?.items.filter((o) => o.state === "queued" || o.state === "sending") ?? [];
    if (!open.length) return;
    const youngest = Math.min(...open.map((o) => Date.now() - Date.parse(o.created_at)));
    const t = setTimeout(load, youngest < 60_000 ? 1500 : 8000);
    return () => clearTimeout(t);
  }, [data, load]);

  async function retry(o: OutboxItem) {
    setBusy(o.idempotency_key);
    try {
      const r = await api.retry(o.idempotency_key);
      if (r.status === "already_sent") {
        setSkipped(o.idempotency_key);
        toast({ title: "Already sent, skipped safely", detail: "Same idempotency key, so no second email." });
        setTimeout(() => setSkipped(null), 2600);
      } else toast({ title: r.message, tone: "neutral" });
      await load();
    } catch (e) {
      toast({ title: "Couldn't retry", detail: (e as Error).message, tone: "warn" });
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="space-y-8">
      <div className="flex items-end gap-6">
        <div className="flex-1">
          <h1 className="text-4xl font-semibold tracking-tight">Outbox</h1>
          <p className="text-lg text-muted mt-2">Everything a human approved, and proof that each went out exactly once.</p>
        </div>
        {data && (
          <div className="text-right">
            <div className="text-4xl font-semibold tabular" data-testid="dup-count">{data.duplicates}</div>
            <div className="text-xs uppercase tracking-wider text-faint">duplicates</div>
          </div>
        )}
      </div>

      {error && <LoadError message={error} busy={loading} onRetry={load} />}
      {data?.items.length === 0 && (
        <div className="card p-8 text-muted">
          Nothing approved yet. <Link href="/approvals" className="text-accent">Review drafts</Link>
        </div>
      )}

      <ul className="space-y-3">
        {data?.items.map((o) => (
          <li key={o.idempotency_key} className="card p-5" data-testid="outbox-item" data-state={o.state}>
            <div className="flex flex-wrap items-center gap-3">
              <span className={`w-2 h-2 rounded-full ${o.state === "sent" ? "bg-good" : o.state === "failed" ? "bg-warn" : "bg-accent animate-pulse"}`} />
              <div className="flex-1 min-w-48 [overflow-wrap:anywhere]">
                <div className="font-medium">{o.subject}</div>
                <div className="text-sm text-muted">
                  {KIND_LABEL[o.kind]} → {o.to_name || "Ops lead"} {o.to_email && <span className="text-faint">· {o.to_email}</span>}
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-3 w-full sm:w-auto pl-5 sm:pl-0">
              <div className="text-sm text-muted tabular sm:text-right basis-full sm:basis-auto">
                {o.state === "sent" ? <span className="text-good">Sent</span>
                  : o.state === "failed" ? <span className="text-warn">Not sent</span>
                  : <span>{o.state === "queued" ? "Queued…" : "Sending…"}</span>}
                <div className="text-xs text-faint">
                  {o.deliveries} deliver{o.deliveries === 1 ? "y" : "ies"} · {o.attempts} attempt{o.attempts === 1 ? "" : "s"}
                  {o.skipped_retries > 0 && <> · {o.skipped_retries} retr{o.skipped_retries === 1 ? "y" : "ies"} skipped</>}
                </div>
              </div>
              {o.reconciled && <span className="chip" title="The worker crashed after delivering; the retry detected the delivery and did not resend.">Recovered from crash</span>}
              <button className="btn btn-ghost -ml-3 sm:ml-0" onClick={() => retry(o)} disabled={busy === o.idempotency_key} data-testid="retry-send">
                {busy === o.idempotency_key && <Spinner />} Retry send
              </button>
              <button className="btn btn-quiet" onClick={() => setOpen(open === o.idempotency_key ? null : o.idempotency_key)} aria-expanded={open === o.idempotency_key}>
                {open === o.idempotency_key ? "Hide" : "View"}
              </button>
              </div>
            </div>
            {o.state !== "sent" && o.last_error && (
              <p className="mt-3 text-sm text-muted [overflow-wrap:anywhere]">
                {o.state === "failed" ? "Gave up: " : "Last attempt: "}{o.last_error}
                {o.state === "failed" && " Retry checks for an earlier delivery before sending again."}
              </p>
            )}
            <AnimatePresence>
              {skipped === o.idempotency_key && (
                <motion.div initial={{ opacity: 0, y: -4 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }}
                  className="mt-3 text-sm text-good" data-testid="skipped-safely">
                  ✓ Already sent, skipped safely
                </motion.div>
              )}
              {open === o.idempotency_key && (
                <motion.div initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }} className="overflow-hidden">
                  <p className="mt-4 whitespace-pre-wrap [overflow-wrap:anywhere] text-[15px] leading-relaxed bg-surface-2 rounded-panel p-5">{o.body}</p>
                  <p className="mt-2 text-xs text-faint font-mono break-all">Message-ID {o.message_id} · key {o.idempotency_key.slice(0, 16)}…</p>
                </motion.div>
              )}
            </AnimatePresence>
          </li>
        ))}
      </ul>
    </div>
  );
}
