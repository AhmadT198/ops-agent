"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, type Proposal, type RunSummary } from "@/lib/api";
import { LoadError, useLoad } from "./LoadError";
import { ProposalCard } from "./ProposalCard";
import { SummaryCard } from "./SummaryCard";

export function ApprovalsView() {
  const [items, setItems] = useState<Proposal[] | null>(null);
  const [rows, setRows] = useState<Record<string, string>[]>([]);
  const [summary, setSummary] = useState<RunSummary | null>(null);

  const fetchAll = () => Promise.all([api.approvals(), api.state()]);
  const apply = ([ps, st]: Awaited<ReturnType<typeof fetchAll>>) => {
    const latest = st.latest_run;
    // drafts are only decidable once their run has paused for approval
    const ready = latest && (latest.status === "awaiting_approval" || latest.status === "complete");
    setItems(ready ? ps.filter((p) => p.run_id === latest.run_id) : []);
    setRows(st.sheet.rows);
    setSummary(st.latest_run);
  };

  const { error, busy, load } = useLoad(() => fetchAll().then(apply));

  // opened mid-run (e.g. from another tab): check back until the drafts are ready
  useEffect(() => {
    if (summary?.status !== "running") return;
    const t = setTimeout(load, 2000);
    return () => clearTimeout(t);
  }, [summary, load]);

  // while a send is in flight, poll gently until the outbox settles
  useEffect(() => {
    if (!items?.some((p) => p.status === "approved")) return;
    const t = setTimeout(load, 1500);
    return () => clearTimeout(t);
  }, [items, load]);

  const onChange = async (np: Proposal) => {
    setItems((xs) => xs?.map((p) => (p.id === np.id ? np : p)) ?? null);
    // the draft is already saved; a failed refresh of the summary must not look like a failed save
    await api.state().then((st) => setSummary(st.latest_run)).catch(() => {});
  };

  const pending = items?.filter((p) => p.status === "pending").length ?? 0;

  return (
    <div className="space-y-8">
      <div>
        <h1 className="text-4xl font-semibold tracking-tight">Approvals</h1>
        <p className="text-lg text-muted mt-2">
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
        </p>
      </div>
      {error && <LoadError message={error} busy={busy} onRetry={load} />}
      {items?.every((p) => p.status === "closed") && (
        <Link className="btn btn-primary" href="/">Go to today&apos;s run</Link>
      )}
      {summary && summary.status === "complete" && (
        <SummaryCard s={summary} cta={{ href: `/runs?id=${summary.run_id}`, label: "Open trace" }} />
      )}
      <div className="space-y-6">
        {items?.map((p) => <ProposalCard key={p.id} p={p} rows={rows} onChange={onChange}
          onConflict={load} />)}
      </div>
    </div>
  );
}
