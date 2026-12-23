"use client";

import { AnimatePresence, motion } from "motion/react";
import { useCallback, useEffect, useState } from "react";
import { Spinner } from "./CheckMark";
import { Turnstile, turnstileEnabled, type HumanProblem } from "./Turnstile";

const PROBLEM: Record<HumanProblem, string> = {
  load: "Cloudflare's bot check couldn't be downloaded. An ad blocker, a VPN or a weak connection can cause that.",
  connection: "Cloudflare's bot check didn't finish. This is usually a weak or slow connection, and trying again often works.",
  refused: "Cloudflare couldn't confirm this browser is used by a person. Another browser, or turning off a VPN, usually helps.",
  setup: "The bot check isn't set up correctly for this address. That's a problem on our side.",
};

const SHOW_MS = 1200; // the check usually passes unseen before this; don't flash a message for it
const SLOW_MS = 12_000;
const VERIFIED_MS = 1800;

/** The bot check and everything the page says about it: checking, your turn, slow, failed, verified.
 *  Remount it (change `key`) for a fresh check. */
export function HumanCheck({ passed, skip, problem, yourTurn, onToken, onProblem, onYourTurn, onRetry, onRecorded, busy }: {
  passed: boolean; // has a token, or verified earlier
  skip: boolean;
  problem: HumanProblem | null;
  yourTurn: boolean; // Cloudflare's checkbox is up, waiting for the visitor
  onToken: (t: string | null) => void;
  onProblem: (p: HumanProblem) => void;
  onYourTurn: (on: boolean) => void;
  onRetry: () => void;
  onRecorded: () => void; // the recorded run needs no check
  busy: boolean;
}) {
  const waiting = turnstileEnabled && !passed;
  const [shown, setShown] = useState(false);
  const [slow, setSlow] = useState(false);
  const [boxed, setBoxed] = useState(false); // Cloudflare has drawn its box, and leaves it there after the tick
  const onInteractive = useCallback((on: boolean) => {
    onYourTurn(on);
    if (on) { setShown(true); setBoxed(true); }
  }, [onYourTurn]);

  useEffect(() => {
    if (waiting && !problem) {
      const a = setTimeout(() => setShown(true), SHOW_MS);
      const b = setTimeout(() => setSlow(true), SLOW_MS);
      return () => { clearTimeout(a); clearTimeout(b); };
    }
    const c = setTimeout(() => { setShown(false); setSlow(false); }, VERIFIED_MS);
    return () => clearTimeout(c);
  }, [waiting, problem]);

  if (!turnstileEnabled) return null;
  const failed = waiting && !!problem;
  const step = !waiting ? "verified" : yourTurn ? "tick" : slow ? "slow" : "checking";

  return (
    <div>
      <AnimatePresence initial={false}>
        {shown && !failed && (
          <motion.div
            initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }}
            transition={{ duration: 0.25, ease: "easeOut" }}
            className="overflow-hidden" role="status" data-testid="human-check" data-step={step}
          >
            <div className="pt-4 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted">
              {step === "verified" ? <span className="w-3.5 text-good text-center" aria-hidden>✓</span>
                : step === "tick" ? <span className="w-2 h-2 rounded-full bg-accent animate-pulse" aria-hidden />
                : <Spinner />}
              {step === "verified" ? <span className="text-good">Verified. You&apos;re ready to run.</span>
                : step === "tick" ? <span className="text-text">One quick step: tick the box below.</span>
                : step === "slow" ? <span>Still checking. This is slower than usual.</span>
                : <span>Making sure you&apos;re human…</span>}
              {step === "slow" && (
                <span className="flex">
                  <button className="btn btn-quiet" onClick={onRetry} disabled={busy}>Try again</button>
                  <button className="btn btn-quiet" onClick={onRecorded} disabled={busy}>Play the recorded run</button>
                </span>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
      {/* Cloudflare draws its checkbox in here, only if it needs one */}
      <div className={boxed && !waiting && !shown ? "hidden" : boxed && !failed ? "pt-3" : ""} data-testid="cloudflare-box">
        <Turnstile onToken={onToken} onProblem={onProblem} onInteractive={onInteractive} skip={skip} />
      </div>
      {failed && (
        <div className="mt-5 panel px-5 py-4 flex flex-wrap items-center gap-x-4 gap-y-2" role="status" data-testid="human-problem">
          <p className="flex-1 min-w-60 text-sm text-muted">{PROBLEM[problem]}</p>
          <button className="btn btn-quiet" onClick={onRetry} disabled={busy}>Try the check again</button>
          <button className="btn btn-primary" onClick={onRecorded} disabled={busy} data-testid="run-recorded">Play the recorded run</button>
          <p className="basis-full text-sm text-faint">
            The recorded run needs no check: the AI&apos;s answers are saved ones, and approving, sending and the trace all work.
            Or <a className="text-accent-text" href="/video">watch the video</a>.
          </p>
        </div>
      )}
    </div>
  );
}
