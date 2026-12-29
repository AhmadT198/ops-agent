"use client";

import { AnimatePresence, motion } from "motion/react";
import { useEffect, useId, useRef, useState } from "react";
import { api, ApiError, KIND_LABEL, type Proposal, type TaskFact } from "@/lib/api";
import { Spinner } from "./CheckMark";
import { DiffView } from "./DiffView";
import { HoldButton } from "./HoldButton";
import { Icon } from "./Icon";
import { Marked } from "./Marked";
import { useToast } from "./Toast";
import { glide } from "./glide";
import { SOFT } from "./Unfold";

/** Take the keyboard without the browser jumping there: the page glides instead. */
const focusStill = (el: HTMLElement | null) => el?.focus({ preventScroll: true });

type Mode = "view" | "edit" | "reject";

const MAX_BODY = 4000;
const MAX_REASON = 500;

/** What is wrong with a task, or when it is due. The first thing that applies. */
function state(f: TaskFact | undefined): { text: string; tone: "late" | "check" | "" } {
  if (!f) return { text: "", tone: "" };
  if (f.done) return { text: "Done", tone: "" };
  if (f.days_late) return { text: `${f.days_late} day${f.days_late === 1 ? "" : "s"} late`, tone: "late" };
  if (f.check) return { text: "Check date", tone: "check" };
  if (f.no_owner) return { text: "No owner", tone: "check" };
  if (!f.due) return { text: "No date", tone: "" };
  return { text: `Due ${new Date(f.due + "T12:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" })}`, tone: "" };
}

/** The server puts what a person must check in front of the reason, one line each. Set them apart, so they can't be skimmed over. */
function splitReason(reason: string): [string[], string] {
  const lines = reason.split("\n");
  const n = lines.findIndex((l) => !/^Check (?:the date|before sending): /.test(l));
  return n < 0 ? [lines, ""] : [lines.slice(0, n), lines.slice(n).join("\n")];
}

export function ProposalCard({
  p, rows, facts, onChange, onConflict,
}: {
  p: Proposal;
  rows: Record<string, string>[];
  facts: TaskFact[];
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
  const text = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const reasonBox = useRef<HTMLInputElement>(null);
  const buttons = useRef<HTMLElement>(null);
  const whyBox = useRef<HTMLDivElement>(null);
  const prev = useRef<Mode>("view");
  // keyboard focus follows the mode: the control that had it disappears on every switch
  // and the page glides to what changed, where the browser's own focus would jump
  useEffect(() => {
    const was = prev.current;
    prev.current = mode;
    if (was === mode) return;
    if (mode === "edit") box.current?.focus({ preventScroll: true });
    else if (mode === "reject") reasonBox.current?.focus({ preventScroll: true });
    else ((was === "edit" ? editBtn.current : rejectBtn.current) ?? article.current)?.focus({ preventScroll: true });
    if (!buttons.current) return; // decided: the page moves on by itself
    if (mode === "edit") glide.reveal(() => text.current, () => buttons.current);
    else if (was === "edit") glide.finish(() => text.current, () => buttons.current); // saved: approving it comes next
    else glide.reveal(() => buttons.current);
  }, [mode]);
  const decided = p.status !== "pending";
  const edited = p.body_current !== p.body_original;
  const invalid = !draft.trim() || draft.trim().length > MAX_BODY;
  const evidence = rows.filter((r) => p.task_ids.includes(r.ID)).map((r) => ({ r, ...state(facts.find((f) => f.id === r.ID)) }));
  const [checks, because] = splitReason(p.reason);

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

  function toggleWhy() {
    if (why) {
      glide.expect(); // closed: back to the whole draft
      glide.land(() => article.current?.parentElement);
    } else {
      // the reason together with the buttons, or at least the one to approve, so nobody has to scroll to decide
      glide.reveal(() => whyBox.current, () => buttons.current, () => buttons.current?.querySelector("button"));
    }
    setWhy(!why);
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
      className="draft relative outline-none [overflow-wrap:anywhere]" data-testid={`proposal-${p.kind}`} data-status={p.status}>
      <header className="draft-top px-6 py-4 sm:px-9">
        <div className="flex flex-wrap justify-between gap-x-4 text-[15px]">
          <span>{p.kind === "task_note" ? "Internal note" : KIND_LABEL[p.kind]} to</span>
          <span role="status" className="font-medium">
            {p.status === "pending" && "Waiting for approval"}
            {p.status === "approved" && <span className="inline-flex items-center gap-2 text-white"><Spinner /> Approved · sending</span>}
            {p.status === "failed" && <span className="text-white">Approved · couldn&apos;t be sent</span>}
            {p.status === "closed" && "Closed · the run didn't finish"}
            {p.status === "sent" && <span className="text-white">✓ Sent</span>}
            {p.status === "rejected" && "Rejected"}
          </span>
        </div>
        <div className="mt-0.5 flex flex-wrap items-baseline gap-x-4 gap-y-0.5">
          <p className="text-[1.7rem] font-bold tracking-[-0.03em] leading-[1.15] text-white">{p.to_name || "The ops lead"}</p>
          <p className="text-[15px]">{p.to_email || "Stays inside the team"}</p>
        </div>
      </header>
      <div className="px-6 pt-5 pb-6 sm:px-9">
      <h2 className="text-[1.6rem] font-bold tracking-[-0.03em] leading-[1.15]">{p.kind === "task_note" ? p.subject.replace(/^Note: /, "") : p.subject}</h2>
      {edited && <p className="mt-2.5"><span className="chip">Edited · v{p.version}</span></p>}

      <div ref={text} className="mt-4">
        {mode === "edit" ? (
          <div className="space-y-4">
            <textarea
              ref={box}
              className="field min-h-64 !p-4 leading-relaxed block"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              aria-label="Edit draft"
              aria-describedby={`${ids}-count`}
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
          <Marked text={p.body_current} tasks={rows.map((r) => r.Task ?? "")} facts={facts} />
        )}
      </div>

      {/* what a person must check is never behind a click */}
      {checks.length > 0 && (
        <div className="mt-6 space-y-2">
          {checks.map((check) => (
            <p key={check} className="flex items-start gap-2.5 font-semibold text-warn" data-testid="must-check"><span className="mt-0.5"><Icon name="triangle-alert" size={20} /></span> {check}</p>
          ))}
        </div>
      )}
      {(because || evidence.length > 0) && (
        <div ref={whyBox} className="mt-4 border-y border-line" data-testid="why">
          <button className="w-full min-h-[52px] flex items-center justify-between gap-4 text-left font-bold" aria-expanded={why} aria-controls={`${ids}-why`}
            onClick={toggleWhy}>
            Why this draft
            <span className={`text-muted transition-transform duration-300 ${why ? "rotate-180" : ""}`}><Icon name="chevron-down" size={22} /></span>
          </button>
          <AnimatePresence initial={false}>
            {why && (
              <motion.div id={`${ids}-why`} initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }}
                transition={{ duration: 0.45, ease: SOFT }} className="overflow-hidden">
                <p className="max-w-[62ch] pb-3">
                  {because.split(/([\w]+-\d+)/).map((x, i) => (i % 2 ? <span key={i} className="whitespace-nowrap">{x}</span> : x)) /* keeps "T-103" on one line */}
                </p>
                {evidence.length > 0 && (
                  <ul className="pb-1" data-testid="evidence">
                    {evidence.map(({ r, text, tone }) => (
                      <li key={r.ID} className="py-2 border-t border-line">
                        <p className="flex justify-between gap-4">
                          <span className="font-semibold">{r.Task}</span>
                          <span className={`shrink-0 ${tone === "late" ? "font-bold text-accent-text" : tone ? "font-bold text-warn" : "text-muted"}`}>{text}</span>
                        </p>
                        <p className="mt-0.5 text-[15px] text-muted">
                          <span className="whitespace-nowrap">{r.ID}</span> · {r.Owner || "Nobody"} · {r.Due ? `tracker says “${r.Due}”` : "no due date"} · {r.Status || "no status"}
                        </p>
                      </li>
                    ))}
                  </ul>
                )}
              </motion.div>
            )}
          </AnimatePresence>
        </div>
      )}

      {p.decision && (
        <p className="mt-4 text-[15px] text-muted">
          {p.decision.decision === "approve" ? "Approved" : "Rejected"} by {p.decision.actor} via {p.decision.source}
          {p.decision.reason && <> · “{p.decision.reason}”</>}
        </p>
      )}

      {!decided && (
        <footer ref={buttons} className="mt-5 flex flex-wrap items-center gap-2.5">
          {mode === "reject" ? (
            <form className="contents" onSubmit={(e) => { e.preventDefault(); if (!busy) reject(); }}>
              <input
                ref={reasonBox}
                className="field flex-1 min-w-56"
                placeholder="Why? (optional, the agent learns from this)"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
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
                <button className="btn btn-quiet max-sm:-ml-[1.15rem]" onClick={() => { glide.reveal(() => buttons.current); setTryBreak(true); }} data-testid="try-break">Try to break it</button>
              )}
              {p.kind !== "task_note" && tryBreak && (
                <label className="basis-full mt-1 min-h-11 w-fit flex items-center gap-2.5 text-[15px] text-muted cursor-pointer select-none">
                  <input type="checkbox" checked={crash} onChange={(e) => setCrash(e.target.checked)} ref={focusStill} className="w-5 h-5 shrink-0 accent-[var(--held)]" data-testid="simulate-crash" />
                  Crash the app right after it sends this email
                </label>
              )}
            </>
          )}
        </footer>
      )}
      </div>
    </motion.article>
  );
}
