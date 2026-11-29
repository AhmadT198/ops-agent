"use client";

import { AnimatePresence, motion } from "motion/react";
import { useState } from "react";
import { api, ApiError, KIND_LABEL, type Proposal } from "@/lib/api";
import { Spinner } from "./CheckMark";
import { DiffView } from "./DiffView";
import { useToast } from "./Toast";

type Mode = "view" | "edit" | "reject";

export function ProposalCard({
  p, rows, onChange, onConflict,
}: {
  p: Proposal;
  rows: Record<string, string>[];
  onChange: (p: Proposal) => void;
  /** someone else changed or decided this draft: fetch what it looks like now */
  onConflict: () => void;
}) {
  const [mode, setMode] = useState<Mode>("view");
  const [draft, setDraft] = useState(p.body_current);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [why, setWhy] = useState(false);
  const [crash, setCrash] = useState(false);
  const toast = useToast();
  const decided = p.status !== "pending";
  const edited = p.body_current !== p.body_original;
  const evidence = rows.filter((r) => p.task_ids.includes(r.ID));

  async function act(fn: () => Promise<Proposal>, done: string, detail?: string) {
    setBusy(true);
    try {
      const np = await fn();
      onChange(np);
      setMode("view");
      toast({ title: done, detail });
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        // keep what was typed, so a lost race doesn't also lose the edit
        if (mode !== "edit") setMode("view");
        onConflict();
      }
      toast({ title: "Not saved", detail: (e as Error).message, tone: "warn" });
    } finally {
      setBusy(false);
    }
  }

  const approve = () =>
    act(
      () => api.decide(p.id, { decision: "approve", version: p.version, body: mode === "edit" ? draft : undefined, simulate_crash: crash }),
      "Approved",
      crash ? "Moved to the outbox. The worker will crash mid-send, then recover." : "Moved to the outbox.",
    );
  const reject = () =>
    act(() => api.decide(p.id, { decision: "reject", version: p.version, reason: reason.trim() || undefined }), "Rejected",
      reason.trim() ? "The agent will learn from your reason on the next run." : undefined);
  const save = () => act(() => api.edit(p.id, draft, p.version), "Draft saved", `Version ${p.version + 1}`);

  return (
    <motion.article layout className="card p-6 sm:p-7" data-testid={`proposal-${p.kind}`} data-status={p.status}>
      <header className="flex flex-wrap items-center gap-2">
        <span className={`chip ${p.kind === "stakeholder_update" ? "!border-accent/40 !text-accent" : ""}`}>{KIND_LABEL[p.kind]}</span>
        {p.task_ids.map((t) => (
          <span key={t} className="chip tabular">{t}</span>
        ))}
        {edited && <span className="chip">Edited · v{p.version}</span>}
        <span className="ml-auto text-sm">
          {p.status === "pending" && <span className="text-muted">Waiting for approval</span>}
          {p.status === "approved" && <span className="text-accent">Approved · sending</span>}
          {p.status === "sent" && <span className="text-good">✓ Sent</span>}
          {p.status === "rejected" && <span className="text-faint">Rejected</span>}
        </span>
      </header>

      <div className="mt-4">
        <div className="text-sm text-muted">
          To <span className="text-text font-medium">{p.to_name || "Ops lead (internal note)"}</span>
          {p.to_email && <span className="text-faint"> · {p.to_email}</span>}
        </div>
        <h3 className="text-lg font-semibold tracking-tight mt-1">{p.subject}</h3>
      </div>

      <div className="mt-4">
        <div className="text-xs uppercase tracking-wider text-faint">Why the agent drafted this</div>
        <p className="text-[15px] mt-1">{p.reason}</p>
        <button className="text-sm text-accent mt-1" onClick={() => setWhy((v) => !v)}>
          {why ? "Hide evidence" : "Show evidence"}
        </button>
        <AnimatePresence>
          {why && (
            <motion.ul initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }}
              className="mt-2 space-y-1 text-sm text-muted overflow-hidden">
              {evidence.map((r) => (
                <li key={r.ID}>
                  <span className="tabular text-text">{r.ID}</span> {r.Task} · owner “{r.Owner || "—"}” · due “{r.Due || "—"}” · {r.Status}
                </li>
              ))}
            </motion.ul>
          )}
        </AnimatePresence>
      </div>

      <div className="mt-5 rounded-panel bg-surface-2 p-5">
        {mode === "edit" ? (
          <div className="space-y-4">
            <textarea
              className="w-full min-h-56 bg-surface rounded-control border border-line p-4 text-[15px] leading-relaxed outline-none focus:border-accent"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              aria-label="Edit draft"
              data-testid="edit-box"
            />
            {draft !== p.body_original && (
              <div>
                <div className="text-xs uppercase tracking-wider text-faint mb-2">Tracked changes</div>
                <DiffView before={p.body_original} after={draft} />
              </div>
            )}
          </div>
        ) : edited ? (
          <DiffView before={p.body_original} after={p.body_current} />
        ) : (
          <p className="whitespace-pre-wrap text-[15px] leading-relaxed">{p.body_current}</p>
        )}
      </div>

      {p.decision && (
        <p className="mt-4 text-sm text-muted">
          {p.decision.decision === "approve" ? "Approved" : "Rejected"} by {p.decision.actor} via {p.decision.source}
          {p.decision.reason && <> · “{p.decision.reason}”</>}
        </p>
      )}

      {!decided && (
        <footer className="mt-5 flex flex-wrap items-center gap-2">
          {mode === "reject" ? (
            <>
              <input
                className="flex-1 min-w-56 bg-surface-2 rounded-control px-4 py-2.5 text-sm outline-none focus:ring-2 ring-accent"
                placeholder="Why? (optional, the agent learns from this)"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                autoFocus
                data-testid="reject-reason"
              />
              <button className="btn btn-quiet" onClick={() => setMode("view")} disabled={busy}>Cancel</button>
              <button className="btn btn-primary !bg-text !text-bg" onClick={reject} disabled={busy} data-testid="confirm-reject">
                {busy && <Spinner />} Reject draft
              </button>
            </>
          ) : (
            <>
              <button className="btn btn-primary" onClick={approve} disabled={busy} data-testid="approve">
                {busy && <Spinner />} {mode === "edit" ? "Save & approve" : "Approve"}
              </button>
              {mode === "edit" ? (
                <>
                  <button className="btn btn-ghost" onClick={save} disabled={busy || draft === p.body_current}>Save draft</button>
                  <button className="btn btn-quiet" onClick={() => { setDraft(p.body_current); setMode("view"); }} disabled={busy}>Cancel</button>
                </>
              ) : (
                <>
                  <button className="btn btn-ghost" onClick={() => { setDraft(p.body_current); setMode("edit"); }} disabled={busy} data-testid="edit">Edit</button>
                  <button className="btn btn-quiet" onClick={() => setMode("reject")} disabled={busy} data-testid="reject">Reject</button>
                </>
              )}
              {p.kind !== "task_note" && (
                <label className="ml-auto flex items-center gap-2 text-xs text-faint cursor-pointer select-none" title="Shows the duplicate-send protection">
                  <input type="checkbox" checked={crash} onChange={(e) => setCrash(e.target.checked)} className="accent-[var(--accent)]" data-testid="simulate-crash" />
                  Simulate worker crash mid-send
                </label>
              )}
            </>
          )}
        </footer>
      )}
    </motion.article>
  );
}
