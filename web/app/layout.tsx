import type { Metadata } from "next";
import "./globals.css";
import { Nav } from "@/components/Nav";
import { ToastProvider } from "@/components/Toast";

export const metadata: Metadata = {
  title: "Ops Agent: approve-first AI operations assistant",
  description:
    "Turns a messy project tracker and email threads into client updates and follow-ups. Nothing is sent without a human click.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className="h-full">
      <body className="min-h-full flex flex-col">
        <ToastProvider>
          <Nav />
          <main className="flex-1 w-full max-w-5xl mx-auto px-6 pb-24 pt-10">{children}</main>
          <footer className="text-center text-xs text-faint pb-8">
            Sample data only. Approvals in this demo go to a simulated outbox; no real email is sent.
          </footer>
        </ToastProvider>
      </body>
    </html>
  );
}
