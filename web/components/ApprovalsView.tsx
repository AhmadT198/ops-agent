"use client";

import Link from "next/link";
import { LoadError } from "./LoadError";
import { ProposalCard } from "./ProposalCard";
import { PageHead } from "./PageHead";
import { SummaryCard } from "./SummaryCard";
import { useDrafts } from "./useDrafts";

export function ApprovalsView() {
  const { items, rows, facts, summary, error, busy, load, onChange, pending: waiting } = useDrafts();
  const pending = waiting.length;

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
        <SummaryCard s={summary} cta={{ href: `/runs?id=${summary.run_id}`, label: "Open trace" }} />
      )}
      <div className="space-y-6">
        {items?.map((p) => <ProposalCard key={p.id} p={p} rows={rows} facts={facts} onChange={onChange}
          onConflict={load} />)}
      </div>
    </div>
  );
}
