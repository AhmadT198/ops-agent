-- A decision is bound to the exact text the person saw, and records when its effect was applied,
-- so a resume that died half-way can be found and finished (see opsagent.sweeper).
ALTER TABLE decisions ADD COLUMN IF NOT EXISTS version INT;
ALTER TABLE decisions ADD COLUMN IF NOT EXISTS body TEXT;
ALTER TABLE decisions ADD COLUMN IF NOT EXISTS applied_at TIMESTAMPTZ;
-- Decisions from before this migration are history: never act on them again.
UPDATE decisions SET applied_at = created_at WHERE applied_at IS NULL;

-- started_at is the first attempt. Waiting for the provider's search to catch up has to be
-- measured from the latest one.
ALTER TABLE outbox ADD COLUMN IF NOT EXISTS last_attempt_at TIMESTAMPTZ;
ALTER TABLE outbox ADD COLUMN IF NOT EXISTS in_flight BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE outbox ADD COLUMN IF NOT EXISTS checks INT NOT NULL DEFAULT 0;
ALTER TABLE outbox ADD COLUMN IF NOT EXISTS next_try_at TIMESTAMPTZ;   -- planned retry; the sweeper leaves it alone until then
ALTER TABLE outbox ADD COLUMN IF NOT EXISTS queued_at TIMESTAMPTZ NOT NULL DEFAULT now();  -- approved, or retried by a person
UPDATE outbox SET queued_at = created_at;
UPDATE outbox SET last_attempt_at = started_at WHERE last_attempt_at IS NULL;

-- One draft can only ever be sent once, whatever its version.
CREATE UNIQUE INDEX IF NOT EXISTS outbox_one_per_proposal ON outbox (proposal_id);
