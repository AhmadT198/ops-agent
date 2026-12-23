"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import type { Proposal, RunSummary } from "@/lib/api";
import { LoadError } from "./LoadError";
import { OutboxList, useOutbox } from "./OutboxView";
import { ProposalCard } from "./ProposalCard";
import { SummaryCard } from "./SummaryCard";
import { useDrafts } from "./useDrafts";

const LINGER_MS = 1300; // long enough to see what your click did before the next draft comes up

/** What comes after a run, on the same page: decide the drafts one at a time, then see each one go out once.
 *  Give it the run's id as `key`, so a new run starts it afresh. */
export function Guide({ run }: { run: RunSummary }) {
  const { items, rows, summary, error, busy, load, onChange, pending } = useDrafts();
  const [just, setJust] = useState<string | null>(null); // the draft decided a moment ago, still on top
  const stack = useRef<HTMLDivElement>(null);
  const after = useRef<HTMLDivElement>(null);
  const moveFocus = useRef(false);

  useEffect(() => {
    if (!just) return;
    const t = setTimeout(() => {
      // the button that was pressed is about to go: take the keyboard along, but not from somewhere else on the page
      const at = document.activeElement;
      moveFocus.current = !at || at === document.body || !!stack.current?.contains(at);
      setJust(null);
    }, LINGER_MS);
    return () => clearTimeout(t);
  }, [just]);

  const shown = items?.find((p) => p.id === just) ?? pending[0];
  const shownId = shown?.id;
  useEffect(() => {
    if (!moveFocus.current) return;
    moveFocus.current = false;
    (stack.current?.querySelector("article") ?? after.current)?.focus({ preventScroll: true });
  }, [shownId]);

  const s = summary?.run_id === run.run_id ? summary : run;
  const decided = items?.filter((p) => p.status !== "pending" && p.id !== shownId) ?? [];
  const approved = items?.filter((p) => p.decision?.decision === "approve") ?? [];
  const rejected = decided.filter((p) => p.status === "rejected").length;
  const behind = Math.min(2, pending.filter((p) => p.id !== shownId).length);
  const allDone = !!items && !shown;

  return (
    <div className="space-y-6">
      <div ref={after} tabIndex={-1} className="outline-none">
        <SummaryCard s={s} compact={!allDone && s.status === "awaiting_approval"}
          cta={s.status === "complete" ? { href: `/runs?id=${s.run_id}`, label: "Open trace" } : undefined}>
          {pending.length > 1 && <Link className="btn btn-quiet max-sm:-ml-[1.15rem]" href="/approvals">See them all at once</Link>}
        </SummaryCard>
      </div>
      {error && <LoadError message={error} busy={busy} onRetry={load} />}
      {shown && (
        <div ref={stack} className="stack max-w-3xl mx-auto" data-behind={behind} data-testid="stack">
          {behind > 1 && <i style={{ top: 0, transform: "scale(.93)" }} aria-hidden />}
          {behind > 0 && <i style={{ top: behind > 1 ? 14 : 0, transform: "scale(.965)" }} aria-hidden />}
          <ProposalCard key={shown.id} p={shown} rows={rows} onConflict={load}
            onChange={(np: Proposal) => { if (np.status !== "pending") setJust(np.id); return onChange(np); }} />
        </div>
      )}
      {approved.some((p) => p.id !== just) && (
        <Sent runId={run.run_id} rejected={rejected} watch={approved.map((p) => p.id + p.status).join()} />
      )}
    </div>
  );
}

function Sent({ runId, rejected, watch }: { runId: string; rejected: number; watch: string }) {
  const outbox = useOutbox();
  const { load } = outbox;
  // another draft was approved, or one arrived: look again
  useEffect(() => {
    const t = setTimeout(load, 0);
    return () => clearTimeout(t);
  }, [watch, load]);
  const items = outbox.data?.items.filter((o) => o.run_id === runId) ?? [];
  if (!items.length) return outbox.error ? <LoadError message={outbox.error} busy={outbox.busy} onRetry={load} /> : null;
  return (
    <section className="card" data-testid="sent-once">
      <div className="px-6 pt-6 sm:px-8 sm:pt-7">
        <h2 className="heading">Sent once</h2>
        <p className="text-muted mt-1.5">
          Press Retry send on an email that has gone out: nothing is sent twice.
          {rejected > 0 && ` ${rejected} rejected draft${rejected === 1 ? " was" : "s were"} not sent.`}
        </p>
      </div>
      <OutboxList items={items} load={load} />
    </section>
  );
}
