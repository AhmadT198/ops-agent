"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, type Proposal, type RunSummary } from "@/lib/api";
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

  useEffect(() => {
    fetchAll().then(apply);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // opened mid-run (e.g. from another tab): check back until the drafts are ready
  useEffect(() => {
    if (summary?.status !== "running") return;
    const t = setTimeout(() => fetchAll().then(apply), 2000);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [summary]);

  // while a send is in flight, poll gently until the outbox settles
  useEffect(() => {
    if (!items?.some((p) => p.status === "approved")) return;
    const t = setTimeout(() => fetchAll().then(apply), 1500);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [items]);

  const onChange = async (np: Proposal) => {
    setItems((xs) => xs?.map((p) => (p.id === np.id ? np : p)) ?? null);
    const st = await api.state();
    setSummary(st.latest_run);
  };

  const pending = items?.filter((p) => p.status === "pending").length ?? 0;

  return (
    <div className="space-y-8">
      <div>
        <h1 className="text-4xl font-semibold tracking-tight">Approvals</h1>
        <p className="text-lg text-muted mt-2">
          {items === null
            ? "Loading…"
            : items.length === 0
              ? summary?.status === "running"
                ? "The agent is still drafting. Drafts appear here when the run finishes."
                : summary?.status === "failed"
                  ? "The last run didn't finish, so there's nothing to approve. Run it again from Today."
                  : "No drafts yet."
              : pending
                ? `${pending} draft${pending > 1 ? "s" : ""} waiting for you. Approve, edit or reject each one.`
                : "All drafts decided."}
        </p>
      </div>
      {items?.length === 0 && (
        <Link className="btn btn-primary" href="/">Go to today&apos;s run</Link>
      )}
      {summary && summary.status === "complete" && (
        <SummaryCard s={summary} cta={{ href: `/runs?id=${summary.run_id}`, label: "Open trace" }} />
      )}
      <div className="space-y-6">
        {items?.map((p) => <ProposalCard key={p.id} p={p} rows={rows} onChange={onChange}
          onConflict={() => fetchAll().then(apply).catch(() => {})} />)}
      </div>
    </div>
  );
}
