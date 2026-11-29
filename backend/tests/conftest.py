"""Tests create and delete workspaces and apply migrations, so they only ever run against a local
database. `.env` is ignored: it may point at the real one."""

import os
from urllib.parse import urlparse

os.environ["OPSAGENT_NO_DOTENV"] = "1"
os.environ["ENV"] = "test"
os.environ.setdefault("QUEUE_MODE", "inline")

import pytest

from opsagent import db, workspace
from opsagent.config import get_settings


def pytest_configure():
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
