import type { Metadata } from "next";

// A page that sets its own `openGraph` loses the shared image, so it has to be named again.
const images = [{ url: "/opengraph-image", width: 1200, height: 630, alt: "Ops Agent: approve-first AI operations assistant" }];

/** Title and description for the browser tab and for link previews, which don't inherit from `title`. */
export function pageMeta(name: string, description: string): Metadata {
  const title = `${name} · Ops Agent`;
  return {
    title,
    description,
    openGraph: { title, description, type: "website", siteName: "Ops Agent", images },
    twitter: { card: "summary_large_image", title, description, images },
  };
}
