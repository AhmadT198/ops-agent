import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { ImageResponse } from "next/og";

export const alt = "Ops Agent: approve-first AI operations assistant";
export const size = { width: 1200, height: 630 };
export const contentType = "image/png";

const ROWS = [
  { kind: "Client update", to: "Dana Demo", why: "Asked where the relaunch is" },
  { kind: "Follow-up", to: "Max Mockup", why: "Retouching 3 days overdue" },
  { kind: "Follow-up", to: "Tess Tester", why: "Hero copy 5 days overdue" },
];

// Onest, SIL Open Font License: fonts/OFL.txt
const font = readFile(join(process.cwd(), "app/fonts/Onest-Bold.ttf"));

export default async function Image() {
  return new ImageResponse(
    (
      <div style={{ width: "100%", height: "100%", display: "flex", background: "#a9d3cf", color: "#0d2c2e", fontFamily: "Onest", padding: 48 }}>
        <div style={{ display: "flex", flexDirection: "column", flex: 1, background: "#f0faf8", borderRadius: 40, padding: "44px 56px" }}>
          <div style={{ display: "flex", fontSize: 28 }}>Ops Agent</div>
          <div style={{ display: "flex", fontSize: 62, letterSpacing: -2.5, lineHeight: 1.08, marginTop: 20 }}>Every late task gets a draft.</div>
          <div style={{ display: "flex", fontSize: 62, letterSpacing: -2.5, lineHeight: 1.08, color: "#a8391d" }}>You decide what gets sent.</div>
          <div style={{ display: "flex", flexDirection: "column", marginTop: 30 }}>
            {ROWS.map((r) => (
              <div key={r.to} style={{ display: "flex", alignItems: "center", borderTop: "2px solid #c5d9d7", padding: "15px 0", fontSize: 25 }}>
                <div style={{ display: "flex", width: 190, color: "#2c4b4d" }}>{r.kind}</div>
                <div style={{ display: "flex", width: 235 }}>{r.to}</div>
                <div style={{ display: "flex", flex: 1, color: "#2c4b4d" }}>{r.why}</div>
                <div style={{ display: "flex", background: "#8fd0a8", color: "#0b3521", borderRadius: 14, padding: "8px 22px", fontSize: 22 }}>Approve</div>
              </div>
            ))}
          </div>
        </div>
      </div>
    ),
    { ...size, fonts: [{ name: "Onest", data: await font, weight: 700 }] },
  );
}
