"use client";

import { useEffect, useRef, useState } from "react";
import { api, type Proposal, type RunSummary, type TaskFact } from "@/lib/api";
import { useLoad } from "./LoadError";

/** The latest run's drafts, kept up to date while the run is going or an approved one is being sent. */
export function useDrafts() {
  const [items, setItems] = useState<Proposal[] | null>(null);
  const [rows, setRows] = useState<Record<string, string>[]>([]);
  const [summary, setSummary] = useState<RunSummary | null>(null);

  const [facts, setFacts] = useState<TaskFact[]>([]);
  const factsOf = useRef(""); // the run they belong to: they don't change once it has read the tracker

  const { error, busy, load } = useLoad(async () => {
    // one after the other: on a first visit /state hands out the sandbox the drafts are looked up in
    const st = await api.state();
    const ps = await api.approvals();
    const latest = st.latest_run;
    // drafts are only decidable once their run has paused for approval
    const ready = latest && (latest.status === "awaiting_approval" || latest.status === "complete");
    setItems(ready ? ps.filter((p) => p.run_id === latest.run_id) : []);
    setRows(st.sheet.rows);
    if (ready && factsOf.current !== latest.run_id) {
      const id = latest.run_id;
      // the drafts can be decided without them, so nobody waits for these and a failure isn't shown
      api.trace(id).then((t) => {
        const out = t.events.find((e) => e.name === "read_tracker" && e.kind === "tool_end")?.output as { dates?: TaskFact[] } | null | undefined;
        setFacts(out?.dates ?? []);
        factsOf.current = id;
      }).catch(() => {});
    }
    setSummary(latest);
  });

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

  return { items, rows, facts, summary, error, busy, load, onChange, pending: items?.filter((p) => p.status === "pending") ?? [] };
}
