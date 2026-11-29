"""Create (or update) the QStash schedule that runs the sweeper every 15 minutes in production.

Run once after deploying, with the production QSTASH_* and PUBLIC_BASE_URL in the environment:
    uv run --project backend python scripts/schedule_sweep.py
The schedule has a fixed ID, so running it again updates the same one. 96 messages a day, well
inside QStash's free quota.
"""

from urllib.parse import urlparse

from opsagent.config import get_settings
from qstash import QStash

s = get_settings()
if urlparse(s.public_base_url).scheme != "https":
    raise SystemExit(f"PUBLIC_BASE_URL is {s.public_base_url}, not the deployed API. Nothing was changed.")
sid = QStash(s.qstash_token, base_url=s.qstash_url).schedule.create(
    destination=f"{s.public_base_url}/api/cron/sweep", cron="*/15 * * * *", schedule_id="ops-agent-sweep", retries=1,
)
print(f"schedule {sid}: every 15 minutes -> {s.public_base_url}/api/cron/sweep")
