import { ImageResponse } from "next/og";

export const alt = "Ops Agent: approve-first AI operations assistant";
export const size = { width: 1200, height: 630 };
export const contentType = "image/png";

const ROWS = [
  { kind: "Client update", to: "Dana Whitfield", why: "Asked where the relaunch is" },
  { kind: "Follow-up", to: "Marco Bellini", why: "Retouching 3 days overdue" },
  { kind: "Follow-up", to: "Priya Raman", why: "Hero copy 5 days overdue" },
];

export default function Image() {
  return new ImageResponse(
    (
      <div style={{ width: "100%", height: "100%", display: "flex", flexDirection: "column", padding: 72, background: "#fbfbfd", color: "#1d1d1f", fontFamily: "sans-serif" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 14, fontSize: 30, fontWeight: 600 }}>
          <div style={{ width: 18, height: 18, borderRadius: 9, background: "#0071e3" }} />
          Ops Agent
        </div>
        <div style={{ fontSize: 64, fontWeight: 700, marginTop: 28, letterSpacing: -2, lineHeight: 1.25, display: "flex" }}>
          Drafts the client updates.
        </div>
        <div style={{ fontSize: 64, fontWeight: 700, letterSpacing: -2, color: "#0071e3", lineHeight: 1.25, display: "flex" }}>
          You click send.
        </div>
        <div style={{ display: "flex", flexDirection: "column", gap: 14, marginTop: 44 }}>
          {ROWS.map((r) => (
            <div key={r.to} style={{ display: "flex", alignItems: "center", gap: 20, background: "#fff", border: "1px solid #e8e8ed", borderRadius: 16, padding: "16px 24px", fontSize: 26 }}>
              <div style={{ width: 200, color: "#6e6e73" }}>{r.kind}</div>
              <div style={{ width: 230, fontWeight: 600 }}>{r.to}</div>
              <div style={{ flex: 1, color: "#6e6e73" }}>{r.why}</div>
              <div style={{ background: "#0071e3", color: "#fff", borderRadius: 999, padding: "6px 20px", fontSize: 22 }}>Approve</div>
            </div>
          ))}
        </div>
      </div>
    ),
    size,
  );
}
