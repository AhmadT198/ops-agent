import type { Metadata, Viewport } from "next";
import localFont from "next/font/local";
import "./globals.css";
import { DateBackground } from "@/components/DateBackground";
import { Gliding } from "@/components/Gliding";
import { MenuEdge } from "@/components/MenuEdge";
import { ModeNote, Nav } from "@/components/Nav";
import { ToastProvider } from "@/components/Toast";

// Onest, SIL Open Font License: fonts/OFL.txt
const onest = localFont({ src: "./fonts/Onest-latin.woff2", weight: "100 900", variable: "--font-onest", display: "swap" });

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

export const viewport: Viewport = {
  themeColor: [{ media: "(prefers-color-scheme: light)", color: "#a9d3cf" }, { media: "(prefers-color-scheme: dark)", color: "#0d3036" }],
};

const REPO = "https://github.com/AhmadT198/ops-agent";

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={`h-full ${onest.variable}`}>
      <body className="min-h-full flex flex-col">
        <a href="#main" className="btn btn-primary sr-only focus:not-sr-only focus:!fixed focus:top-3 focus:left-3 focus:z-50 focus:!px-5">Skip to content</a>
        <DateBackground />
        <Gliding />
        <MenuEdge />
        <ToastProvider>
          <Nav />
          <main id="main" tabIndex={-1} className="outline-none flex-1 w-full max-w-[1080px] mx-auto px-3.5 sm:px-6 pb-16 pt-5">{children}</main>
          <footer className="card mx-3.5 sm:mx-auto mb-6 px-6 py-4 text-center text-sm text-faint space-y-1.5">
            <p className="flex flex-wrap justify-center gap-x-4 gap-y-1 whitespace-nowrap">
              <a className="text-muted hover:text-text underline decoration-line underline-offset-4" href="/video">Watch the 90-second video</a>
              <a className="text-muted hover:text-text underline decoration-line underline-offset-4" href={REPO}>Code on GitHub</a>
              <a className="text-muted hover:text-text underline decoration-line underline-offset-4" href="https://github.com/AhmadT198">Built by Ahmad Tamer</a>
            </p>
            <ModeNote />
          </footer>
        </ToastProvider>
      </body>
    </html>
  );
}
