import Link from "next/link";
import { PageHead } from "@/components/PageHead";
import { pageMeta } from "@/lib/meta";

export const metadata = pageMeta("90-second demo video",
  "A run from start to finish: messy tracker in, three drafts out, a crash mid-send, and no duplicate email.");

export default function VideoPage() {
  return (
    <div className="space-y-6">
      <PageHead title="The 90-second tour">
        A run from start to finish: messy tracker in, three drafts out, a crash mid-send with no duplicate email, and the
        trace of who approved what.
      </PageHead>
      <video className="w-full rounded-card border border-line shadow-[var(--shadow)]" src="/ops-agent-demo.mp4" controls playsInline preload="metadata" poster="/video-poster.jpg" />
      <p className="card px-6 py-4 text-muted">
        <Link href="/" className="text-accent-text underline underline-offset-4">Try it yourself</Link>: no login, about a minute.
      </p>
    </div>
  );
}
