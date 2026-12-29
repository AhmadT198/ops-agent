"use client";

import { motion } from "motion/react";
import Link from "next/link";
import { Icon } from "./Icon";

/** Where to go once this part of the demo is done, so nobody is left wondering: the Outbox, then the trace, then the end. */
export function NextStep({ step, runId }: { step: "outbox" | "trace" | "end"; runId?: string }) {
  const { title, text, href, label } = {
    outbox: {
      title: "Next: try to make it send an email twice",
      text: "What you approved is in the Outbox. Send one again there and see what happens.",
      href: "/outbox", label: "Go to the Outbox",
    },
    trace: {
      title: "Next: see how the agent worked",
      text: "Every step it took and every decision you made.",
      href: runId ? `/runs?id=${runId}` : "/runs", label: "See every step",
    },
    end: {
      title: "That's the whole demo",
      text: "A messy tracker went in, checked emails came out, and nothing was sent without your say.",
      href: "/", label: "Back to the start",
    },
  }[step];
  return (
    <motion.section initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.5, delay: 0.25, ease: [0.22, 1, 0.36, 1] }}
      className="card px-6 py-5 sm:px-8 flex flex-wrap items-center gap-x-6 gap-y-4" data-testid="next-step">
      <div className="flex-1 min-w-[15rem]">
        <h2 className="heading">{title}</h2>
        <p className="text-muted mt-1">{text}</p>
      </div>
      <Link href={href} className={`btn ${step === "end" ? "btn-ghost" : "btn-primary"} max-sm:w-full`}>
        {label} {step !== "end" && <Icon name="arrow-right" />}
      </Link>
    </motion.section>
  );
}
