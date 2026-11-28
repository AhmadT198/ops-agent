import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = { title: "Ops Agent: 90-second demo video" };

export default function VideoPage() {
  return (
    <div className="space-y-6">
      <h1 className="text-4xl font-semibold tracking-tight">The 90-second tour</h1>
      <p className="text-lg text-muted max-w-2xl">
        A run from start to finish: messy tracker in, three drafts out, a crash mid-send with no duplicate email, and the
        trace of who approved what.
      </p>
      <video className="w-full rounded-card border border-line shadow-[var(--shadow)]" src="/ops-agent-demo.mp4" controls playsInline preload="metadata" poster="/video-poster.jpg" />
      <p className="text-sm text-muted">
        <Link href="/" className="text-accent">Try it yourself</Link>: no login, about a minute.
      </p>
    </div>
  );
}
