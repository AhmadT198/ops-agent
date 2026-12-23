"use client";

import { motion } from "motion/react";
import { Icon } from "./Icon";

export function CheckMark() {
  return (
    <span className="grid place-items-center w-11 h-11 rounded-full bg-ok text-on-ok shrink-0" aria-hidden>
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
        {/* Lucide "check", drawn from its short end */}
        <motion.path d="M4 12l5 5L20 6" initial={{ pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration: 0.35, delay: 0.1, ease: "easeOut" }} />
      </svg>
    </span>
  );
}

export function Spinner() {
  return (
    <motion.span
      className="inline-block w-3.5 h-3.5 rounded-full border-2 border-current border-t-transparent opacity-80"
      animate={{ rotate: 360 }}
      transition={{ repeat: Infinity, duration: 0.8, ease: "linear" }}
      aria-hidden
    />
  );
}

export function WarnMark() {
  return <span className="grid place-items-center w-11 h-11 rounded-full bg-accent-soft text-accent-text shrink-0"><Icon name="triangle-alert" size={24} /></span>;
}
