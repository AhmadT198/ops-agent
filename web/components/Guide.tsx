"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import type { Proposal, RunSummary } from "@/lib/api";
import { LoadError } from "./LoadError";
import { NextStep } from "./NextStep";
import { OutboxList, useOutbox } from "./OutboxView";
import { ProposalCard } from "./ProposalCard";
import { SummaryCard } from "./SummaryCard";
import { glide } from "./glide";
import { Unfold } from "./Unfold";
import { useDrafts } from "./useDrafts";

const LINGER_MS = 1900; // long enough for the page to go back to the top of the draft and show what your click did

/** What comes after a run, on the same page: decide the drafts one at a time, then see what was sent.
 *  Give it the run's id as `key`, so a new run starts it afresh. `arriving`: the run just finished here, so ease it in. */
export function Guide({ run, arriving }: { run: RunSummary; arriving: boolean }) {
  const { items, rows, facts, summary, error, busy, load, onChange, pending } = useDrafts();
  const [just, setJust] = useState<string | null>(null); // the draft decided a moment ago, still on top
  const stack = useRef<HTMLDivElement>(null);
  const root = useRef<HTMLDivElement>(null);
  const after = useRef<HTMLDivElement>(null);
  const moveFocus = useRef(false);
  const moveOn = useRef(arriving); // the next draft to come up is one the visitor is waiting for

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

  const loaded = !!items;
  useEffect(() => {
    if (!loaded || !moveOn.current) return;
    moveOn.current = false;
    if (shownId) glide.land(() => stack.current, "card", () => after.current);
    else glide.land(() => root.current, "top");
  }, [loaded, shownId]);

  function onDecided(np: Proposal) {
    if (np.status !== "pending") {
      setJust(np.id);
      moveOn.current = true;
      // back to the top of this draft, where it says what happened. The next one comes up in the same place.
      glide.expect();
      glide.land(() => stack.current, "card", () => after.current);
    }
    return onChange(np);
  }

  const s = summary?.run_id === run.run_id ? summary : run;
  const decided = items?.filter((p) => p.status !== "pending" && p.id !== shownId) ?? [];
  const approved = items?.filter((p) => p.decision?.decision === "approve") ?? [];
  const rejected = decided.filter((p) => p.status === "rejected").length;
  const behind = Math.min(2, pending.filter((p) => p.id !== shownId).length);
  const allDone = !!items && !shown;

  return (
    <div ref={root} className="space-y-6">
      <Unfold still={!arriving}><div ref={after} tabIndex={-1} className="outline-none">
        <SummaryCard s={s} compact={!!shown || (!allDone && s.status === "awaiting_approval")} // it grows only once the last draft is gone, or it would push that draft away
        >
          {pending.length > 1 && <Link className="btn btn-quiet max-sm:-ml-[1.15rem]" href="/approvals">See them all at once</Link>}
        </SummaryCard>
      </div></Unfold>
      {error && <LoadError message={error} busy={busy} onRetry={load} />}
      {shown && (
        <Unfold still={!arriving}><div ref={stack} className="stack max-w-3xl mx-auto" data-behind={behind} data-testid="stack">
          {behind > 1 && <i style={{ top: 0, transform: "scale(.93)" }} aria-hidden />}
          {behind > 0 && <i style={{ top: behind > 1 ? 14 : 0, transform: "scale(.965)" }} aria-hidden />}
          <ProposalCard key={shown.id} p={shown} rows={rows} facts={facts} onConflict={load} onChange={onDecided} />
        </div></Unfold>
      )}
      {allDone && s.status === "complete" && <NextStep step={approved.length ? "outbox" : "trace"} runId={s.run_id} />}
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
    <section className="card" data-testid="sent">
      <div className="px-6 pt-6 sm:px-8 sm:pt-7">
        <h2 className="heading">{items.some((o) => o.state === "sent") ? "Sent" : "Sending"}</h2>
        {rejected > 0 && <p className="text-muted mt-1.5">{rejected} rejected draft{rejected === 1 ? " was" : "s were"} not sent.</p>}
      </div>
      <OutboxList items={items} load={load} simple />
    </section>
  );
}
