"use client";

import { AnimatePresence, motion } from "motion/react";
import { useEffect, useId, useRef, useState } from "react";
import { api, ApiError, KIND_LABEL, type Proposal } from "@/lib/api";
import { Spinner } from "./CheckMark";
import { DiffView } from "./DiffView";
import { useToast } from "./Toast";

type Mode = "view" | "edit" | "reject";

const MAX_BODY = 4000;
const MAX_REASON = 500;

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
  const ids = useId();
  const editBtn = useRef<HTMLButtonElement>(null);
  const rejectBtn = useRef<HTMLButtonElement>(null);
  const article = useRef<HTMLElement>(null);
  const prev = useRef<Mode>("view");
  // keyboard focus follows the mode: the control that had it disappears on every switch
  useEffect(() => {
    if (prev.current !== "view" && mode === "view") {
      const back = prev.current === "edit" ? editBtn.current : rejectBtn.current;
      (back ?? article.current)?.focus({ preventScroll: true });
    }
    prev.current = mode;
  }, [mode]);
  const decided = p.status !== "pending";
  const edited = p.body_current !== p.body_original;
  const invalid = !draft.trim() || draft.trim().length > MAX_BODY;
  const evidence = rows.filter((r) => p.task_ids.includes(r.ID));

  async function act(fn: () => Promise<Proposal>, done: string, detail?: string | ((np: Proposal) => string)) {
    setBusy(true);
    try {
      const np = await fn();
      onChange(np);
      setMode("view");
      toast({ title: done, detail: typeof detail === "function" ? detail(np) : detail });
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
      (np) =>
        !np.outbox
          ? "Saved. Sending is delayed and will start by itself."
          : crash
            ? "Moved to the outbox. The worker will crash mid-send, then recover."
            : "Moved to the outbox.",
    );
  const reject = () =>
    act(() => api.decide(p.id, { decision: "reject", version: p.version, reason: reason.trim() || undefined }), "Rejected",
      reason.trim() ? "The agent will learn from your reason on the next run." : undefined);
  const save = () => act(() => api.edit(p.id, draft, p.version), "Draft saved", `Version ${p.version + 1}`);

  return (
    <motion.article ref={article} tabIndex={-1} layout className="card p-6 sm:p-7 outline-none [overflow-wrap:anywhere]" data-testid={`proposal-${p.kind}`} data-status={p.status}>
      <header className="flex flex-wrap items-center gap-2">
        <span className={`chip ${p.kind === "stakeholder_update" ? "!border-accent/40 !text-accent" : ""}`}>{KIND_LABEL[p.kind]}</span>
        {p.task_ids.map((t) => (
          <span key={t} className="chip tabular">{t}</span>
        ))}
        {edited && <span className="chip">Edited · v{p.version}</span>}
        <span className="ml-auto text-sm">
          {p.status === "pending" && <span className="text-muted">Waiting for approval</span>}
          {p.status === "approved" && <span className="text-accent-text">Approved · sending</span>}
          {p.status === "failed" && <span className="text-warn">Approved · couldn&apos;t be sent</span>}
          {p.status === "closed" && <span className="text-faint">Closed · the run didn&apos;t finish</span>}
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
        {evidence.length > 0 && <button className="text-sm text-accent-text mt-1" onClick={() => setWhy((v) => !v)} aria-expanded={why} aria-controls={`${ids}-why`}>
          {why ? "Hide evidence" : "Show evidence"}
        </button>}
        <AnimatePresence>
          {why && (
            <motion.ul id={`${ids}-why`} initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }}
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
              aria-describedby={`${ids}-count`}
              autoFocus
              data-testid="edit-box"
            />
            <p id={`${ids}-count`} className={`text-xs tabular ${draft.trim().length > MAX_BODY ? "text-warn" : "text-faint"}`}>
              {draft.trim().length.toLocaleString("en-US")} / {MAX_BODY.toLocaleString("en-US")} characters
              {draft.trim().length > MAX_BODY && " · too long to save"}
            </p>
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
            <form className="contents" onSubmit={(e) => { e.preventDefault(); if (!busy) reject(); }}>
              <input
                className="flex-1 min-w-56 bg-surface-2 rounded-control px-4 py-2.5 text-sm outline-none focus:ring-2 ring-accent"
                placeholder="Why? (optional, the agent learns from this)"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                autoFocus
                maxLength={MAX_REASON}
                aria-label="Reason for rejecting (optional)"
                onKeyDown={(e) => e.key === "Escape" && setMode("view")}
                data-testid="reject-reason"
              />
              <button type="button" className="btn btn-quiet" onClick={() => setMode("view")} disabled={busy}>Cancel</button>
              <button type="submit" className="btn btn-primary !bg-text !text-bg" disabled={busy} data-testid="confirm-reject">
                {busy && <Spinner />} Reject draft
              </button>
            </form>
          ) : (
            <>
              <button className="btn btn-primary" onClick={approve} disabled={busy || (mode === "edit" && invalid)} data-testid="approve">
                {busy && <Spinner />} {mode === "edit" ? "Save & approve" : "Approve"}
              </button>
              {mode === "edit" ? (
                <>
                  <button className="btn btn-ghost" onClick={save} disabled={busy || invalid || draft === p.body_current}>Save draft</button>
                  <button className="btn btn-quiet" onClick={() => { setDraft(p.body_current); setMode("view"); }} disabled={busy}>Cancel</button>
                </>
              ) : (
                <>
                  <button ref={editBtn} className="btn btn-ghost" onClick={() => { setDraft(p.body_current); setMode("edit"); }} disabled={busy} data-testid="edit">Edit</button>
                  <button ref={rejectBtn} className="btn btn-quiet" onClick={() => setMode("reject")} disabled={busy} data-testid="reject">Reject</button>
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
