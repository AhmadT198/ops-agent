"use client";

import { useEffect, useRef, useState, type PointerEvent, type ReactNode } from "react";

const HOLD_MS = 700;

/** Approving sends an email, so a stray click must not do it: a mouse or finger has to stay down until the button fills.
 *  Sliding off cancels. The keyboard and assistive tech press it once, like any button. */
export function HoldButton({ onDone, disabled, children, testid }: { onDone: () => void; disabled: boolean; children: ReactNode; testid: string }) {
  const [holding, setHolding] = useState(false);
  const [short, setShort] = useState(false); // let go too early
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const stop = () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    setHolding(false);
  };
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);

  function start(e: PointerEvent) {
    if (e.button !== 0 || disabled) return;
    stop();
    setShort(false);
    setHolding(true);
    // `onDone` as it was when the press began: it approves the text that was on screen then
    timer.current = setTimeout(() => { stop(); onDone(); }, HOLD_MS);
  }
  function move(e: PointerEvent) {
    if (!timer.current) return;
    const r = e.currentTarget.getBoundingClientRect(); // a finger stays "on" the button it started on, so measure
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) stop();
  }

  return (
    <>
      <button
        type="button" className="btn btn-approve max-sm:w-full" data-holding={holding} data-testid={testid} disabled={disabled}
        onPointerDown={start} onPointerMove={move} onPointerLeave={stop} onPointerCancel={stop}
        onPointerUp={() => { if (timer.current) setShort(true); stop(); }}
        onClick={(e) => { if (e.detail === 0) onDone(); }}
        onContextMenu={(e) => e.preventDefault()}
      >
        {children}
        <span className="fill" aria-hidden>Keep holding…</span>
      </button>
      {short && !disabled && <span className="text-sm text-muted" role="status">Hold the button until it fills.</span>}
    </>
  );
}
