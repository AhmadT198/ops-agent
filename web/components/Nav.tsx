"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const LINKS = [
  { href: "/", label: "Today" },
  { href: "/approvals", label: "Approvals" },
  { href: "/outbox", label: "Outbox" },
  { href: "/runs", label: "Runs & trace" },
];

export function Nav() {
  const path = usePathname();
  return (
    <header className="sticky top-0 z-30 backdrop-blur-xl bg-[color-mix(in_srgb,var(--bg)_80%,transparent)] border-b border-line">
      <nav className="max-w-5xl mx-auto px-6 h-14 flex items-center gap-8">
        <Link href="/" className="flex items-center gap-2 font-semibold tracking-tight">
          <span className="inline-block w-2.5 h-2.5 rounded-full bg-accent" aria-hidden />
          Ops Agent
        </Link>
        <ul className="flex gap-1 text-sm">
          {LINKS.map((l) => {
            const active = l.href === "/" ? path === "/" : path.startsWith(l.href);
            return (
              <li key={l.href}>
                <Link
                  href={l.href}
                  className={`px-3 py-1.5 rounded-full transition-colors ${
                    active ? "bg-surface-2 text-text" : "text-muted hover:text-text"
                  }`}
                >
                  {l.label}
                </Link>
              </li>
            );
          })}
        </ul>
        <span className="ml-auto chip hidden sm:inline-flex">Demo · sample data</span>
        <a href="https://github.com/AhmadT198/ops-agent" className="ml-auto sm:ml-0 text-sm text-muted hover:text-text">
          GitHub
        </a>
      </nav>
    </header>
  );
}
