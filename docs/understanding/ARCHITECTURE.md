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
5. `coverage_check` makes sure every overdue task has a draft, and that telling the client never replaces asking the owner. A client still waiting for an answer after that becomes a note to the ops lead.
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
  W[Web pages<br/>Next.js] -- "/api rewrite" --> API
  S[Slack] -- "commands, buttons" --> API
  QS[QStash<br/>queue + schedules] -- "signed POST" --> API
  API[FastAPI<br/>api/*.py] -- "start, decide" --> G[LangGraph run<br/>graph/graph.py]
  API -- "worker" --> O[Outbox<br/>outbox/service.py]
  API -- "every 15 min" --> SW[Sweeper<br/>sweeper.py]
  G <-- "drafts, paused runs" --> P[(Postgres)]
  G -- "approved" --> O
  O -- "publish" --> QS
  O -- "deliver / find" --> M[Mail<br/>sandbox or Gmail]
  SW -- "re-queue" --> QS
  SW -. "finish decisions" .-> G
  style G stroke-width:3px
  style O stroke-width:3px
```

The two thick boxes hold the guarantees: nothing goes out unapproved (the graph), and what is approved goes out
once (the outbox). Everything else writes to Postgres too; those lines are left out.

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
| **Facts** | Deterministic reading of messy rows: dates, statuses, owners, headers, duplicate IDs, and whether a task waits on the client | `tools/normalize.py`, `models.py` | — (pure functions) | `dateparser` |
| **Draft rules** | Tool schemas, and what may be drafted: scope, recipients, no repeats, no unsupported claims to clients, no client update nobody needs | `tools/agent_tools.py` | — (pure functions) | facts |
| **LLM providers** | The model chain (NIM / Gemini / Ollama / Anthropic), costs, record and replay | `llm.py`, `config.py`, `cassette.py` | the price table | provider SDKs |
| **Outbox (exactly-once)** | Enqueue once per draft, claim, deliver, reconcile, retry later, give up visibly | `outbox/service.py`, `kv.py`, `queue.py` | `outbox`, send events in `audit_log` | mail adapters, Redis, QStash |
| **Sweeper** | Finishes lost sends, half-applied decisions and dead runs. After 24 h it asks a person instead | `sweeper.py` | — | outbox, runs, queue |
| **Connectors** | Where data comes from and mail goes: fixtures for demo and Slack, Sheets and Gmail for real mode | `connectors/*.py`, `workspace.py` | `sandbox_mailbox`, encrypted OAuth tokens, `relative_due_dates` | Google APIs (httpx) |
| **Slack** | `/ops run`, Approve/Edit/Reject cards, who may decide | `slack/app.py`, `slack/blocks.py`, `api/slack_routes.py` | Slack coordinates on `proposals` and `runs` | runs, QStash |
| **Ops lead admin** | Google sign-in, Gmail + Sheets, contacts, timezone, schedule, lead decisions, live send status, retry any unsent email. **Approving here sends real email** | `api/admin.py`, `web/components/AdminView.tsx`, `ScheduleField.tsx`, `TimezoneField.tsx`, `web/lib/schedule.ts` | the `real` workspace and its QStash schedule | google connector, guard |
| **Guards** | Sandbox cookie, Turnstile, per-IP limits, daily ceiling on recorded runs, LLM budget (reserved, then settled), cron secret | `security/guard.py` | cookies, Redis counters | kv, Cloudflare |
| **Trace** | Ordered event log per run, also the live stream | `trace/recorder.py` | `trace_events` | db, LangGraph stream writer |
| **Web UI** | Today, Approvals, Outbox, Runs & trace, Admin, Video. Every page shows a failed load and recovers. `Nav.tsx` decides by path whether a page may say "no real email is sent" | `web/lib/api.ts`, `web/components/*.tsx` | — | `/api/*` |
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
| `waiting_on_client` (`tools/normalize.py`) | Decides whether the client may be written to unasked, and whether the owner must be asked | Both scope rules at once. A note alone must never set it: that is how an injected cell switched the rules off (eval 21) |
| `RunState` (`graph/graph.py`) | Saved in checkpoints | Renaming fields breaks runs already paused in Postgres |

---

## Key flows

### 1. A visitor clicks **Run now**

1. **Run now** stays disabled until `/api/demo/state` has answered, because that answer carries the sandbox cookie: a run sent earlier would get a second sandbox and its drafts would vanish. Then `TodayView` calls `startRun`, which POSTs `/api/demo/runs` with the browser's timezone and reads the event stream (`web/lib/api.ts`). Next.js rewrites it to the API project (`web/next.config.ts`). **E**
2. `guard.demo_workspace` resolves the sandbox from a signed cookie. The cookie can only open a demo workspace, and new ones are limited per IP. **E**
3. `demo_run` checks, in order: the per-IP limit (first, so a refusal doesn't spend the one-time human check), Turnstile, then `reserve_budget`, which takes the run's budget in one atomic step (`api/app.py`, `security/guard.py`). A visitor whose check fails or hangs can ask for the recorded run (`HumanCheck.tsx`, `recorded: true`): it skips Turnstile and the AI budget, keeps the per-IP limit, has a daily ceiling for everyone together (`check_recorded_limit`), and doesn't count as passing the check. **E**
4. `demo_events` streams the run live with a 45 s deadline and Gemini first, or replays the recorded run when the budget is spent. `settle_run` corrects the budget afterwards, also when the visitor leaves mid-run. **E**
5. `load_context` renders the fixtures around the run's date. `check_columns` fails loudly if the sheet has no Task or Due column; `normalize_rows` does the rest (`graph/graph.py`, `tools/normalize.py`). **E**
6. `agent` walks the model chain in `_invoke_with_fallbacks`: a 120 s circuit breaker, the deadline, and `_require_usable`, which sends empty or cut-off replies to the next model. **E**
7. `tools` runs `validate_draft`, then `insert_proposal`. A bad call comes back to the model as a `ToolError`, including wrong argument types. **E**
8. A client update that oversells late work or promises an outcome raises `ToneError`. After 2 rewrites the draft is accepted with a warning to the approver, so the wording rule can't drop a client's question. An update is refused outright if that client hasn't written in 14 days (`clients_in_touch`) and no overdue task in it waits on a client. **E**
9. `coverage_check` nudges up to 2 times in all: first about unanswered clients, then about overdue tasks without a draft and tasks whose owner wasn't asked (`_owners_not_asked`, `owner_to_chase`). Then it adds a safety-net note per task still open and per client still waiting, quoting their questions. `route_after_coverage` sets `awaiting_approval` and sends one `approval` per draft, each of which calls `interrupt()`. **E**
10. If every model fails before the first draft, the demo and Slack switch to the recorded run. A real workspace gets safety-net notes instead. **E** `demo_events`, `slack/app.py` `job_run`, `graph.agent`

### 2. Approve, then exactly one send

![The crash case, step by step](../img/exactly-once.svg)

*Also as a page: [diagram-exactly-once.html](diagram-exactly-once.html).*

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
7. The pages follow a send instead of showing one snapshot. `OutboxView` (demo) and `AdminView` (real) ask again every 1.5 s, then every 8 s, while something is `queued` or `sending`; `/api/admin/workspace` also returns the last five sent. Each look may trigger a sweep, at most every 20 s (`sweep_quietly`). **E**

### 3. Slack

1. Bolt verifies the signature (**I**: standard Bolt behaviour), acknowledges within 3 s, and queues the work as a QStash job. A redelivered job finds its run already exists and stops (`runs.run_id_for_job`). **E**
2. Each button carries `draft|version`. `can_decide` is checked on the click and again in the job. Real drafts: only an ops lead of that workspace or the mapped assignee. The public sandbox: anyone, unless the draft is assigned. **E**
3. The card shows the whole draft, over several blocks if needed, with Slack's control characters escaped (`slack/blocks.py`). **E**
4. `job_decision` calls the same `runs.decide` as the web. **E**

### 4. Daily scheduled run (real mode)

1. `/admin` offers days and a time, and a timezone taken from the device until one is saved. It stores cron (`web/lib/schedule.ts`: `parse`, `toCron`); cron it can't show as days and a time is displayed and kept exactly as it is. `_set_schedule` creates the new QStash schedule (`CRON_TZ=…`) before deleting the old one. **E**
2. `scheduled_run` verifies the signature and runs with a 220 s budget. With a Slack channel set, it posts a card per draft, or one message if the run failed. Without one, drafts wait in `/admin` and nobody is notified. **E**
3. `load_context` reads the whole sheet, and Gmail **only for threads with known contacts**, never the ops lead's inbox. HTML-only and bottom-posted emails are read too (`gmail._body_text`). **E**
4. "Today" is the workspace's timezone. Relative dates ("EOW") count from the day `workspace.due_anchors` first saw them, so they can become overdue. **E**
5. Approved notes are emailed to an ops lead: the one who approved, if that's who it was (`outbox.note_recipient`). **E**

### 5. When something is lost

`sweeper.sweep` runs every 15 minutes (QStash schedule, `/api/cron/sweep`), nightly, and when someone
opens a page with unfinished work. Anything quiet for 60 s is picked up, except retries that are
planned for later: **E**
- runs still `running` after 6 minutes become `failed`, and the undecided drafts of a failed run become `closed` (`runs.close_drafts`), because nobody can ever decide them;
- recorded decisions that never took effect are resumed;
- `queued` and `sending` rows are queued again;
- anything older than 24 hours is handed to a person instead, because it may no longer make sense. A queued email becomes `failed` with a Retry. An approval that never took effect goes back to `pending` with the reason on it and a **new version**, so no old tab or redelivered click can approve it unseen; in Slack its card gets its buttons back (`runs.reopen_expired`, under the run's lock).

---

## Data

Postgres, `backend/src/opsagent/db/migrations/001_init.sql` (+ `002` to `005`). Rows are scoped to a workspace directly, or through their run or draft.

| Table | Holds | Written by |
|---|---|---|
| `workspaces` | Each workspace has a kind: `demo`, `slack_demo` or `real`. It also stores settings and the Fernet-encrypted Google tokens | guard, workspace, admin, google connector |
| `people` | Contacts, with role and email | fixtures, admin |
| `runs` | Status, model, tokens, cost, Slack coordinates | runs, graph `agent` |
| `proposals` | Drafts: kind, task IDs, recipient, original and current body, reason, version, status (`pending`, `approved`, `rejected`, `sent`, `failed`, `closed`) | graph `tools` / `coverage_check` / `approval` |
| `proposal_edits` | Version history, used for tracked changes | `runs.edit` |
| `decisions` | At most one per proposal (unique): actor, source, and the exact version and body approved. `applied_at` is empty until it took effect. Deleted if it expires unapplied; the audit log keeps who approved what | `runs.decide`, `approval`, `reopen_expired` |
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
| **Cloudflare Turnstile** | The human check | Live runs are refused; the page offers the recorded run instead (tested on the live site with Cloudflare blocked). The API won't start in production without its secret. **E** |
| **Slack** | Cards and the slash command | Only the Slack path is affected. **I** |
| **Langfuse** | Optional tracing | Not used when its keys are unset. **E** |

---

## Surprises and risks

**Risks to know about**

1. **Exactly once on Gmail rests on one documented behaviour**: sending a draft deletes it. What Gmail answers when a consumed draft is sent again is undocumented, so nothing depends on it alone. The normal path has run against real Gmail (two sends on 29 November, one attempt each); the crash path only against a faulty fake. **E**
2. **The rules about who may be written to lean on word lists and flags** (`unsupported_claims`, `_NOT_DONE`, `_CLIENT`). They catch what they list. A task whose status already says "blocked" can still be swayed by a note that mentions the client. A person reads every draft. **E**
3. **A relative date counts from the first run that saw it**, not from when it was typed. Without daily runs the two can differ by days. **E** `workspace.due_anchors`
4. **Live evals vary.** The same scenarios against a live model failed on different ones (17, 14, 01, 21) before the rules moved into code. Passing 25/25 means it passed then. **I**: from the runs of 28 to 30 November.
5. **The duplicates count covers only the simulated mailbox** (`mail.duplicates`). Gmail duplicates are prevented, not counted. **E**

**Operations**

6. **Deploying is manual, API first, then web, and migrations before both** (`make migrate`). Vercel refuses GitHub's merge commits, whose author it can't match; deploy from the last ordinary commit after checking its tree equals `main`. **E** for the steps; **I** for the reason, from Vercel's error on 29 November.
7. **The API fails closed.** A deployment, including a Vercel preview, without its secrets doesn't start. **E** `Settings.require_safe`
8. **`/admin` and the demo share one site**, so labels depend on the path (`isReal` in `Nav.tsx`). A new page that sends real email must be added there, or it will claim that none is sent. **E**

**Left over**

9. **Dead code:** nothing calls `sheets.read_public`, so `GOOGLE_SHEETS_API_KEY` does nothing, though `docs/SETUP.md` still asks for it. The demo's tracker is `fixtures/demo.yaml`. The `approvals/` package is empty. **E**
10. **Two tracing systems.** `trace_events` (public, own table) and optional Langfuse overlap on purpose: the Trace page must work without an account. **I**

## Open questions

- Does a real scheduled run work end to end in production? Creating one with `CRON_TZ=` is tested against a stand-in for QStash only. **A**: switch on Automatic run once and look for drafts after its time.
- Do real Slack cards and sends work? **A**: only tested with stand-ins.
- What happens to a run paused for a week, when Gmail's Testing-mode token has expired? The approval is saved and the send ends as `failed` with "reconnect Gmail". **A**: the code reads that way; not tried with a really expired token.
- How do Vercel and Supabase behave in a real outage? The drills stopped local containers. **A**
- Do the date and time pickers in `/admin` behave in Safari and Firefox? **A**: the browser tests run in Chromium.

## Suggested questions

1. What exactly does `make kill-test` kill, and between which two lines of `_send_locked`?
2. Trace a rejection with a reason all the way into the next run's prompt.
3. Two people approve the same draft in the same second, one after editing it. Follow both through `runs.decide`.
4. A worker stalls for 40 s inside `adapter.deliver`. What does the next worker do, and why?
5. What would it take to add a sixth tool, say `draft_slack_dm`? Which files change, and which eval is needed?

---

*Refreshed on 30 November 2026 on `close-three-gaps`, which starts from `6185040` (`main`, as deployed). The first version (28 November,
`3c1ceee`) came from a graphify graph; it was rewritten from the code on 29 November. Re-read this time: everything
changed since then, the sweeper, `coverage_check`, the scheduled run, and every name cited above (all exist). Not
re-read: Slack, evals, the recordings in `fixtures/cassettes/`, the video scripts and lockfiles. The local graph in
`graphify-out/` still shows the 28 November code; `/graphify --update` refreshes it.*
