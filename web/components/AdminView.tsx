"use client";

import { useEffect, useState } from "react";
import { KIND_LABEL, type Proposal } from "@/lib/api";
import { Spinner } from "./CheckMark";
import { useToast } from "./Toast";

type Person = { name: string; email: string | null; role: string; slack_user_id: string | null };
type Ws = {
  you: string;
  gmail_connected: boolean;
  sheet_id: string | null;
  schedule_cron: string | null;
  slack_channel: string | null;
  settings: { agency_name?: string; sender_name?: string };
  people: Person[];
  pending: Proposal[];
};

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, { credentials: "same-origin", headers: { "content-type": "application/json" }, ...init });
  if (!r.ok) throw Object.assign(new Error((await r.json().catch(() => ({}))).detail ?? r.statusText), { status: r.status });
  return r.json();
}

const field = "w-full bg-surface-2 rounded-control px-4 py-2.5 text-sm outline-none focus:ring-2 ring-accent";

export function AdminView() {
  const [ws, setWs] = useState<Ws | null>(null);
  const [needsLogin, setNeedsLogin] = useState(false);
  const [form, setForm] = useState({ sheet: "", agency_name: "", sender_name: "", schedule_cron: "", slack_channel: "" });
  const [people, setPeople] = useState<Person[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const toast = useToast();

  const apply = (w: Ws) => {
    setWs(w);
    setPeople(w.people.filter((p) => p.role !== "ops_lead"));
    setForm({
      sheet: w.sheet_id ?? "", agency_name: w.settings.agency_name ?? "", sender_name: w.settings.sender_name ?? "",
      schedule_cron: w.schedule_cron ?? "", slack_channel: w.slack_channel ?? "",
    });
  };

  useEffect(() => {
    call<Ws>("/api/admin/workspace")
      .then(apply)
      .catch((e) => (e.status === 401 || e.status === 403 ? setNeedsLogin(true) : toast({ title: e.message, tone: "warn" })));
  }, [toast]);

  async function save() {
    setBusy("save");
    try {
      apply(await call<Ws>("/api/admin/workspace", { method: "POST", body: JSON.stringify({ ...form, people }) }));
      toast({ title: "Settings saved" });
    } catch (e) {
      toast({ title: "Couldn't save", detail: (e as Error).message, tone: "warn" });
    } finally {
      setBusy(null);
    }
  }

  async function runNow() {
    setBusy("run");
    try {
      const s = await call<{ drafted: number }>("/api/admin/runs", { method: "POST" });
      toast({ title: `${s.drafted} drafts ready`, detail: "Also posted to Slack if a channel is set." });
      apply(await call<Ws>("/api/admin/workspace"));
    } catch (e) {
      toast({ title: "Run failed", detail: (e as Error).message, tone: "warn" });
    } finally {
      setBusy(null);
    }
  }

  async function decide(p: Proposal, decision: "approve" | "reject") {
    setBusy(p.id);
    try {
      await call(`/api/admin/proposals/${p.id}/decision`, { method: "POST", body: JSON.stringify({ decision, version: p.version }) });
      toast({ title: decision === "approve" ? "Approved, sending via Gmail" : "Rejected" });
      apply(await call<Ws>("/api/admin/workspace"));
    } finally {
      setBusy(null);
    }
  }

  if (needsLogin)
    return (
      <div className="max-w-md mx-auto text-center pt-16 space-y-5">
        <h1 className="text-4xl font-semibold tracking-tight">Ops lead</h1>
        <p className="text-muted">Connect your tracker and Gmail, set the daily schedule and decide real drafts.</p>
        <a className="btn btn-primary" href="/api/auth/google/start">Sign in with Google</a>
        <p className="text-xs text-faint">Only accounts listed in OPS_LEAD_EMAILS can sign in. Visitors can use the demo without logging in.</p>
      </div>
    );
  if (!ws) return <p className="text-muted">Loading…</p>;

  return (
    <div className="space-y-10">
      <div className="flex items-end gap-4">
        <div className="flex-1">
          <h1 className="text-4xl font-semibold tracking-tight">Ops lead</h1>
          <p className="text-muted mt-1">Signed in as {ws.you}</p>
        </div>
        <button className="btn btn-primary" onClick={runNow} disabled={busy !== null || !ws.sheet_id}>
          {busy === "run" && <Spinner />} Run now
        </button>
      </div>

      <section className="card p-6 grid sm:grid-cols-3 gap-4 text-sm">
        <div><div className="text-faint text-xs uppercase tracking-wider">Gmail</div>
          {ws.gmail_connected ? <span className="text-good">Connected</span> : <a className="text-accent" href="/api/auth/google/start">Connect</a>}</div>
        <div><div className="text-faint text-xs uppercase tracking-wider">Tracker</div>{ws.sheet_id ? <span className="text-good">Connected</span> : <span className="text-muted">Not set</span>}</div>
        <div><div className="text-faint text-xs uppercase tracking-wider">Daily run</div>{ws.schedule_cron ? <span className="font-mono">{ws.schedule_cron} UTC</span> : <span className="text-muted">Off</span>}</div>
      </section>

      <section className="card p-6 space-y-4">
        <h2 className="text-xl font-semibold tracking-tight">Settings</h2>
        <div className="grid sm:grid-cols-2 gap-4">
          <label className="space-y-1 sm:col-span-2"><span className="text-sm text-muted">Google Sheet URL</span>
            <input className={field} value={form.sheet} onChange={(e) => setForm({ ...form, sheet: e.target.value })} placeholder="https://docs.google.com/spreadsheets/d/…" /></label>
          <label className="space-y-1"><span className="text-sm text-muted">Agency name</span>
            <input className={field} value={form.agency_name} onChange={(e) => setForm({ ...form, agency_name: e.target.value })} /></label>
          <label className="space-y-1"><span className="text-sm text-muted">Sign emails as</span>
            <input className={field} value={form.sender_name} onChange={(e) => setForm({ ...form, sender_name: e.target.value })} /></label>
          <label className="space-y-1"><span className="text-sm text-muted">Daily schedule (cron, UTC)</span>
            <input className={`${field} font-mono`} value={form.schedule_cron} onChange={(e) => setForm({ ...form, schedule_cron: e.target.value })} placeholder="0 8 * * 1-5" /></label>
          <label className="space-y-1"><span className="text-sm text-muted">Slack channel ID</span>
            <input className={`${field} font-mono`} value={form.slack_channel} onChange={(e) => setForm({ ...form, slack_channel: e.target.value })} placeholder="C0123456" /></label>
        </div>
        <h3 className="font-medium pt-2">People</h3>
        <p className="text-sm text-muted -mt-2">The agent only ever emails people on this list. Map Slack IDs so teammates can approve their own drafts.</p>
        <div className="space-y-2">
          {people.map((p, i) => (
            <div key={i} className="grid grid-cols-12 gap-2">
              {(["name", "email", "slack_user_id"] as const).map((k) => (
                <input key={k} className={`${field} col-span-3`} placeholder={k.replace("_", " ")} value={p[k] ?? ""}
                  onChange={(e) => setPeople(people.map((x, j) => (j === i ? { ...x, [k]: e.target.value || null } : x)))} />
              ))}
              <select className={`${field} col-span-2`} value={p.role} onChange={(e) => setPeople(people.map((x, j) => (j === i ? { ...x, role: e.target.value } : x)))}>
                {["team", "client", "freelancer"].map((r) => <option key={r}>{r}</option>)}
              </select>
              <button className="btn btn-quiet col-span-1" onClick={() => setPeople(people.filter((_, j) => j !== i))} aria-label="Remove">✕</button>
            </div>
          ))}
          <button className="btn btn-ghost -ml-3" onClick={() => setPeople([...people, { name: "", email: null, role: "team", slack_user_id: null }])}>+ Add person</button>
        </div>
        <button className="btn btn-primary" onClick={save} disabled={busy !== null}>{busy === "save" && <Spinner />} Save</button>
      </section>

      <section className="space-y-3">
        <h2 className="text-xl font-semibold tracking-tight">Pending drafts</h2>
        {ws.pending.length === 0 && <p className="text-muted text-sm">Nothing waiting. Drafts also arrive in Slack.</p>}
        {ws.pending.map((p) => (
          <div key={p.id} className="card p-5">
            <div className="text-sm text-muted">{KIND_LABEL[p.kind]} → {p.to_name || "ops lead"} · {p.subject}</div>
            <p className="text-sm mt-1">{p.reason}</p>
            <p className="whitespace-pre-wrap text-[15px] bg-surface-2 rounded-panel p-4 mt-3">{p.body_current}</p>
            <div className="mt-3 flex gap-2">
              <button className="btn btn-primary" onClick={() => decide(p, "approve")} disabled={busy !== null}>Approve</button>
              <button className="btn btn-quiet" onClick={() => decide(p, "reject")} disabled={busy !== null}>Reject</button>
            </div>
          </div>
        ))}
      </section>
    </div>
  );
}
