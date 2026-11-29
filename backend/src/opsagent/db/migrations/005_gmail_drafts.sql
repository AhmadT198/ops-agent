-- A Gmail send goes through a draft whose ID is stored before it is sent. Afterwards the draft's
-- existence says whether the email went out, without depending on Gmail's search index.
ALTER TABLE outbox ADD COLUMN IF NOT EXISTS draft_id TEXT;
ALTER TABLE outbox ADD COLUMN IF NOT EXISTS draft_thread_id TEXT;
