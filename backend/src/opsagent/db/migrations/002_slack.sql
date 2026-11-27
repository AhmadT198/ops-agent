-- Slack message coordinates for each proposal card, so decisions can update the card.
ALTER TABLE proposals ADD COLUMN IF NOT EXISTS slack_channel TEXT;
ALTER TABLE proposals ADD COLUMN IF NOT EXISTS slack_ts TEXT;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS slack_channel TEXT;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS slack_ts TEXT;
