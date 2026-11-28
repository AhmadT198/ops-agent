import type { Metadata } from "next";
import "./globals.css";
import { Nav } from "@/components/Nav";
import { ToastProvider } from "@/components/Toast";

const DESCRIPTION =
  "Turns a messy project tracker and email threads into client updates and follow-ups. Nothing is sent without a human click. Live demo, no login.";

export const metadata: Metadata = {
  metadataBase: new URL(process.env.NEXT_PUBLIC_SITE_URL ?? "https://ops-agent-two.vercel.app"),
  title: "Ops Agent: approve-first AI operations assistant",
  description: DESCRIPTION,
  openGraph: {
    title: "Ops Agent: approve-first AI operations assistant",
    description: DESCRIPTION,
    type: "website",
    siteName: "Ops Agent",
  },
  twitter: { card: "summary_large_image", title: "Ops Agent", description: DESCRIPTION },
};

const REPO = "https://github.com/AhmadT198/ops-agent";

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className="h-full">
      <body className="min-h-full flex flex-col">
        <ToastProvider>
          <Nav />
          <main className="flex-1 w-full max-w-5xl mx-auto px-6 pb-24 pt-10">{children}</main>
          <footer className="text-center text-xs text-faint pb-8 space-y-2">
            <p className="flex flex-wrap justify-center gap-x-4 gap-y-1 px-4 text-sm whitespace-nowrap">
              <a className="text-muted hover:text-accent" href="/video">Watch the 90-second video</a>
              <a className="text-muted hover:text-accent" href={REPO}>Code on GitHub</a>
              <a className="text-muted hover:text-accent" href="https://github.com/AhmadT198">Built by Ahmad Tamer</a>
            </p>
            <p className="px-4">Sample data only. Approvals in this demo go to a simulated outbox; no real email is sent.</p>
          </footer>
        </ToastProvider>
      </body>
    </html>
  );
}
