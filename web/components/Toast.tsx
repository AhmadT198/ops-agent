"use client";

import { AnimatePresence, MotionConfig, motion } from "motion/react";
import { createContext, useCallback, useContext, useState, type ReactNode } from "react";

type Toast = { id: number; title: string; detail?: string; tone?: "good" | "neutral" | "warn" };
const Ctx = createContext<(t: Omit<Toast, "id">) => void>(() => {});

export function useToast() {
  return useContext(Ctx);
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const push = useCallback((t: Omit<Toast, "id">) => {
    const id = Date.now() + Math.random();
    setToasts((xs) => [...xs, { ...t, id }]);
    setTimeout(() => setToasts((xs) => xs.filter((x) => x.id !== id)), t.tone === "warn" ? 7000 : 4200);
  }, []);
  return (
    <MotionConfig reducedMotion="user">
    <Ctx.Provider value={push}>
      {children}
      <div className="fixed bottom-4 inset-x-4 sm:bottom-6 sm:left-auto sm:right-6 z-50 flex flex-col gap-2 items-center sm:items-end pointer-events-none" aria-live="polite">
        <AnimatePresence>
          {toasts.map((t) => (
            <motion.div
              key={t.id}
              initial={{ opacity: 0, y: 12, scale: 0.98 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 8 }}
              transition={{ type: "spring", stiffness: 380, damping: 30 }}
              className="card !rounded-[18px] !bg-field px-5 py-3 flex items-center gap-3 min-w-72 max-w-[calc(100vw-2rem)]"
              role="status"
            >
              <span
                className={`w-2 h-2 rounded-full ${t.tone === "warn" ? "bg-warn" : t.tone === "neutral" ? "bg-faint" : "bg-good"}`}
              />
              <div>
                <div className="font-semibold">{t.title}</div>
                {t.detail && <div className="text-sm text-muted">{t.detail}</div>}
              </div>
            </motion.div>
          ))}
        </AnimatePresence>
      </div>
    </Ctx.Provider>
    </MotionConfig>
  );
}
