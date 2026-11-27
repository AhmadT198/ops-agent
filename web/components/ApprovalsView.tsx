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
    const latest = st.latest_run?.run_id;
    setItems(ps.filter((p) => p.run_id === latest));
    setRows(st.sheet.rows);
    setSummary(st.latest_run);
  };

  useEffect(() => {
    fetchAll().then(apply);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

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
              ? "No drafts yet."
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
        {items?.map((p) => <ProposalCard key={p.id} p={p} rows={rows} onChange={onChange} />)}
      </div>
    </div>
  );
}
