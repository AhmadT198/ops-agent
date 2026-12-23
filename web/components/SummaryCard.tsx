"use client";

import { motion } from "motion/react";
import Link from "next/link";
import type { ReactNode } from "react";
import { modelLabel, money, type RunSummary } from "@/lib/api";
import { CheckMark, Spinner, WarnMark } from "./CheckMark";
import { CountUp } from "./CountUp";
import { Icon } from "./Icon";

/** The headline has to match the run: only a run that paused for approval has drafts "ready". */
function headline(s: RunSummary): { title: string; text: string } {
  const undecided = s.drafted - s.approved - s.rejected;
  switch (s.status) {
    case "complete":
      return s.drafted === 0
        ? { title: "Nothing to do today", text: "No overdue task and no client question needed a draft." }
        : { title: "Run summary", text: "Every draft was decided by a human." };
    case "awaiting_approval":
      return {
        title: undecided === s.drafted ? "Drafts are ready for review" : `${undecided} of ${s.drafted} drafts still to decide`,
        text: undecided === s.drafted ? "Nothing has been sent. Each draft waits for your click." : "Undecided drafts are never sent.",
      };
    case "running":
      return { title: "Still drafting", text: "Drafts can be reviewed when the run finishes." };
    case "failed":
      return { title: "This run didn't finish", text: s.error ?? "Its drafts can't be approved. Run it again from Today." };
  }
}

/** `compact` leaves out the numbers, for when the drafts themselves are right below it. */
export function SummaryCard({ s, cta, compact, children }: { s: RunSummary; cta?: { href: string; label: string }; compact?: boolean; children?: ReactNode }) {
  const complete = s.status === "complete";
  const { title, text } = headline(s);
  const stats = complete
    ? [
        { n: s.drafted, label: "drafted" },
        { n: s.approved, label: "approved" },
        { n: s.rejected, label: "rejected" },
        { n: s.duplicates, label: "duplicates" },
      ]
    : [
        { n: s.drafted, label: (s.drafted === 1 ? "draft" : "drafts") + (s.status === "awaiting_approval" ? " ready" : "") },
        { n: s.duplicates, label: "duplicates" },
      ];
  return (
    <motion.section
      initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.5, ease: [0.22, 1, 0.36, 1] }}
      className={`card ${compact ? "px-6 py-5 sm:px-8" : "p-6 sm:p-8"}`} data-testid="summary-card" data-status={s.status}
    >
      <div className="flex flex-wrap items-center gap-x-5 gap-y-4">
        {s.status === "failed" ? <WarnMark /> : s.status === "running" ? <span className="p-3"><Spinner /></span> : <CheckMark />}
        <div className="flex-1 min-w-[12rem]">
          <h2 className="heading">{title}</h2>
          <p className="text-muted mt-1 break-words">
            {text}
          </p>
        </div>
        {cta && (
          <Link href={cta.href} className="btn btn-primary">
            {cta.label} <Icon name="arrow-right" />
          </Link>
        )}
        {children}
      </div>
      {!compact && <>
      <dl className={`mt-8 grid gap-6 ${complete ? "grid-cols-2 md:grid-cols-4" : "grid-cols-2"}`}>
        {stats.map((x, i) => (
          <div key={x.label}>
            <dt className="label">{x.label}</dt>
            <dd className="text-4xl font-semibold tracking-tight mt-1" data-testid={`stat-${x.label.replace(" ", "-")}`}>
              <CountUp value={x.n} delay={0.15 * i} />
            </dd>
          </div>
        ))}
      </dl>
      <div className="mt-6 pt-5 border-t border-line flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="label">Run cost</span>
        <span className="text-2xl font-semibold tracking-tight" data-testid="run-cost">
          <CountUp value={s.cost_usd} format={money} delay={0.6} />
        </span>
        <span className="text-sm text-muted">
          free tier · ≈ {money(s.paid_cost_usd)} at paid rates · {(s.input_tokens + s.output_tokens).toLocaleString()} tokens{s.model && <> · {modelLabel(s.model)}</>}
        </span>
      </div>
      </>}
    </motion.section>
  );
}
