"use client";

import { motion } from "motion/react";
import Link from "next/link";
import { money, type RunSummary } from "@/lib/api";
import { CheckMark } from "./CheckMark";
import { CountUp } from "./CountUp";

export function SummaryCard({ s, cta }: { s: RunSummary; cta?: { href: string; label: string } }) {
  const complete = s.status === "complete";
  const stats = complete
    ? [
        { n: s.drafted, label: "drafted" },
        { n: s.approved, label: "approved" },
        { n: s.rejected, label: "rejected" },
        { n: s.duplicates, label: "duplicates" },
      ]
    : [
        { n: s.drafted, label: s.drafted === 1 ? "draft ready" : "drafts ready" },
        { n: s.duplicates, label: "duplicates" },
      ];
  return (
    <motion.section
      initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.5, ease: [0.22, 1, 0.36, 1] }}
      className="card p-6 sm:p-8" data-testid="summary-card"
    >
      <div className="flex flex-wrap items-start gap-x-5 gap-y-4">
        <CheckMark />
        <div className="flex-1 min-w-[12rem]">
          <h2 className="text-xl font-semibold tracking-tight">{complete ? "Run summary" : "Drafts are ready for review"}</h2>
          <p className="text-sm text-muted mt-1">
            {complete ? "Every draft was decided by a human." : "Nothing has been sent. Each draft waits for your click."}
          </p>
        </div>
        {cta && (
          <Link href={cta.href} className="btn btn-primary">
            {cta.label} <span aria-hidden>→</span>
          </Link>
        )}
      </div>
      <dl className={`mt-8 grid gap-6 ${complete ? "grid-cols-2 md:grid-cols-4" : "grid-cols-2"}`}>
        {stats.map((x, i) => (
          <div key={x.label}>
            <dt className="text-xs uppercase tracking-wider text-faint">{x.label}</dt>
            <dd className="text-4xl font-semibold tracking-tight mt-1" data-testid={`stat-${x.label.replace(" ", "-")}`}>
              <CountUp value={x.n} delay={0.15 * i} />
            </dd>
          </div>
        ))}
      </dl>
      <div className="mt-6 pt-5 border-t border-line flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="text-xs uppercase tracking-wider text-faint">Run cost</span>
        <span className="text-2xl font-semibold tracking-tight" data-testid="run-cost">
          <CountUp value={s.cost_usd} format={money} delay={0.6} />
        </span>
        <span className="text-sm text-muted">
          free tier · ≈ {money(s.paid_cost_usd)} at paid rates · {(s.input_tokens + s.output_tokens).toLocaleString()} tokens · {s.model}
        </span>
      </div>
    </motion.section>
  );
}
