# Ops Agent: architecture map

**What it is.** An approve-first AI operations assistant for a small agency. It reads a messy
project tracker and recent client email, works out what slipped, and drafts client updates,
follow-ups to task owners, and notes for the ops lead. **Nothing is sent without a human click**,
and an approved email is delivered exactly once, even if the worker dies mid-send.

**Who uses it.** Three audiences share one backend:
- Public visitors use the no-login web demo, each in their own sandbox.
- A Slack workspace approves cards in `#ops-demo`.
- An ops lead connects real Gmail and Sheets in `/admin`.

**End to end, in one breath:**
1. A trigger starts a run: Run now on the web, `/ops run` in Slack, or the daily QStash schedule.
2. `load_context` reads tracker rows and email threads.
3. Deterministic code normalises dates, statuses and owners.
4. An LLM loop calls 5 tools. The draft tools validate each draft against the real data and save it as a `proposals` row.
5. `coverage_check` makes sure every overdue task and every waiting client has a draft, and that telling the client never replaces asking the owner.
6. The graph fans out one `approval` node per draft. Each node calls `interrupt()` and the run sleeps, checkpointed in Postgres.
7. A human approves or rejects from the web or Slack, which resumes that one interrupt.
8. An approve writes an `outbox` row keyed by an idempotency key and publishes it to QStash.
9. QStash calls `/api/worker/send`. Under a Redis lock, the worker claims the attempt in Postgres and delivers. If a retry finds a half-finished send, it first asks the mail provider whether that Message-ID already exists.
10. A sweeper finishes whatever got stuck on the way: lost sends, half-applied decisions, abandoned runs.

Every step writes a `trace_events` row, and those rows also feed the web page's live progress stream.

> Every relationship is tagged: **E** = read in the code (file and function given) · **I** = inferred
> (the reason is given) · **A** = ambiguous (what would settle it). Functions are cited by name rather
> than line, because lines move. Paths are under `backend/src/opsagent/` unless they say otherwise.

---

## Overview

```mermaid
flowchart LR
  subgraph Triggers
    W[Web demo<br/>Next.js]:::ui
    S[Slack /ops + buttons]:::ui
    Q[QStash daily schedule]
  end
  W -- "same-origin /api rewrite" --> API
  S -- "Bolt events" --> API
  Q -- "signed POST" --> API
  API[FastAPI on Vercel<br/>api/app.py · admin.py · slack_routes.py] --> G[LangGraph run<br/>graph/graph.py]
  G -- "draft tools" --> P[(Postgres<br/>proposals · checkpoints · trace)]
  G -- "approve → enqueue" --> O[Outbox<br/>outbox/service.py]
  O -- "publish, dedup id = key" --> QS[QStash queue]
  QS -- "POST /api/worker/send, retries" --> O
  QS -- "every 15 min" --> SW[Sweeper<br/>sweeper.py]
  SW -- "re-queue lost sends" --> QS
  SW -- "finish recorded decisions" --> G
  O -- "deliver / find" --> M[Mail adapter<br/>sandbox or Gmail]
  classDef ui fill:#fff,stroke:#2d3142
```

Where it runs: two Vercel projects. `web/` (Next.js) proxies `/api/*` to `backend/`
(FastAPI, one Python function, region `fra1`, 300 s max) — **E** `web/next.config.ts`, `backend/vercel.json`.
A hosted API refuses to start with missing or public secrets — **E** `config.py` `Settings.require_safe`.
State lives in Supabase Postgres; locks, rate limits and the daily
budget live in Upstash Redis; queueing and schedules use Upstash QStash.

---

## Subsystems

Named by what they do; graphify community names in brackets.

| Subsystem | Purpose | Key files | Owns | Depends on |
|---|---|---|---|---|
| **HTTP API** | Every entry point: demo, proposals, outbox, worker, cron. Turns every error into one readable sentence | `api/app.py` | — | runs, outbox, guard, sweeper |
| **Run lifecycle** | Creates, streams and resumes runs. Records decisions, bound to the version that was seen | `runs.py` | `runs`, `decisions`, `proposal_edits` | graph, db, kv |
| **Agent graph** | load → agent ⇄ tools → coverage → approvals → summarize. Treats an empty or cut-off model reply as a failed call | `graph/graph.py`, `graph/prompts.py` | `proposals`, `feedback`, LangGraph checkpoints | llm, tools, workspace, outbox, queue, trace |
| **Facts** | Deterministic reading of messy rows: dates, statuses, owners, headers, duplicate IDs | `tools/normalize.py`, `models.py` | — (pure functions) | `dateparser` |
| **Draft rules** | Tool schemas, and what may be drafted: scope, recipients, no repeats, no unsupported claims to clients | `tools/agent_tools.py` | — (pure functions) | facts |
| **LLM providers** | The model chain (NIM / Gemini / Ollama / Anthropic), costs, record and replay | `llm.py`, `config.py`, `cassette.py` | the price table | provider SDKs |
| **Outbox (exactly-once)** | Enqueue once per draft, claim, deliver, reconcile, retry later, give up visibly | `outbox/service.py`, `kv.py`, `queue.py` | `outbox`, send events in `audit_log` | mail adapters, Redis, QStash |
| **Sweeper** | Finishes lost sends, half-applied decisions and dead runs. After 24 h it asks a person instead | `sweeper.py` | — | outbox, runs, queue |
| **Connectors** | Where data comes from and mail goes: fixtures for demo and Slack, Sheets and Gmail for real mode | `connectors/*.py`, `workspace.py` | `sandbox_mailbox`, encrypted OAuth tokens, `relative_due_dates` | Google APIs (httpx) |
| **Slack** | `/ops run`, Approve/Edit/Reject cards, who may decide | `slack/app.py`, `slack/blocks.py`, `api/slack_routes.py` | Slack coordinates on `proposals` and `runs` | runs, QStash |
| **Ops lead admin** | Google sign-in, Gmail + Sheets, contacts, timezone, schedule, lead decisions, retry any unsent email | `api/admin.py`, `web/components/AdminView.tsx` | the `real` workspace and its QStash schedule | google connector, guard |
| **Guards** | Sandbox cookie, Turnstile, per-IP limits, LLM budget (reserved, then settled), cron secret | `security/guard.py` | cookies, Redis counters | kv, Cloudflare |
| **Trace** | Ordered event log per run, also the live stream | `trace/recorder.py` | `trace_events` | db, LangGraph stream writer |
| **Web UI** | Today, Approvals, Outbox, Runs & trace, Admin, Video. Every page shows a failed load and recovers | `web/lib/api.ts`, `web/components/*.tsx` | — | `/api/*` |
| **Evals** | 25 YAML scenarios on a fixed date, deterministic checks; replay in PRs, live on `main` and nightly | `backend/evals/` | cassettes in `fixtures/cassettes/` | the whole backend |
| **Proof** | Kill test, browser tests on the real stack, CI | `scripts/kill_test.py`, `web/e2e/`, `.github/workflows/` | — | the whole stack |

---

## Hub components

| Hub | Why it's central | What breaks if it changes |
|---|---|---|
| `get_settings()` (`config.py`) | Every subsystem reads config through it; it's cached | Environment changes need a cold start |
| `db.fetchone / execute / tx` (`db/__init__.py`) | Plain SQL, no ORM. Connections idle for 2 s are tested before use | A pooling or schema change touches everything. `DB_SCHEMA` keeps tables out of `public` |
| `runs.decide` (`runs.py`) | The only way anything gets approved, from web, Slack and admin | Approve-first itself. `tests/test_approvals.py` guards it |
| `_send_locked` (`outbox/service.py`) | The exactly-once state machine | The core guarantee. `tests/test_outbox.py`, `test_sending.py`, evals 23–25 and the kill test guard it |
| `emit()` (`trace/recorder.py`) | One trace row and one live event per step | The progress stream and the Trace page |
| `validate_draft` (`tools/agent_tools.py`) | Every draft passes through it | Who can be written to, and what a client can be told |
| `RunState` (`graph/graph.py`) | Saved in checkpoints | Renaming fields breaks runs already paused in Postgres |

---

## Key flows

### 1. A visitor clicks **Run now**

1. `TodayView` calls `startRun`, which POSTs `/api/demo/runs` with the browser's timezone and reads the event stream (`web/lib/api.ts`). Next.js rewrites it to the API project (`web/next.config.ts`). **E**
2. `guard.demo_workspace` resolves the sandbox from a signed cookie. The cookie can only open a demo workspace, and new ones are limited per IP. **E**
3. `demo_run` checks, in order: the per-IP limit (first, so a refusal doesn't spend the one-time human check), Turnstile, then `reserve_budget` (a recorded run skips these two and has a daily ceiling instead, `check_recorded_limit`), which takes the run's budget in one atomic step (`api/app.py`, `security/guard.py`). **E**
4. `demo_events` streams the run live with a 45 s deadline and Gemini first, or replays the recorded run when the budget is spent. `settle_run` corrects the budget afterwards, also when the visitor leaves mid-run. **E**
5. `load_context` renders the fixtures around the run's date. `check_columns` fails loudly if the sheet has no Task or Due column; `normalize_rows` does the rest (`graph/graph.py`, `tools/normalize.py`). **E**
6. `agent` walks the model chain in `_invoke_with_fallbacks`: a 120 s circuit breaker, the deadline, and `_require_usable`, which sends empty or cut-off replies to the next model. **E**
7. `tools` runs `validate_draft`, then `insert_proposal`. A bad call comes back to the model as a `ToolError`, including wrong argument types. **E**
8. A client update that oversells late work or promises an outcome raises `ToneError`. After 2 rewrites the draft is accepted with a warning to the approver, so a client's question is never dropped. An update is refused if that client hasn't written in 14 days and no overdue task in it waits on a client. **E**
9. `coverage_check` nudges up to 2 times, then adds safety-net notes. `route_after_coverage` sets `awaiting_approval` and sends one `approval` per draft, each of which calls `interrupt()`. **E**
10. If every model fails before the first draft, the demo and Slack switch to the recorded run. A real workspace gets safety-net notes instead. **E** `demo_events`, `slack/app.py` `job_run`, `graph.agent`

### 2. Approve, then exactly one send

1. The page sends the **version** it was showing with the decision (`DecisionRequest.version`, required). **E**
2. `runs.decide` first checks that the run has a live interrupt for this draft. Then, in one transaction with the draft locked: version check, edit if any, the decision row with the exact version and body, the status and the audit row. A stale version or an already decided draft gets a conflict. **E**
3. `resume_decided` takes the Redis lock `run:{id}` and resumes that one interrupt. If this fails, the decision is already saved and the sweeper finishes it; the person isn't shown an error. **E**
4. The `approval` node ignores the resume payload and acts on the decision **row**. It calls `outbox.enqueue` (one row per draft, unique on `proposal_id`), then `queue.publish_send`, and marks the decision applied. **E**
5. `POST /api/worker/send` verifies the QStash signature and calls `outbox.process`, which calls `send` and then `_send_locked`: **E**
   - `sent`: skipped, and counted as a skipped retry;
   - `sending`: ask the provider (`adapter.find`). Found: mark sent, don't resend. Can't ask: look again later, never guess. Not sent: wait until the **latest** attempt is certainly over (`_wait_left`: 120 s for Gmail, 30 s for an attempt that never reported back);
   - otherwise claim the attempt with a compare-and-swap on state and attempt count, deliver, then mark sent as a separate step. That gap is the crash the kill test aims at.
   - For Gmail, `_prepare` saves the email as a draft and stores its ID, conditionally, **before** anything is sent, and `deliver` sends that draft with the approved text. `GmailMail.find` then needs no search: a draft that exists wasn't sent; one that is gone was, if its thread holds the sent copy. Neither raises `DraftGone`, which ends with a person, not a resend. **E**
6. `retry_later` queues its own delayed delivery (`queue.publish_retry`), because QStash's own retries are over within about 30 s. After 5 attempts, or 10 failed lookups, the row is `failed`, with the reason shown and a Retry that checks first. **E**

### 3. Slack

1. Bolt verifies the signature (**I**: standard Bolt behaviour), acknowledges within 3 s, and queues the work as a QStash job. A redelivered job finds its run already exists and stops (`runs.run_id_for_job`). **E**
2. Each button carries `draft|version`. `can_decide` is checked on the click and again in the job. Real drafts: only an ops lead of that workspace or the mapped assignee. The public sandbox: anyone, unless the draft is assigned. **E**
3. The card shows the whole draft, over several blocks if needed, with Slack's control characters escaped (`slack/blocks.py`). **E**
4. `job_decision` calls the same `runs.decide` as the web. **E**

### 4. Daily scheduled run (real mode)

1. `/admin` saves a cron and a timezone. `_set_schedule` creates the new QStash schedule (`CRON_TZ=…`) before deleting the old one. **E**
2. `scheduled_run` verifies the signature and runs with a 220 s budget. A failed run posts one message saying so, and no cards. **E**
3. `load_context` reads the whole sheet, and Gmail **only for threads with known contacts**, never the ops lead's inbox. HTML-only and bottom-posted emails are read too (`gmail._body_text`). **E**
4. "Today" is the workspace's timezone. Relative dates ("EOW") count from the day `workspace.due_anchors` first saw them, so they can become overdue. **E**
5. Approved notes are emailed to an ops lead: the one who approved, if that's who it was (`outbox.note_recipient`). **E**

### 5. When something is lost

`sweeper.sweep` runs every 15 minutes (QStash schedule, `/api/cron/sweep`), nightly, and when someone
opens a page with unfinished work. Anything quiet for 60 s is picked up, except retries that are
planned for later: **E**
- runs still `running` after 6 minutes become `failed`;
- recorded decisions that never took effect are resumed;
- `queued` and `sending` rows are queued again;
- anything older than 24 hours is handed to a person instead, because it may no longer make sense.

---

## Data

Postgres, `backend/src/opsagent/db/migrations/001_init.sql` (+ `002` to `005`). Rows are scoped to a workspace directly, or through their run or draft.

| Table | Holds | Written by |
|---|---|---|
| `workspaces` | Each workspace has a kind: `demo`, `slack_demo` or `real`. It also stores settings and the Fernet-encrypted Google tokens | guard, workspace, admin, google connector |
| `people` | Contacts, with role and email | fixtures, admin |
| `runs` | Status, model, tokens, cost, Slack coordinates | runs, graph `agent` |
| `proposals` | Drafts: kind, task IDs, recipient, original and current body, reason, version, status | graph `tools` / `coverage_check` / `approval` |
| `proposal_edits` | Version history, used for tracked changes | `runs.edit` |
| `decisions` | One per proposal (unique): actor, source, and the exact version and body approved. `applied_at` is empty until it took effect | `runs.decide`, `approval` |
| `feedback` | Rejection reasons, fed into the next run's prompt | `approval` (reject) |
| `outbox` | One per proposal (unique), keyed by `idempotency_key`, with a unique `message_id`. State, attempts, failed checks, last attempt, next planned try, and the Gmail draft it goes through | outbox service |
| `relative_due_dates` | The day each relative due date was first seen | `workspace.due_anchors` |
| `sandbox_mailbox` | The demo's fake external mail server. It is deliberately not idempotent, so a bug would show up as a duplicate | `SandboxMail` |
| `trace_events` | Ordered events per run | `emit()` |
| `audit_log` | Who did what | runs, outbox |
| LangGraph checkpoint tables | Paused run state. Deleted with their workspace | `PostgresSaver` |

Redis keys (`kv.py`): locks `send:{key}` and `run:{id}`, hourly windows per IP, `budget:{date}`,
`crash:{proposal}` (the simulated crash), `swept:{workspace}` (throttles page-triggered sweeps).

---

## External dependencies and what happens when each is down

| Service | Used for | When it's down |
|---|---|---|
| **NVIDIA NIM / Gemini** | The LLM chain | The next model is tried; a failed one is skipped for 120 s. With none left: the recorded run (demo, Slack), safety-net notes (real), and drafts already written are kept. **E** |
| **Supabase Postgres** | All state | Everything fails, with a readable message. Pages retry by themselves, and dead connections are replaced (tested by restarting it). **E** |
| **Upstash Redis** | Locks, limits, budget | Pages load and decisions are saved; acting on them waits for the sweeper (tested by stopping it). New runs fail with a readable error. **E** |
| **QStash** | Send queue, Slack jobs, schedules | An approval returns in under 1 s and the row stays `queued`; the sweeper sends it once QStash is back (tested by stopping it). **E** |
| **Gmail API** | Real-mode reads and sends | Reads fail the run loudly. Sends retry with growing delays, then end as `failed` with the reason. **E** |
| **Cloudflare Turnstile** | The human check | Run now is refused. The API won't start in production without its secret. **E** |
| **Slack** | Cards and the slash command | Only the Slack path is affected. **I** |
| **Langfuse** | Optional tracing | Not used when its keys are unset. **E** |

---

## Surprises and risks

1. **Exactly once on Gmail rests on one documented behaviour**: sending a draft deletes it. What Gmail answers when a consumed draft is sent again is undocumented, so nothing depends on it alone. Tested against a faulty fake Gmail, not yet against the real one. **E**
2. **A relative date counts from the first run that saw it**, not from when it was typed. Without daily runs the two can differ by days. **E** `workspace.due_anchors`
3. **The wording rules are word lists** (`unsupported_claims`, `_NOT_DONE`). They catch what they list. An unusual phrase can get past the first, and a person still reads every draft. **E**
4. **The duplicates count covers only the simulated mailbox** (`mail.duplicates`). Gmail duplicates are prevented, not counted. **E**
5. **The API fails closed.** A deployment, including a Vercel preview, without its secrets doesn't start. **E** `Settings.require_safe`
6. **Migrations are a manual step** (`make migrate`) before deploying code that needs them. **E**
7. **Two tracing systems.** `trace_events` (public, own table) and optional Langfuse overlap on purpose: the Trace page must work without an account. **I**
8. **An empty package:** `approvals/` holds no code. Approval logic is in `runs.decide` and the graph's `approval` node. **E**

## Open questions

- What happens to a run paused for a week, when Gmail's Testing-mode token has expired? The approval is saved and the send ends as `failed` with "reconnect Gmail". **A**: the code reads that way; not tried with a really expired token.
- How do Vercel and Supabase behave in a real outage? The drills stopped local containers. **A**

## Suggested questions

1. What exactly does `make kill-test` kill, and between which two lines of `_send_locked`?
2. Trace a rejection with a reason all the way into the next run's prompt.
3. Two people approve the same draft in the same second, one after editing it. Follow both through `runs.decide`.
4. A worker stalls for 40 s inside `adapter.deliver`. What does the next worker do, and why?
5. What would it take to add a sixth tool, say `draft_slack_dm`? Which files change, and which eval is needed?

---

*Rewritten on 29 November 2026 for the `fix/review-findings` branch, from the code itself. The first version
(28 November, commit `3c1ceee`) was built from a graphify graph and described bugs that have since been fixed.
The local graph in `graphify-out/` still shows that older code; run `/graphify --update` to refresh it.*
