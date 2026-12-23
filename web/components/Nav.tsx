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
    <header className="sticky top-3 z-30 w-full max-w-[1080px] mx-auto px-3.5 sm:px-6 mt-3">
      <nav className="card card-over !rounded-[18px] px-3 sm:px-5 h-14 flex items-center gap-2 sm:gap-6">
        <Link href="/" className="flex items-center gap-2 font-semibold tracking-tight whitespace-nowrap shrink-0">
          <span className="max-[399px]:sr-only">Ops Agent</span>
        </Link>
        <ul className="flex gap-0.5 sm:gap-1 text-[15px] overflow-x-auto whitespace-nowrap [scrollbar-width:none]">
          {LINKS.map((l) => {
            const active = l.href === "/" ? path === "/" : path.startsWith(l.href);
            return (
              <li key={l.href}>
                <Link
                  href={l.href}
                  aria-current={active ? "page" : undefined}
                  className={`block px-1.5 min-[400px]:px-2 sm:px-3 py-2 rounded-[10px] transition-colors ${
                    active ? "bg-surface-2 text-text font-semibold" : "text-muted hover:text-text"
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
          ? <span className="ml-auto shrink-0 chip hidden md:inline-flex !text-accent-text">Private · real email</span>
          : <span className="ml-auto shrink-0 chip hidden md:inline-flex">Demo · sample data</span>}
        <a href="https://github.com/AhmadT198/ops-agent" className="hidden lg:inline text-sm text-muted hover:text-text">
          GitHub
        </a>
      </nav>
    </header>
  );
}
