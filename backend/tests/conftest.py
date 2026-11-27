import os

os.environ.setdefault("QUEUE_MODE", "inline")
os.environ.setdefault("ENV", "test")

import pytest  # noqa: E402

from opsagent import db, workspace  # noqa: E402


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
