"""Tests create and delete workspaces and apply migrations, so they only ever run against a local
database. `.env` is ignored: it may point at the real one."""

import os
import uuid
from urllib.parse import urlparse

os.environ["OPSAGENT_NO_DOTENV"] = "1"
os.environ["ENV"] = "test"
os.environ.setdefault("QUEUE_MODE", "inline")

import pytest

from opsagent import db, kv, workspace
from opsagent.config import get_settings


def pytest_configure():
    kv.PREFIX = f"opsagent-test:{uuid.uuid4().hex[:8]}:"  # not the counters, budget and answers of the app running here
    s = get_settings()
    for url in filter(None, (s.database_url, s.database_url_direct, s.upstash_redis_rest_url)):
        if urlparse(url).hostname not in ("localhost", "127.0.0.1"):
            pytest.exit(f"refusing to run tests against a remote service ({urlparse(url).hostname})", 2)


@pytest.fixture(scope="session", autouse=True)
def _migrate():
    db.migrate()
    yield
    db.close_pool()


@pytest.fixture
def demo_ws():
    ws = workspace.new_id("test")
    workspace.ensure_fixture_workspace(ws)
    yield ws
    db.execute("DELETE FROM sandbox_mailbox WHERE workspace_id=%s", (ws,))
    workspace.reset(ws)


@pytest.fixture(autouse=True)
def _no_hourly_limits(monkeypatch):
    """Every test shares one address, so the real limits would fail the suite after a few runs in an hour."""

    monkeypatch.setattr(get_settings(), "demo_runs_per_ip_per_hour", 100_000)
    monkeypatch.setattr(get_settings(), "demo_recorded_runs_per_day", 100_000)
    monkeypatch.setattr(get_settings(), "new_sandboxes_per_ip_per_hour", 100_000)
