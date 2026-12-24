"use client";

import { motion } from "motion/react";
import type { ReactNode } from "react";

/** One easing for everything that opens, folds away or arrives during a run: in and out, with no rush in the middle. */
export const SOFT = [0.45, 0.05, 0.4, 0.95] as const;

/** Opens to its full height, so what is below glides down instead of jumping. `inside` a card, nothing may show past the edge;
 *  a card itself needs room for its shadow. */
export function Unfold({ children, still, inside }: { children: ReactNode; still?: boolean; inside?: boolean }) {
  return (
    <motion.div initial={still ? false : { height: 0, overflow: "clip" }} animate={{ height: "auto", transitionEnd: { overflow: "visible" } }}
      transition={{ duration: 0.9, ease: SOFT }} style={{ overflowClipMargin: inside ? 0 : 48 }}>
      {children}
    </motion.div>
  );
}
