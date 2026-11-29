"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Spinner } from "./CheckMark";

/** Runs `fn` on mount. A failed load is shown, retried by itself a few times, and retryable by hand. */
export function useLoad(fn: () => Promise<unknown>) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const latest = useRef(fn);
  useEffect(() => {
    latest.current = fn;
  });
  const tries = useRef(0);

  const load = useCallback(async () => {
    setBusy(true);
    try {
      await latest.current();
      setError(null);
      tries.current = 0;
    } catch (e) {
      setError((e as Error).message || "The server can't be reached.");
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    const t = setTimeout(load, 0);
    return () => clearTimeout(t);
  }, [load]);

  useEffect(() => {
    if (!error || busy || tries.current >= 5) return;
    const t = setTimeout(() => {
      tries.current += 1;
      load();
    }, 2000 * (tries.current + 1));
    return () => clearTimeout(t);
  }, [error, busy, load]);

  return { error, busy, load };
}

export function LoadError({ message, busy, onRetry }: { message: string; busy: boolean; onRetry: () => void }) {
  return (
    <div className="card p-6 flex flex-wrap items-center gap-4" role="alert" data-testid="load-error">
      <div className="flex-1 min-w-52">
        <div className="font-medium">This page couldn&apos;t load</div>
        <p className="text-sm text-muted mt-0.5">{message}</p>
      </div>
      <button className="btn btn-primary" onClick={onRetry} disabled={busy}>
        {busy && <Spinner />} Try again
      </button>
    </div>
  );
}
