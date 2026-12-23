"use client";

import { useEffect, useRef } from "react";

declare global {
  interface Window {
    turnstile?: {
      render: (el: HTMLElement, opts: Record<string, unknown>) => string;
      remove: (id?: string) => void;
    };
  }
}

const SITE_KEY = process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY;

/** Why the check didn't pass. Only "refused" is a verdict; the rest are worth another try. */
export type HumanProblem = "load" | "connection" | "refused" | "setup";

// https://developers.cloudflare.com/turnstile/troubleshooting/client-side-errors/error-codes/
function problem(code: string): HumanProblem {
  if (code.startsWith("6")) return "refused";
  if (code.startsWith("11")) return "setup"; // site key or domain
  return "connection"; // 200xxx and 300xxx: the challenge couldn't start, hung or crashed
}

/** Cloudflare Turnstile (only when a site key is configured). Remount it (change `key`) to try again. */
export function Turnstile({ onToken, onProblem, onInteractive, skip }: {
  onToken: (t: string | null) => void;
  onProblem: (p: HumanProblem) => void;
  onInteractive: (on: boolean) => void; // Cloudflare is showing its checkbox, waiting for the visitor
  skip?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!SITE_KEY || skip || !ref.current) return;
    const el = ref.current;
    let gone = false;
    let id: string | undefined;
    const render = () => {
      if (gone || !window.turnstile || id) return;
      id = window.turnstile.render(el, {
        sitekey: SITE_KEY,
        appearance: "interaction-only",
        size: el.clientWidth < 300 ? "compact" : "normal", // the normal box is 300 px wide, more than a small phone has
        callback: (t: string) => !gone && onToken(t),
        "expired-callback": () => !gone && onToken(null),
        "before-interactive-callback": () => !gone && onInteractive(true),
        "after-interactive-callback": () => !gone && onInteractive(false),
        "error-callback": (code?: string | number) => {
          if (gone) return true;
          onToken(null);
          onProblem(problem(String(code ?? "")));
          return true; // handled here: the page says what happened. Cloudflare keeps retrying by itself.
        },
      });
    };
    if (window.turnstile) render();
    else {
      const s = document.createElement("script");
      s.src = "https://challenges.cloudflare.com/turnstile/v0/api.js";
      s.async = true;
      s.onload = render;
      s.onerror = () => {
        s.remove();
        if (!gone) onProblem("load");
      };
      document.head.appendChild(s);
    }
    return () => {
      gone = true;
      if (id) window.turnstile?.remove(id);
    };
  }, [onToken, onProblem, onInteractive, skip]);
  return SITE_KEY && !skip ? <div ref={ref} /> : null;
}

export const turnstileEnabled = Boolean(SITE_KEY);
