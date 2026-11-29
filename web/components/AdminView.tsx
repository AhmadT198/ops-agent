"use client";

import { useState } from "react";
import { apiError, KIND_LABEL, type OutboxItem, type Proposal } from "@/lib/api";
import { Spinner } from "./CheckMark";
import { LoadError, useLoad } from "./LoadError";
import { useToast } from "./Toast";

type Person = { name: string; email: string | null; role: string; slack_user_id: string | null };
type Ws = {
  you: string;
  gmail_connected: boolean;
  gmail_reconnect: boolean; // connected before drafts were needed: sending is off until it is renewed
  sheet_id: string | null;
  schedule_cron: string | null;
  slack_channel: string | null;
  settings: { agency_name?: string; sender_name?: string; timezone?: string };
  people: Person[];
  pending: Proposal[];
  unsent: OutboxItem[];
};

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, { credentials: "same-origin", headers: { "content-type": "application/json" }, ...init });
  if (!r.ok) throw await apiError(r);
  return r.json();
}

const ZONES = ["UTC", ...(typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [])];

const field = "w-full bg-surface-2 rounded-control px-4 py-2.5 text-sm outline-none focus:ring-2 ring-accent";

export function AdminView() {
  const [ws, setWs] = useState<Ws | null>(null);
  const [needsLogin, setNeedsLogin] = useState(false);
  const [form, setForm] = useState({ sheet: "", agency_name: "", sender_name: "", schedule_cron: "", slack_channel: "", timezone: "" });
  const [people, setPeople] = useState<Person[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [edits, setEdits] = useState<Record<string, string>>({}); // drafts being edited, by id
  const toast = useToast();

  const apply = (w: Ws) => {
    setWs(w);
    setPeople(w.people.filter((p) => p.role !== "ops_lead"));
    setForm({
      sheet: w.sheet_id ?? "", agency_name: w.settings.agency_name ?? "", sender_name: w.settings.sender_name ?? "",
      schedule_cron: w.schedule_cron ?? "", slack_channel: w.slack_channel ?? "",
      timezone: w.settings.timezone ?? "UTC",
    });
  };

  const { error, busy: loading, load } = useLoad(async () => {
    try {
      apply(await call<Ws>("/api/admin/workspace"));
    } catch (e) {
      const status = (e as { status?: number }).status;
      if (status === 401 || status === 403) setNeedsLogin(true);
      else throw e;
    }
  });

  /** Refresh what the server owns without touching settings the lead may be halfway through typing. */
  async function refresh() {
    const w = await call<Ws>("/api/admin/workspace");
    setWs((old) => (old ? { ...old, pending: w.pending, unsent: w.unsent } : w));
  }

  async function save() {
    setBusy("save");
    try {
      apply(await call<Ws>("/api/admin/workspace", { method: "POST", body: JSON.stringify({ ...form, people: people.filter((p) => p.name.trim()) }) }));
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
      const s = await call<{ drafted: number; status: string; error: string | null }>("/api/admin/runs", { method: "POST" });
      if (s.status === "failed") toast({ title: "The run didn't finish", detail: s.error ?? undefined, tone: "warn" });
      else if (s.drafted === 0) toast({ title: "Nothing needs a draft today", tone: "neutral" });
      else toast({ title: `${s.drafted} draft${s.drafted === 1 ? "" : "s"} ready`, detail: "Review them below." });
      await refresh();
    } catch (e) {
      toast({ title: "Run failed", detail: (e as Error).message, tone: "warn" });
    } finally {
      setBusy(null);
    }
  }

  async function retry(o: OutboxItem) {
    setBusy(o.idempotency_key);
    try {
      const r = await call<{ message: string }>(`/api/admin/outbox/${o.idempotency_key}/retry`, { method: "POST" });
      toast({ title: "Retrying", detail: r.message, tone: "neutral" });
    } catch (e) {
      toast({ title: "Couldn't retry", detail: (e as Error).message, tone: "warn" });
    } finally {
      await refresh().catch(() => {});
      setBusy(null);
    }
  }

  async function decide(p: Proposal, decision: "approve" | "reject") {
    setBusy(p.id);
    try {
      await call(`/api/admin/proposals/${p.id}/decision`, { method: "POST", body: JSON.stringify({
        decision, version: p.version, body: decision === "approve" ? edits[p.id] : undefined,
      }) });
      toast({ title: decision === "approve" ? "Approved" : "Rejected",
        detail: decision === "approve" ? (p.kind === "task_note" ? "Emailing it to the ops lead." : "Sending via Gmail.") : undefined });
      setEdits((x) => Object.fromEntries(Object.entries(x).filter(([k]) => k !== p.id)));
    } catch (e) {
      toast({ title: "Not saved", detail: (e as Error).message, tone: "warn" });
    } finally {
      await refresh().catch(() => {});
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
  if (!ws) return error ? <LoadError message={error} busy={loading} onRetry={load} /> : <p className="text-muted">Loading…</p>;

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
          {ws.gmail_connected ? <span className="text-good">Connected</span> : <a className="text-accent-text" href="/api/auth/google/start">{ws.gmail_reconnect ? "Reconnect (new permission needed to send)" : "Connect"}</a>}</div>
        <div><div className="text-faint text-xs uppercase tracking-wider">Tracker</div>{ws.sheet_id ? <span className="text-good">Connected</span> : <span className="text-muted">Not set</span>}</div>
        <div><div className="text-faint text-xs uppercase tracking-wider">Daily run</div>{ws.schedule_cron ? <span className="font-mono">{ws.schedule_cron}</span> : <span className="text-muted">Off</span>}</div>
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
          <label className="space-y-1"><span className="text-sm text-muted">Daily schedule (cron, in your timezone)</span>
            <input className={`${field} font-mono`} value={form.schedule_cron} onChange={(e) => setForm({ ...form, schedule_cron: e.target.value })} placeholder="0 8 * * 1-5" /></label>
          <label className="space-y-1"><span className="text-sm text-muted">Timezone (what &ldquo;today&rdquo; and &ldquo;overdue&rdquo; mean)</span>
            <input className={field} list="timezones" value={form.timezone} onChange={(e) => setForm({ ...form, timezone: e.target.value })} placeholder="Europe/Berlin" />
            <datalist id="timezones">{ZONES.map((z) => <option key={z} value={z} />)}</datalist></label>
          <label className="space-y-1"><span className="text-sm text-muted">Slack channel ID</span>
            <input className={`${field} font-mono`} value={form.slack_channel} onChange={(e) => setForm({ ...form, slack_channel: e.target.value })} placeholder="C0123456" /></label>
        </div>
        <h3 className="font-medium pt-2">People</h3>
        <p className="text-sm text-muted -mt-2">The agent only ever emails people on this list. In Slack, only ops leads (SLACK_OPS_LEAD_IDS) can decide a draft.</p>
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

      {ws.unsent.length > 0 && (
        <section className="space-y-3" data-testid="unsent">
          <h2 className="text-xl font-semibold tracking-tight">Approved, not sent yet</h2>
          {ws.unsent.map((o) => (
            <div key={o.idempotency_key} className="card p-5 flex flex-wrap items-center gap-4">
              <div className="flex-1 min-w-52 [overflow-wrap:anywhere]">
                <div className="font-medium">{o.subject}</div>
                <div className="text-sm text-muted">
                  {KIND_LABEL[o.kind]} → {o.to_name || "ops lead"} ·{" "}
                  {o.state === "failed" ? <span className="text-warn">not sent</span> : o.state} · {o.attempts} attempt{o.attempts === 1 ? "" : "s"}
                </div>
                {o.last_error && <p className="text-sm text-muted mt-1">{o.last_error}</p>}
              </div>
              <button className="btn btn-ghost" onClick={() => retry(o)} disabled={busy !== null}>
                {busy === o.idempotency_key && <Spinner />} Retry send
              </button>
            </div>
          ))}
        </section>
      )}

      <section className="space-y-3">
        <h2 className="text-xl font-semibold tracking-tight">Pending drafts</h2>
        {ws.pending.length === 0 && <p className="text-muted text-sm">Nothing waiting. Drafts also arrive in Slack.</p>}
        {ws.pending.map((p) => (
          <div key={p.id} className="card p-5">
            <div className="text-sm text-muted">{KIND_LABEL[p.kind]} → {p.to_name || "ops lead"} · {p.subject}</div>
            <p className="text-sm mt-1">{p.reason}</p>
            {p.id in edits ? (
              <textarea className="w-full min-h-48 mt-3 bg-surface rounded-control border border-line p-4 text-[15px] leading-relaxed outline-none focus:border-accent"
                value={edits[p.id]} maxLength={4000} aria-label={`Edit draft: ${p.subject}`} autoFocus
                onChange={(e) => setEdits({ ...edits, [p.id]: e.target.value })} />
            ) : (
              <p className="whitespace-pre-wrap [overflow-wrap:anywhere] text-[15px] bg-surface-2 rounded-panel p-4 mt-3">{p.body_current}</p>
            )}
            <div className="mt-3 flex gap-2">
              <button className="btn btn-primary" onClick={() => decide(p, "approve")} disabled={busy !== null || (p.id in edits && !edits[p.id].trim())}>
                {busy === p.id && <Spinner />} {p.id in edits ? "Save & approve" : "Approve"}
              </button>
              {p.id in edits ? (
                <button className="btn btn-quiet" disabled={busy !== null}
                  onClick={() => setEdits((x) => Object.fromEntries(Object.entries(x).filter(([k]) => k !== p.id)))}>Cancel edit</button>
              ) : (
                <button className="btn btn-ghost" onClick={() => setEdits({ ...edits, [p.id]: p.body_current })} disabled={busy !== null}>Edit</button>
              )}
              <button className="btn btn-quiet" onClick={() => decide(p, "reject")} disabled={busy !== null}>Reject</button>
            </div>
          </div>
        ))}
      </section>
    </div>
  );
}
