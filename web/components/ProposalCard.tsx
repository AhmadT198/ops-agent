"use client";

import { AnimatePresence, motion } from "motion/react";
import { useEffect, useId, useRef, useState } from "react";
import { api, ApiError, KIND_LABEL, type Proposal } from "@/lib/api";
import { Spinner } from "./CheckMark";
import { DiffView } from "./DiffView";
import { HoldButton } from "./HoldButton";
import { Icon } from "./Icon";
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
  const [tryBreak, setTryBreak] = useState(false);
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
            ? "The app will crash right after sending, then restart."
            : "Moved to the outbox.",
    );
  const reject = () =>
    act(() => api.decide(p.id, { decision: "reject", version: p.version, reason: reason.trim() || undefined }), "Rejected",
      reason.trim() ? "The agent will learn from your reason on the next run." : undefined);
  const save = () => act(() => api.edit(p.id, draft, p.version), "Draft saved", `Version ${p.version + 1}`);

  return (
    <motion.article ref={article} tabIndex={-1} layout="position" initial={{ opacity: 0, y: -14 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.28, ease: [0.23, 1, 0.32, 1] }}
      className="card relative p-6 sm:px-9 sm:py-8 outline-none [overflow-wrap:anywhere]" data-testid={`proposal-${p.kind}`} data-status={p.status}>
      <header className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <p className="text-muted">
          {KIND_LABEL[p.kind]} to <span className="font-semibold text-text">{p.to_name || "the ops lead (internal note)"}</span>
          {p.to_email && <span className="text-sm text-faint"> · {p.to_email}</span>}
        </p>
        <span className="sm:ml-auto text-sm font-medium" role="status">
          {p.status === "pending" && <span className="text-muted">Waiting for approval</span>}
          {p.status === "approved" && <span className="text-accent-text inline-flex items-center gap-2"><Spinner /> Approved · sending</span>}
          {p.status === "failed" && <span className="text-warn">Approved · couldn&apos;t be sent</span>}
          {p.status === "closed" && <span className="text-faint">Closed · the run didn&apos;t finish</span>}
          {p.status === "sent" && <span className="text-good">✓ Sent</span>}
          {p.status === "rejected" && <span className="text-faint">Rejected</span>}
        </span>
      </header>
      <h2 className="heading mt-1.5">{p.subject}</h2>
      {(p.task_ids.length > 0 || edited) && (
        <div className="mt-2.5 flex flex-wrap gap-2">
          {p.task_ids.map((t) => <span key={t} className="chip tabular">{t}</span>)}
          {edited && <span className="chip">Edited · v{p.version}</span>}
        </div>
      )}

      <div className="mt-5">
        {mode === "edit" ? (
          <div className="space-y-4">
            <textarea
              className="field min-h-64 !p-4 leading-relaxed block"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              aria-label="Edit draft"
              aria-describedby={`${ids}-count`}
              autoFocus
              data-testid="edit-box"
            />
            <p id={`${ids}-count`} className={`text-sm tabular ${draft.trim().length > MAX_BODY ? "text-warn" : "text-faint"}`}>
              {draft.trim().length.toLocaleString("en-US")} / {MAX_BODY.toLocaleString("en-US")} characters
              {draft.trim().length > MAX_BODY && " · too long to save"}
            </p>
            {draft !== p.body_original && (
              <div>
                <div className="label mb-2">Your changes</div>
                <DiffView before={p.body_original} after={draft} />
              </div>
            )}
          </div>
        ) : edited ? (
          <DiffView before={p.body_original} after={p.body_current} />
        ) : (
          <p className="whitespace-pre-wrap leading-relaxed max-w-[62ch]">{p.body_current}</p>
        )}
      </div>

      <div className="mt-6 pt-5 border-t border-line">
        <div className="label">Why the agent drafted this</div>
        <p className="mt-1">{p.reason}</p>
        {evidence.length > 0 && <button className="text-[15px] font-medium text-accent-text underline underline-offset-4 decoration-line py-1.5" onClick={() => setWhy((v) => !v)} aria-expanded={why} aria-controls={`${ids}-why`}>
          {why ? "Hide evidence" : "Show evidence"}
        </button>}
        <AnimatePresence>
          {why && (
            <motion.ul id={`${ids}-why`} initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }}
              className="mt-1 space-y-1 text-[15px] text-muted overflow-hidden">
              {evidence.map((r) => (
                <li key={r.ID}>
                  <span className="tabular text-text">{r.ID}</span> {r.Task} · owner “{r.Owner || "—"}” · due “{r.Due || "—"}” · {r.Status}
                </li>
              ))}
            </motion.ul>
          )}
        </AnimatePresence>
      </div>

      {p.decision && (
        <p className="mt-4 text-[15px] text-muted">
          {p.decision.decision === "approve" ? "Approved" : "Rejected"} by {p.decision.actor} via {p.decision.source}
          {p.decision.reason && <> · “{p.decision.reason}”</>}
        </p>
      )}

      {!decided && (
        <footer className="mt-6 flex flex-wrap items-center gap-2.5">
          {mode === "reject" ? (
            <form className="contents" onSubmit={(e) => { e.preventDefault(); if (!busy) reject(); }}>
              <input
                className="field flex-1 min-w-56"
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
              {mode === "edit" ? (
                <button className="btn btn-approve max-sm:w-full" onClick={approve} disabled={busy || invalid} data-testid="approve">
                  {busy ? <Spinner /> : <Icon name="check" />} Save &amp; approve
                </button>
              ) : (
                <HoldButton onDone={approve} disabled={busy} testid="approve">
                  {busy ? <Spinner /> : <Icon name="check" />} Hold to approve
                </HoldButton>
              )}
              {mode === "edit" ? (
                <>
                  <button className="btn btn-ghost" onClick={save} disabled={busy || invalid || draft === p.body_current}>Save draft</button>
                  <button className="btn btn-quiet" onClick={() => { setDraft(p.body_current); setMode("view"); }} disabled={busy}>Cancel</button>
                </>
              ) : (
                <>
                  <button ref={editBtn} className="btn btn-ghost max-sm:flex-1" onClick={() => { setDraft(p.body_current); setMode("edit"); }} disabled={busy} data-testid="edit"><Icon name="pencil" size={16} /> Edit</button>
                  <button ref={rejectBtn} className="btn btn-ghost max-sm:flex-1" onClick={() => setMode("reject")} disabled={busy} data-testid="reject"><Icon name="x" size={16} /> Reject</button>
                </>
              )}
              {p.kind !== "task_note" && !tryBreak && (
                <button className="btn btn-quiet" onClick={() => setTryBreak(true)} data-testid="try-break">Try to break it</button>
              )}
              {p.kind !== "task_note" && tryBreak && (
                <label className="basis-full mt-1 min-h-11 w-fit flex items-center gap-2.5 text-[15px] text-muted cursor-pointer select-none">
                  <input type="checkbox" checked={crash} onChange={(e) => setCrash(e.target.checked)} autoFocus className="w-5 h-5 shrink-0 accent-[var(--held)]" data-testid="simulate-crash" />
                  Crash the app right after it sends this email
                </label>
              )}
            </>
          )}
        </footer>
      )}
    </motion.article>
  );
}
