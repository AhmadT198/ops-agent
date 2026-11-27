-- Ops Agent schema. Every row is scoped to a workspace (demo sandbox, Slack sandbox, or real).
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS workspaces (
    id            TEXT PRIMARY KEY,
    kind          TEXT NOT NULL CHECK (kind IN ('demo', 'slack_demo', 'real')),
    name          TEXT NOT NULL DEFAULT '',
    sheet_id      TEXT,
    slack_channel TEXT,
    schedule_cron TEXT,
    tokens_enc    TEXT,            -- Fernet-encrypted Google OAuth tokens (real workspaces only)
    settings      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS people (
    workspace_id  TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    email         TEXT,
    role          TEXT NOT NULL DEFAULT 'team',   -- team | client | freelancer | ops_lead
    slack_user_id TEXT,
    PRIMARY KEY (workspace_id, name)
);

CREATE TABLE IF NOT EXISTS runs (
    id            TEXT PRIMARY KEY,
    workspace_id  TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    trigger       TEXT NOT NULL,                  -- web | slack | schedule | eval | replay
    status        TEXT NOT NULL DEFAULT 'running',-- running | awaiting_approval | complete | failed
    model         TEXT NOT NULL DEFAULT '',
    input_tokens  INT NOT NULL DEFAULT 0,
    output_tokens INT NOT NULL DEFAULT 0,
    llm_calls     INT NOT NULL DEFAULT 0,
    cost_usd      NUMERIC(12, 6) NOT NULL DEFAULT 0,
    paid_cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0,
    as_of_date    DATE NOT NULL,
    summary       JSONB NOT NULL DEFAULT '{}'::jsonb,
    error         TEXT,
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS runs_ws_idx ON runs (workspace_id, started_at DESC);

CREATE TABLE IF NOT EXISTS proposals (
    id            TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    workspace_id  TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('stakeholder_update', 'followup_email', 'task_note')),
    task_ids      TEXT[] NOT NULL DEFAULT '{}',
    to_name       TEXT NOT NULL DEFAULT '',
    to_email      TEXT,
    subject       TEXT NOT NULL DEFAULT '',
    body_original TEXT NOT NULL,
    body_current  TEXT NOT NULL,
    version       INT NOT NULL DEFAULT 1,
    reason        TEXT NOT NULL,
    assignee      TEXT,                           -- person allowed to approve (plus ops leads)
    status        TEXT NOT NULL DEFAULT 'pending',-- pending | approved | rejected | sent | failed
    interrupt_id  TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS proposals_run_idx ON proposals (run_id);
CREATE INDEX IF NOT EXISTS proposals_ws_status_idx ON proposals (workspace_id, status);

CREATE TABLE IF NOT EXISTS proposal_edits (
    id            BIGSERIAL PRIMARY KEY,
    proposal_id   TEXT NOT NULL REFERENCES proposals(id) ON DELETE CASCADE,
    version       INT NOT NULL,
    body_before   TEXT NOT NULL,
    body_after    TEXT NOT NULL,
    actor         TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS decisions (
    id            BIGSERIAL PRIMARY KEY,
    proposal_id   TEXT NOT NULL REFERENCES proposals(id) ON DELETE CASCADE,
    decision      TEXT NOT NULL CHECK (decision IN ('approve', 'reject')),
    actor         TEXT NOT NULL,
    source        TEXT NOT NULL,                  -- web | slack | eval
    reason        TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (proposal_id)                          -- one final decision per proposal
);

CREATE TABLE IF NOT EXISTS feedback (
    id            BIGSERIAL PRIMARY KEY,
    workspace_id  TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    proposal_kind TEXT NOT NULL,
    reason        TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The exactly-once ledger. One row per approved send, keyed by idempotency key.
CREATE TABLE IF NOT EXISTS outbox (
    idempotency_key TEXT PRIMARY KEY,
    proposal_id   TEXT NOT NULL REFERENCES proposals(id) ON DELETE CASCADE,
    workspace_id  TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    channel       TEXT NOT NULL,                  -- sandbox | gmail | note
    message_id    TEXT NOT NULL UNIQUE,           -- deterministic RFC 5322 Message-ID
    to_email      TEXT,
    subject       TEXT NOT NULL,
    body          TEXT NOT NULL,
    state         TEXT NOT NULL DEFAULT 'queued', -- queued | sending | sent | failed
    attempts      INT NOT NULL DEFAULT 0,
    skipped_retries INT NOT NULL DEFAULT 0,       -- retries that were safely skipped
    provider_id   TEXT,
    last_error    TEXT,
    started_at    TIMESTAMPTZ,
    sent_at       TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS outbox_ws_idx ON outbox (workspace_id, created_at DESC);

-- The demo's simulated "external" mail server. Deliberately separate from the outbox:
-- a crash between delivery here and the outbox update is the failure we must survive.
CREATE TABLE IF NOT EXISTS sandbox_mailbox (
    id            BIGSERIAL PRIMARY KEY,
    workspace_id  TEXT NOT NULL,
    message_id    TEXT NOT NULL,                  -- NOT unique: duplicates must be observable
    to_email      TEXT,
    subject       TEXT NOT NULL,
    body          TEXT NOT NULL,
    headers       JSONB NOT NULL DEFAULT '{}'::jsonb,
    delivered_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sandbox_mailbox_msg_idx ON sandbox_mailbox (message_id);

CREATE TABLE IF NOT EXISTS trace_events (
    id            BIGSERIAL PRIMARY KEY,
    run_id        TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    seq           INT NOT NULL,
    kind          TEXT NOT NULL,                  -- step | tool_start | tool_end | llm | interrupt | decision | send | skip | error
    name          TEXT NOT NULL,
    label         TEXT NOT NULL DEFAULT '',       -- human-readable progress line
    input         JSONB,
    output        JSONB,
    actor         TEXT,
    duration_ms   INT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, seq)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id            BIGSERIAL PRIMARY KEY,
    workspace_id  TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    run_id        TEXT,
    proposal_id   TEXT,
    actor         TEXT NOT NULL,
    action        TEXT NOT NULL,
    detail        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_ws_idx ON audit_log (workspace_id, created_at DESC);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
