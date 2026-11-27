"use client";

import { animate, useMotionValue, useTransform, motion } from "motion/react";
import { useEffect } from "react";

export function CountUp({ value, format, delay = 0 }: { value: number; format?: (n: number) => string; delay?: number }) {
  const mv = useMotionValue(0);
  const text = useTransform(mv, (v) => (format ? format(v) : Math.round(v).toString()));
  useEffect(() => {
    const c = animate(mv, value, { duration: 0.9, delay, ease: [0.22, 1, 0.36, 1] });
    return () => c.stop();
  }, [mv, value, delay]);
  return <motion.span className="tabular">{text}</motion.span>;
}
