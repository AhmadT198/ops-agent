"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const LINKS: { href: string; label: string; short?: string }[] = [
  { href: "/", label: "Today" },
  { href: "/approvals", label: "Approvals" },
  { href: "/outbox", label: "Outbox" },
  { href: "/runs", label: "Runs & trace", short: "Runs" },
];

/** The ops lead's page works on real data. Everything else is the demo. */
const isReal = (path: string) => path === "/admin" || path.startsWith("/admin/");

/** The footer's promise has to be true on the page it stands on. */
export function ModeNote() {
  return isReal(usePathname())
    ? <p className="px-4">The ops lead&apos;s private page. Approving a draft here sends real email.</p>
    : <p className="px-4">Sample data only. Approvals in this demo go to a simulated outbox; no real email is sent.</p>;
}

export function Nav() {
  const path = usePathname();
  return (
    <header className="sticky top-0 z-30 backdrop-blur-xl bg-[color-mix(in_srgb,var(--bg)_80%,transparent)] border-b border-line">
      <nav className="max-w-5xl mx-auto px-4 sm:px-6 h-14 flex items-center gap-2 sm:gap-8">
        <Link href="/" className="flex items-center gap-2 font-semibold tracking-tight whitespace-nowrap shrink-0">
          <span className="inline-block w-2.5 h-2.5 rounded-full bg-accent" aria-hidden />
          <span className="max-[399px]:sr-only">Ops Agent</span>
        </Link>
        <ul className="flex gap-0.5 sm:gap-1 text-sm overflow-x-auto whitespace-nowrap [scrollbar-width:none] -mr-4 pr-4 sm:mr-0 sm:pr-0">
          {LINKS.map((l) => {
            const active = l.href === "/" ? path === "/" : path.startsWith(l.href);
            return (
              <li key={l.href}>
                <Link
                  href={l.href}
                  aria-current={active ? "page" : undefined}
                  className={`px-2 sm:px-3 py-1.5 rounded-control transition-colors ${
                    active ? "bg-surface-2 text-text" : "text-muted hover:text-text"
                  }`}
                >
                  {l.short ? (
                    <>
                      <span className="sm:hidden">{l.short}</span>
                      <span className="hidden sm:inline">{l.label}</span>
                    </>
                  ) : (
                    l.label
                  )}
                </Link>
              </li>
            );
          })}
        </ul>
        {isReal(path)
          ? <span className="ml-auto chip hidden sm:inline-flex !text-accent-text">Private · real email</span>
          : <span className="ml-auto chip hidden sm:inline-flex">Demo · sample data</span>}
        <a href="https://github.com/AhmadT198/ops-agent" className="hidden sm:inline text-sm text-muted hover:text-text">
          GitHub
        </a>
      </nav>
    </header>
  );
}
