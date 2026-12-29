"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { glide } from "./glide";
import { LoadError } from "./LoadError";
import { ProposalCard } from "./ProposalCard";
import { NextStep } from "./NextStep";
import { PageHead } from "./PageHead";
import { SummaryCard } from "./SummaryCard";
import { useDrafts } from "./useDrafts";

export function ApprovalsView() {
  const { items, rows, facts, summary, error, busy, load, onChange, pending: waiting } = useDrafts();
  const pending = waiting.length;
  const done = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [just, setJust] = useState<string | null>(null); // decided a moment ago: go on to the next one that waits
  const next = items?.slice(items.findIndex((p) => p.id === just)).find((p) => p.status === "pending")?.id ?? waiting[0]?.id;
  useEffect(() => {
    if (!just) return;
    const t = setTimeout(() => {
      setJust(null);
      if (next) glide.land(() => list.current?.querySelector(`[data-draft="${next}"]`));
      else glide.land(() => done.current, "top"); // all decided: what came of it, and where to go now
    }, 1000); // long enough to see that it worked
    return () => clearTimeout(t);
  }, [just, next]);

  return (
    <div className="space-y-6">
      <PageHead title="Approvals">
          {items === null
            ? error ? "" : "Loading…"
            : items.length === 0
              ? summary?.status === "running"
                ? "The agent is still drafting. Drafts appear here when the run finishes."
                : summary?.status === "failed"
                  ? "The last run didn't finish, so there's nothing to approve. Run it again from Today."
                  : summary?.status === "complete"
                    ? "The last run found nothing that needed a draft."
                    : "No drafts yet."
              : pending
                ? `${pending} draft${pending > 1 ? "s" : ""} waiting for you. Approve, edit or reject each one.`
                : items.every((p) => p.status === "closed")
                  ? "The last run didn't finish, so its drafts were closed. Run it again from Today."
                  : "All drafts decided."}
      </PageHead>
      {error && <LoadError message={error} busy={busy} onRetry={load} />}
      {items?.every((p) => p.status === "closed") && (
        <Link className="btn btn-primary" href="/">Go to today&apos;s run</Link>
      )}
      {summary && summary.status === "complete" && (
        <div ref={done} className="space-y-6">
          <SummaryCard s={summary} />
          <NextStep step={items?.some((p) => p.decision?.decision === "approve") ? "outbox" : "trace"} runId={summary.run_id} />
        </div>
      )}
      <div ref={list} className="space-y-6">
        {items?.map((p) => (
          <div key={p.id} data-draft={p.id}>
            <ProposalCard p={p} rows={rows} facts={facts} onConflict={load}
              onChange={(np) => { if (np.status !== "pending") { glide.expect(); setJust(np.id); } return onChange(np); }} />
          </div>
        ))}
      </div>
    </div>
  );
}
