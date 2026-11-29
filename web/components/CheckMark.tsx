"use client";

import { motion } from "motion/react";

export function CheckMark({ size = 44 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 44 44" aria-hidden>
      <motion.circle
        cx="22" cy="22" r="20" fill="none" stroke="var(--good)" strokeWidth="2.5"
        initial={{ pathLength: 0, opacity: 0 }} animate={{ pathLength: 1, opacity: 1 }}
        transition={{ duration: 0.6, ease: "easeOut" }}
      />
      <motion.path
        d="M13 22.5l6 6 12-13" fill="none" stroke="var(--good)" strokeWidth="2.8" strokeLinecap="round" strokeLinejoin="round"
        initial={{ pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration: 0.4, delay: 0.45, ease: "easeOut" }}
      />
    </svg>
  );
}

export function Spinner() {
  return (
    <motion.span
      className="inline-block w-3.5 h-3.5 rounded-full border-2 border-line border-t-accent"
      animate={{ rotate: 360 }}
      transition={{ repeat: Infinity, duration: 0.8, ease: "linear" }}
      aria-hidden
    />
  );
}

export function WarnMark({ size = 44 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 44 44" fill="none" stroke="var(--warn)" strokeWidth="2.6" strokeLinecap="round" aria-hidden>
      <circle cx="22" cy="22" r="20" />
      <path d="M22 12v13M22 31v.5" />
    </svg>
  );
}
