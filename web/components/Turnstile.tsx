"use client";

import { useEffect, useRef } from "react";

declare global {
  interface Window {
    turnstile?: { render: (el: HTMLElement, opts: Record<string, unknown>) => string; reset: (id?: string) => void };
  }
}

const SITE_KEY = process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY;

/** Cloudflare Turnstile (only when a site key is configured). */
export function Turnstile({ onToken, onError, skip }: { onToken: (t: string | null) => void; onError: () => void; skip?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!SITE_KEY || skip || !ref.current) return;
    const el = ref.current;
    const render = () => {
      if (!window.turnstile || el.childElementCount) return;
      window.turnstile.render(el, {
        sitekey: SITE_KEY,
        appearance: "interaction-only",
        callback: (t: string) => onToken(t),
        "expired-callback": () => onToken(null),
        "error-callback": () => {
          onToken(null);
          onError();
        },
      });
    };
    let gone = false;
    const ready = () => !gone && render();
    if (window.turnstile) render();
    else {
      const s = document.createElement("script");
      s.src = "https://challenges.cloudflare.com/turnstile/v0/api.js";
      s.async = true;
      s.onload = ready;
      s.onerror = onError;
      document.head.appendChild(s);
    }
    return () => {
      gone = true;
    };
  }, [onToken, onError, skip]);
  return SITE_KEY && !skip ? <div ref={ref} /> : null;
}

export const turnstileEnabled = Boolean(SITE_KEY);
