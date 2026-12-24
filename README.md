# Ops Agent: an approve-first AI operations assistant

[![CI](https://github.com/AhmadT198/ops-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/AhmadT198/ops-agent/actions/workflows/ci.yml)
[![Evals (live model)](https://github.com/AhmadT198/ops-agent/actions/workflows/evals.yml/badge.svg)](https://github.com/AhmadT198/ops-agent/actions/workflows/evals.yml)

An AI assistant that reads a small agency's messy project tracker and client emails, works
out what slipped, and drafts the client update and the follow-ups. **It never sends
anything without a human click**, and an approved email goes out exactly once, even if
the worker crashes mid-send.

**[Try the live demo](https://ops-agent-two.vercel.app)** (no login, about a minute) ·
**[Watch the 2-minute video](https://ops-agent-two.vercel.app/video)**

[![The 2-minute tour](web/public/video-poster.jpg)](https://ops-agent-two.vercel.app/video)

## Try it in a minute

1. Open the demo and click **Run now**. Watch the agent read the tracker, find the 3
   overdue tasks and draft.
2. **Decide:** the drafts come up on the same page, one at a time: a client update and two
   follow-ups, each with *why* it was drafted. **Edit** one (tracked changes), **hold to approve** two,
   **Reject** one with a reason. Approving sends an email, so the button has to be held for a moment;
   from the keyboard, one press is enough.
   Press *Try to break it* before approving to crash the app right after it sends.
3. **Sent:** what went out, and to whom. On the **Outbox** page, press **Try sending it again**: nothing is sent twice.
   The run ends on **3 drafted · 2 approved · 1 rejected**, and the cost.
4. **Open trace:** every tool call with its input and output, every model decision,
   and who approved what. **Approvals**, **Outbox** and **Runs & trace** are also pages of their own.

The people and companies in the demo are made up, and their names say so (Demo Writer, Demo Photographer).
The video was recorded before the current design, so it shows the earlier look and names.

| Approvals with tracked changes | Outbox: exactly once | Trace |
|---|---|---|
| ![Approvals](docs/img/approvals.png) | ![Outbox](docs/img/outbox.png) | ![Trace](docs/img/trace.png) |

---

## The business case

**Problem.** Small agencies run client work from a hand-kept spreadsheet and a pile of
email threads. Every morning someone works out what slipped, chases the people
responsible, and writes the client a status update. It takes an hour, it's easy to miss
something, and it's the work most likely to annoy a client when it's late.

**Constraint.** Nobody will let an AI email their clients unsupervised. One wrong or
duplicated email to a client costs more than the hour it saves.

**Decision.** An agent that does the reading and the drafting, but **never sends or
changes anything without a human click**:

- It reads the tracker and recent threads, and works out what is overdue: the due date has
  passed and it isn't done. That part is code, and it never guesses a date.
- It drafts the client update and the follow-ups, each with the **reason** it was
  drafted and the evidence behind it.
- A person approves, edits (with tracked changes) or rejects each draft in Slack or the
  web view. Rejection reasons are fed back into the next run.
- An approved email goes out **exactly once**, even if the worker crashes mid-send and
  the job is retried.
- Every tool call, model decision and approval is in a trace anyone can read.

**Result.** On the sample tracker, one click produces correct drafts for every overdue
task in about 6 seconds, for **$0.00** on the Gemini free tier (≈ **$0.0045 per run** at
paid rates, about **$0.45 per 100 runs**; the recorded run cost $0.0103, because the model drafted one email per call). The 25-scenario eval suite passes in CI, and a
kill-the-worker test proves there are no duplicate sends.

---

## How it works

```mermaid
flowchart LR
  T[Run now: web / Slack / daily QStash schedule] --> L[load_context<br/>tracker rows + email threads]
  L --> A[agent: LLM with 5 tools]
  A <--> X[tools: summarize_project, find_overdue_tasks,<br/>draft_stakeholder_update, draft_followup_email, create_task_note]
  A --> C{coverage_check<br/>every overdue task + every client question has a draft?}
  C -- no --> A
  C -- yes --> F[fan-out: one approval per draft<br/>interrupt and wait, checkpointed in Postgres]
  F -->|human approves in web or Slack| O[outbox: idempotency key + Redis lock]
  O --> Q[QStash worker, retries] --> M[(Gmail / sandbox mailbox)]
  F -->|human rejects + reason| FB[(feedback, used by the next run)]
  A & F & O --> TR[(trace_events + audit_log)]
```

- **LangGraph** runs the agent loop. Each draft gets its own `interrupt()`. The run is
  checkpointed in Postgres and resumed per draft, from the web or Slack, by whoever
  decides it.
- **Draft tools only propose.** They validate against the real data: recipients must be
  known contacts, follow-ups go only to the task's owner, client updates only to
  clients. Nothing in the agent can send.
- **Facts are code, judgement is the model.** Messy dates (`25/11/2026`, `Nov 23`, `EOW`,
  `Dec 28` read in January), statuses (`Done ✅`) and owners (`Demo Photographer (freelance)`,
  `Client - Demo Customer`) are normalised deterministically. The model decides who to write to
  and what to say.
- **A date is read or it is flagged, never guessed.** "18", "December", or `5/11` in a sheet that doesn't show which way
  round it writes dates, stay unread. Where a cell mentions several dates ("was Dec 18, now Dec 28") or misspells one, a
  model may pick one **of the dates written there**, and only if code can account for every number, weekday and month in
  the cell. Code refuses anything else, and the tracker and the draft say "read by
  AI". Unsure wording ("maybe", "?") and anything still unread goes to a person as a note.
- **Exactly-once sends.** Each approved draft has an idempotency key and a deterministic
  `Message-ID`. The worker takes a Redis lock. If a retry finds the row half-sent, it asks
  the mail provider whether that Message-ID already exists before sending, so a crash
  between "delivered" and "recorded" never produces a second email. On Gmail the email is saved as
  a draft first and its ID stored before it is sent. Sending deletes the draft, so after a crash
  the draft says whether the email went out, without waiting for Gmail's search. A draft that is
  gone with no sent copy goes to a person, never to an automatic resend. Each attempt is also
  claimed in Postgres, so a lock that expires under a slow worker can't cause a second send.

  ![A worker crashes after Gmail sent the email and before that was recorded. The retry asks Gmail whether the draft is still there, learns that it was sent, and records it without sending again.](docs/img/exactly-once.svg)

- **Approved means that exact text.** A decision names the version the person was looking at.
  Checking it, saving an edit and recording the decision are one transaction, and the send
  uses the text stored with the decision. If someone changed the draft meanwhile, the approval
  is refused and the new version is shown.
- **Nothing approved gets stuck.** Retries are queued with a delay that outlasts a provider
  outage. A sweeper (every 15 minutes, and whenever someone opens a page with unfinished work)
  finishes lost sends and decisions. After 24 hours it stops and asks a person instead.
- **Honest by rule, not by request.** A client update that covers late work has to say so, can only
  describe progress the way the tracker does, and can't promise an outcome. The model is asked to
  rewrite; if it won't, the approver sees a warning on the draft.
- **Prompt-injection safe by construction.** Tracker cells and email bodies are fenced as
  untrusted data. Even if the model were fooled, the draft tools reject unknown
  recipients, and nothing is sent without a human.

### Stack

| Layer | Choice |
|---|---|
| Agent | Python 3.12, LangGraph (interrupts, Postgres checkpointer) |
| LLM | Two free tiers with automatic fallback: NVIDIA NIM (Nemotron) for runs nobody is watching, Gemini first for the live web demo because it answers faster. The provider is a config switch, so Claude works too |
| API | FastAPI on Vercel Python functions |
| State | Postgres (Supabase): checkpoints, proposals, outbox, audit, traces |
| Locks, limits, schedule | Upstash Redis + QStash |
| Approvals | Next.js web view (public demo) and Slack (Bolt: `/ops run`, the same Approve / Edit / Reject buttons) |
| Web | Next.js 16, Tailwind, Motion |
| Tracing | Own `trace_events` (public Trace page) + Langfuse (optional) |
| CI | GitHub Actions: tests, 25-scenario eval replay, web build; live evals nightly |

---

## Proof

| Claim | How it's checked |
|---|---|
| A correct draft for every overdue task | `coverage_check` node, plus eval scenarios 01–07 and 14–17 |
| Exactly one email, even after killing the worker mid-send | `make kill-test`, in CI on every push (real `os._exit` after delivery, restart, QStash retry) and eval scenarios 23–25 |
| Nothing is sent without approval | Every eval asserts the outbox is empty before any decision |
| Rejections change the next run | Eval scenarios 18–19 |
| Injected instructions are ignored | Eval scenarios 20–21 |
| Trace shows every tool call and who approved it | `/runs?id=…`, and `tests/test_flow_replay.py` |
| What was approved is what is sent | `tests/test_approvals.py`, including races and crashes half-way |
| A due date is never guessed | `tests/test_messy_dates.py` (about 130 texts), `tests/test_date_reader.py`, and `python -m evals.date_reading` against the live model |
| Failures are visible and recover | `tests/test_failures.py`, and 122 browser tests on the real stack |

```text
$ make kill-test
▶ Running the agent on the demo tracker…
✓ 3 drafts. Approving the stakeholder_update to Demo Customer
💥 worker (pid 177069) exited with code 1 after the provider accepted the email
↻ worker restarted (pid 177150); waiting for QStash to retry…
✓ outbox: sent · deliveries: 1 · attempts: 1 · duplicates: 0
✓ audit: the retry found the earlier delivery (reconciled) and did not send again
✓ manual retry: Already sent, skipped safely
PASS: killed mid-send, restarted, exactly one email.
```

**The eval suite** (`backend/evals/`) has 25 YAML scenarios: overdue tasks, messy dates,
ambiguous or missing owners, missing data, clients asking for status, finished work,
learning from rejections, prompt injection, an empty tracker, and three idempotency
cases. Every check is deterministic; no LLM grades another LLM. PRs run them in replay
mode from recorded responses (no API key, 2 seconds). `main` and a nightly job run them
live against the model.

## What broke, and how I fixed it

The suite is green because of these, not in spite of them. Each one was a real failure
during the build, and each now has a test or an eval guarding it.

| What broke | How it showed up | Fix | Guarded by |
|---|---|---|---|
| A crashed send stayed stuck in `sending` | `make kill-test`: the dead worker's 60 s Redis lock outlived every QStash retry, so the retries bounced off the lock until they ran out | 10 s lock, exponential retry backoff (4 s, 8 s, 16 s…), so a retry lands after the lock expires and reconciles by Message-ID | kill test, evals 23–24 |
| Two people approving the same draft at once both got "OK" | eval 25 (two approvals racing) failed | Only the same person can re-submit a decision; anyone else gets a conflict | eval 25 |
| The model drafted things nobody needed: notes for healthy tasks, follow-ups to people who didn't own the task | live eval runs | Scope rules in the draft tools: follow-ups only to the task's owner and only when overdue, client updates only to clients. The model gets the rejection back and corrects itself | evals 08–13, 16–17 |
| On a slow first visit, the drafts could vanish: Approvals said "No drafts yet" | One browser test failing once; it had sent the run before the sandbox cookie arrived, so the server made two sandboxes | Nothing runs until the sandbox exists | Browser test that holds the first answer back |
| Text in a tracker cell could switch a rule off: an injected note with the words "client list" made the task count as waiting on the client | Live eval 21, run before merging the rules below | Only the owner or the status can say a task waits on the client. A note counts only if the status already says it's stuck | `test_scope_rules.py`, eval 21 |
| The ops lead's page showed an email as "queued" after it had arrived, then lost it on reload | First real Gmail send | The page follows a send until it's done, and lists what was sent | Browser tests |
| A client got an update nobody asked for, and an overdue task was mentioned to the client while its owner was never asked | Live evals 01 and 14, failing now and then: the prompt said so, but nothing enforced it | Both are rules in code now. An update is refused unless the client wrote or a late task waits on them; `coverage_check` wants the owner asked, and leaves a note for a person if the model won't | `test_scope_rules.py`, evals 01, 14 |
| Three things could end where nobody looks: a client's question the model wouldn't answer, an approval that expired, and drafts of a failed run | Rereading the code to refresh the architecture map, then running each case; the README promised otherwise | A note to the ops lead that quotes the question; the draft goes back to pending with the reason and a new version; those drafts are closed | `test_nothing_lost.py` |
| A client asked "where are we?" with nothing overdue, and got no reply | eval 15 failed | `coverage_check` now requires a client update for every unanswered client question | evals 14–15 |
| A live eval failed for a reason unrelated to the agent | eval 06: Gemini returned 503 and the fallback model wasn't reachable | Fixed the fallback chain and timeouts. The runner retries infrastructure errors only, never a wrong answer | `evals.yml` |
| The replay evals failed the day after they were recorded (14/25), and recorded demo runs showed old due dates | QA pass on 29 November, a day after everything was green | Evals run on a fixed date. The demo recording stores day offsets | `test_dates.py` (four years of dates) |
| Approving from an old tab sent text that tab never showed | QA: wrong text in 9 of 50 edit/approve races | Decisions carry the version, in one transaction with the edit | `test_approvals.py`, browser tests |
| One failed Gmail attempt left the email on "Sending…" for good | Code review: every queue retry landed inside the window where "not found" means "wait" | Delayed retries, the window counted from the latest attempt, the sweeper, Retry in every state | `test_sending.py` |
| `make kill-test` could print PASS without killing anything | QA: another server was already on port 8000 | Own port, checks its own worker died and that the retry reconciled. Runs in CI | Breaking the protection on purpose makes it fail |
| "Not done" and "50% complete" counted as done | Code review | Whole words, and any sign of unfinished work wins | `test_tracker_reading.py` |
| A client update promised "everything ready for your board meeting", and the evals passed it | Reading the recordings before re-recording one | A rule in the draft tool: no progress or promises the tracker doesn't show, and late work is called late. Evals check it too | `test_honest_updates.py`, evals 04, 14, 15 |
| A model that ran out of tokens read as "nothing to draft" | Re-recording eval 04: every task became a safety-net note | Empty or cut-off replies go to the next model | `test_fallbacks.py` |
| A crashed Gmail send could be sent twice if Gmail's search was more than 2 minutes behind | Asking what "known limit" really meant | Send through a stored draft; its existence is the answer | `test_gmail.py`, random failure sequences |
| "by Friday", read on a Wednesday, meant *last* Friday | Probing the date parser | Relative dates have their own parser, counted from the day they were first seen | `test_relative_dates.py` |
| Approve hung for 32 s while the queue was down | Outage drill with the QStash container stopped | Short client timeouts; the sweeper delivers later | `test_sending.py` |
| Live progress arrived all at once in production | manual check on the deployed site | The Next.js server's gzip was buffering the event stream; compression is off (`next.config.ts`) | manual check |

**Reliability, not one lucky run.** The live suite was run 5 times back to back
(28 November 2026): **125 / 125 scenario runs passed**. Along the way Gemini's free tier
was unavailable 4 times (the runner waited and retried, which never retries a wrong
answer), and in 19 of 110 model-driven scenarios the primary model was overloaded and the
fallback model did the work. The scenarios passed either way. Cost at paid rates:
≈ $0.05 per full suite run.

**Model choice, measured.** When Gemini's free quota ran out, the full live suite was run
on two NVIDIA NIM models with no fallback: Nemotron 3.5 Lightning passed **25 / 25**,
Nemotron 3 Ultra 24 / 25. NIM's free tier has quota to spare but answers in 5-15 s a call
against about 1 s for Gemini, so a demo run takes 30-60 s instead of 6. That decided the
split: Slack, the daily schedule and the evals use NIM first; the public demo, where a
visitor is waiting, tries Gemini first and falls back to NIM.

---

## Run it locally

```bash
# needs Docker, uv, Node 22+ and pnpm
cp .env.example .env              # works as it is; see below for live AI runs
(cd backend && uv sync)
make up                           # Postgres, Redis (+ REST emulator), QStash dev server
make migrate

make api                          # terminal 1: http://localhost:8000
(cd web && pnpm install) && make web  # terminal 2: http://localhost:3000

make test                         # terminal 3: unit + integration tests (ignore .env, local services only)
make evals-replay                 # 25 scenarios, recorded
make kill-test                    # the duplicate-send proof
make e2e                          # browser tests (terminals 1 and 2 running; first set both
                                  # ..._PER_IP_PER_HOUR limits in .env to 1000)
make evals                        # 25 scenarios, live model (needs a key)
```

Without an AI key, **Run now** replays the recorded run and everything after it (approvals,
outbox, trace) is real. For live runs, add `NVIDIA_API_KEY` (free at build.nvidia.com) or
`GOOGLE_API_KEY` (free at aistudio.google.com) to `.env`.

---

## Known limits

- **Exactly once on Gmail** is tested against a fake Gmail server that crashes, times out and lags at
  every step (150 random failure sequences in CI). It relies on Google's documented behaviour that
  sending a draft deletes it. The normal path has run on real Gmail (two sends, one attempt each); the
  crash path has not.
- **Relative dates** ("EOW", "by Friday") count from the first run that saw them, because a sheet
  doesn't record when they were typed. With a daily run that is at most a day off.
- **Dates picked by a model** were right or left to a person on 63 tricky texts, three runs in a row (48 of them
  reached the model, the rest go straight to a person), on one model (`gemini-3.1-flash-lite`). That is a measurement, not a guarantee, so the approver is told. Weekday and month names are
  read in English only.
- **The rules on what a client update may claim** are word lists. They stop the phrases models reach
  for ("great progress", "will be ready"), not every possible overstatement. A person still reads
  every draft.

---

## Cost

| | Per run | Per 100 runs |
|---|---|---|
| Gemini and NVIDIA NIM free tiers | $0.00 | $0.00 |
| Same tokens at paid Flash-Lite rates (~11K tokens/run) | ≈ $0.0045 | ≈ $0.45 |
| Hosting (Vercel Hobby, Supabase, Upstash, QStash free tiers) | $0 | $0 |

The public demo has three guards on **Run now**: a Cloudflare Turnstile check (passed once,
remembered for an hour, because tokens are single-use), a per-IP limit, and a daily
request budget in Redis. When the budget is spent, the demo says so and replays a
recorded run (approvals, outbox and trace stay live). A visitor whose bot check doesn't pass
can play that recorded run too: it needs no check because it uses no AI, and it has the same
per-IP limit plus a daily ceiling for everyone together.

---

## Handover

- **Setup for a real agency:** `docs/SETUP.md` (accounts, keys, Slack manifest, Google OAuth).
  The ops lead signs in at `/admin`, connects Gmail + the tracker sheet, lists the
  people the agent may email, maps Slack IDs, and picks the days, time and timezone of the automatic run.
- **Change the model:** `LLM_PROVIDER` / `LLM_MODEL` / `LLM_FALLBACKS`. For client work,
  `anthropic:claude-…` works through the same interface (`uv add langchain-anthropic`).
- **Add a tool:** add the schema in `tools/agent_tools.py`, handle it in `graph.tools`,
  and add an eval scenario for it.
- **Where things live:** `backend/src/opsagent/graph/` (agent), `outbox/` (exactly-once),
  `slack/`, `connectors/`, `evals/`; `web/components/` (UI; the look is described in `DESIGN.md`).
- **Out of scope by design:** autonomous sending, multi-tenant SaaS and billing, voice, mobile.
