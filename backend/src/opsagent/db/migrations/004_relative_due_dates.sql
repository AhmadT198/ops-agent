-- "EOW" in a tracker only means something relative to the day it was typed, which a sheet doesn't
-- record. The closest thing known is the first run that saw it, so that day is kept.
CREATE TABLE IF NOT EXISTS relative_due_dates (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    task_key     TEXT NOT NULL,
    due_raw      TEXT NOT NULL,
    first_seen   DATE NOT NULL,
    PRIMARY KEY (workspace_id, task_key)
);
