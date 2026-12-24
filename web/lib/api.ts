// Thin client for the Python API (same-origin via next.config rewrites).

export type Kind = "stakeholder_update" | "followup_email" | "task_note";

export interface RunSummary {
  run_id: string;
  status: "running" | "awaiting_approval" | "complete" | "failed";
  trigger: string;
  model: string;
  as_of: string;
  drafted: number;
  approved: number;
  rejected: number;
  pending: number;
  sent: number;
  duplicates: number;
  retries_skipped: number;
  input_tokens: number;
  output_tokens: number;
  llm_calls: number;
  cost_usd: number;
  paid_cost_usd: number;
  started_at: string;
  error: string | null;
  finished_at: string | null;
}

export interface Edit {
  version: number;
  body_before: string;
  body_after: string;
  actor: string;
  created_at: string;
}

/** What the run made of one tracker row (the `read_tracker` step of its trace) */
export type TaskFact = {
  id: string; due: string | null; by: "code" | "ai" | null; check: boolean;
  days_late?: number; no_owner?: boolean; done?: boolean; // missing in runs made before these were kept
};

export interface Proposal {
  id: string;
  run_id: string;
  kind: Kind;
  task_ids: string[];
  to_name: string;
  to_email: string | null;
  subject: string;
  body_original: string;
  body_current: string;
  version: number;
  reason: string;
  assignee: string | null;
  status: "pending" | "approved" | "rejected" | "sent" | "failed" | "closed"; // closed: its run didn't finish
  created_at: string;
  edits: Edit[];
  decision: { decision: string; actor: string; source: string; reason: string | null; created_at: string } | null;
  outbox: { idempotency_key: string; state: string; attempts: number; skipped_retries: number; sent_at: string | null } | null;
}

export interface TraceEvent {
  seq: number;
  kind: string;
  name: string;
  label: string;
  input: unknown;
  output: unknown;
  actor: string | null;
  duration_ms: number | null;
  created_at: string;
}

export interface OutboxItem {
  idempotency_key: string;
  proposal_id: string;
  channel: string;
  message_id: string;
  to_email: string | null;
  to_name: string;
  subject: string;
  body: string;
  state: "queued" | "sending" | "sent" | "failed";
  attempts: number;
  skipped_retries: number;
  last_error: string | null;
  sent_at: string | null;
  created_at: string;
  kind: Kind;
  run_id: string;
  deliveries: number;
  reconciled: boolean;
}

export interface DemoState {
  workspace_id: string;
  today: string;
  sheet: {
    project: string;
    columns: string[];
    rows: Record<string, string>[];
    threads: { id: string; subject: string; messages: { sender: string; sent_at: string; body: string }[] }[];
  };
  latest_run: RunSummary | null;
  budget_left: boolean;
  human_verified: boolean;
}

export class ApiError extends Error {
  constructor(message: string, public status: number, public code?: string) {
    super(message);
  }
}

/** Always a sentence a person can read, whatever the server (or a proxy in front of it) sent back. */
export async function apiError(res: Response): Promise<ApiError> {
  const body = await res.json().catch(() => null);
  const detail = body?.detail;
  let msg = typeof detail === "string" ? detail : Array.isArray(detail) ? detail.map((d) => d?.msg).filter(Boolean).join(". ") : "";
  if (!msg) msg = res.status >= 500 ? "The server had a problem. Please try again in a moment." : res.statusText || "Something went wrong.";
  return new ApiError(msg, res.status, body?.code);
}

async function reach(path: string, init: RequestInit): Promise<Response> {
  const headers = new Headers(init.headers);
  // so "today" and "overdue" mean the visitor's day, not UTC's
  headers.set("x-timezone", Intl.DateTimeFormat().resolvedOptions().timeZone ?? "");
  try {
    return await fetch(path, { ...init, headers });
  } catch {
    throw new ApiError("The server can't be reached. Check your connection and try again.", 0);
  }
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await reach(path, {
    credentials: "same-origin",
    cache: "no-store",
    ...init,
    headers: { "content-type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!res.ok) {
    throw await apiError(res);
  }
  return res.json() as Promise<T>;
}

export const api = {
  state: () => req<DemoState>("/api/demo/state"),
  reset: () => req<{ ok: boolean }>("/api/demo/reset", { method: "POST" }),
  approvals: () => req<Proposal[]>("/api/demo/approvals"),
  runs: () => req<RunSummary[]>("/api/demo/runs"),
  run: (id: string) => req<{ summary: RunSummary; proposals: Proposal[] }>(`/api/runs/${id}`),
  trace: (id: string) =>
    req<{ summary: RunSummary; events: TraceEvent[]; audit: Record<string, unknown>[] }>(`/api/runs/${id}/trace`),
  outbox: () => req<{ items: OutboxItem[]; duplicates: number }>("/api/demo/outbox"),
  edit: (id: string, body: string, version: number) =>
    req<Proposal>(`/api/proposals/${id}/edit`, { method: "POST", body: JSON.stringify({ body, version }) }),
  decide: (id: string, payload: { decision: "approve" | "reject"; version: number; reason?: string; body?: string; simulate_crash?: boolean }) =>
    req<Proposal>(`/api/proposals/${id}/decision`, { method: "POST", body: JSON.stringify(payload) }),
  retry: (key: string) =>
    req<{ status: string; message: string }>(`/api/outbox/${key}/retry`, { method: "POST" }),
};

export type StreamEvent =
  | { type: "run"; run_id: string; status: string }
  | ({ type: "trace" } & TraceEvent)
  | ({ type: "done" } & RunSummary)
  | { type: "notice"; message: string }
  | { type: "error"; message: string };

/** POST /api/demo/runs and read the server-sent progress events. */
export async function startRun(turnstileToken: string | null, onEvent: (e: StreamEvent) => void, recorded = false): Promise<void> {
  const res = await reach("/api/demo/runs", {
    method: "POST",
    credentials: "same-origin",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ turnstile_token: turnstileToken, recorded }),
  });
  if (!res.ok || !res.body) {
    throw await apiError(res);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let i: number;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const chunk = buf.slice(0, i);
      buf = buf.slice(i + 2);
      const line = chunk.split("\n").find((l) => l.startsWith("data: "));
      if (line) onEvent(JSON.parse(line.slice(6)));
    }
  }
}

export const KIND_LABEL: Record<Kind, string> = {
  stakeholder_update: "Client update",
  followup_email: "Follow-up",
  task_note: "Task note",
};

/** "replay:demo" is how the API names the recorded run. */
export function modelLabel(model: string): string {
  return model.startsWith("replay:") ? "recorded run" : model;
}

export function money(n: number): string {
  if (n === 0) return "$0.00";
  if (n < 0.01) return `$${n.toFixed(4)}`;
  return `$${n.toFixed(2)}`;
}
