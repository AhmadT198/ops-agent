"""Runs nobody is watching: Slack, the daily schedule, the ops lead's Run now."""

import pytest
from fastapi.testclient import TestClient

from opsagent import db, kv, runs, workspace
from opsagent.api import admin
from opsagent.api import app as api
from opsagent.config import get_settings
from opsagent.graph import graph
from opsagent.security import guard
from opsagent.slack import app as slack_app
from tests.test_slack import FakeSlack, slack  # noqa: F401 - fixture

client = TestClient(api.app, raise_server_exceptions=False)


@pytest.fixture
def scheduled(demo_ws, monkeypatch):
    fake = FakeSlack()
    monkeypatch.setattr(slack_app, "client", lambda: fake)
    monkeypatch.setattr(get_settings(), "slack_bot_token", "x")
    monkeypatch.setattr(admin, "REAL_WS", demo_ws)
    db.execute("UPDATE workspaces SET slack_channel='C1' WHERE id=%s", (demo_ws,))
    real = runs.stream_run
    monkeypatch.setattr(runs, "stream_run", lambda rid, *a, **k: real(rid, "replay", "demo"))
    return fake


def _post(message_id="m1"):
    return client.post("/api/scheduled/run", json={}, headers={"upstash-message-id": message_id} if message_id else {})


def texts(fake):
    return [kw["text"] for op, kw in fake.calls if op == "post"]


def cards(fake):
    return [kw for op, kw in fake.calls if op == "post" and kw.get("blocks")]


def test_a_redelivered_schedule_does_not_run_twice(scheduled, demo_ws):
    msg = workspace.new_id("m")
    assert _post(msg).json()["drafted"] == 3
    assert _post(msg).json() == {"ok": True, "already_started": True}
    assert len(cards(scheduled)) == 3
    assert db.fetchone("SELECT COUNT(*) AS n FROM runs WHERE workspace_id=%s", (demo_ws,))["n"] == 1


def test_a_redelivered_slack_run_does_not_run_twice(slack):  # noqa: F811
    msg = workspace.new_id("m")
    body, headers = {"channel": "C1", "user_id": "U1"}, {"upstash-message-id": msg}
    assert client.post("/api/slack/jobs/run", json=body, headers=headers).json()["drafted"] == 3
    assert client.post("/api/slack/jobs/run", json=body, headers=headers).json()["already_started"]
    assert len(cards(slack)) == 3


def test_a_failed_scheduled_run_says_so_and_posts_no_cards(scheduled, demo_ws, monkeypatch):
    real = graph._replayed

    def dies_after_drafting(state):
        if state["steps"] >= 2:
            raise RuntimeError("boom")
        return real(state)

    monkeypatch.setattr(graph, "_replayed", dies_after_drafting)
    monkeypatch.setattr(graph, "coverage_check", lambda s: 1 / 0)
    runs.graph.cache_clear()
    try:
        assert _post(workspace.new_id("m")).json()["status"] == "failed"
    finally:
        runs.graph.cache_clear()
    assert cards(scheduled) == [] and len(texts(scheduled)) == 1 and "didn't finish" in texts(scheduled)[0]


def test_no_models_at_all_still_surfaces_every_overdue_task_and_unread_date_in_a_real_workspace(demo_ws, monkeypatch):
    monkeypatch.setattr(graph, "_next_message", lambda s: (_ for _ in ()).throw(RuntimeError("all models failed")))
    from opsagent.connectors import gmail, sheets
    from opsagent.connectors.fixtures import load_raw, render_rows

    monkeypatch.setattr(sheets, "read_rows", lambda ws: render_rows(load_raw("demo"), __import__("datetime").date.today()))
    monkeypatch.setattr(gmail, "recent_threads", lambda ws, emails: [])
    db.execute("UPDATE workspaces SET kind='real' WHERE id=%s", (demo_ws,))
    s = runs.execute_run(runs.create_run(demo_ws, "web"))
    assert s["status"] == "awaiting_approval"
    props = db.fetchall("SELECT kind, task_ids FROM proposals WHERE run_id=%s", (s["run_id"],))
    assert {p["kind"] for p in props} == {"task_note"}
    assert {t for p in props for t in p["task_ids"]} == {"T-101", "T-102", "T-103", "T-108"}  # T-108 is "moved to ...": no model to read it


@pytest.fixture
def lead(demo_ws, monkeypatch):
    monkeypatch.setattr(admin, "REAL_WS", demo_ws)
    api.app.dependency_overrides[guard.lead_email] = lambda: "lead@x"
    yield client
    api.app.dependency_overrides.clear()


def test_lead_run_has_a_deadline_and_reports_failure(lead, monkeypatch):
    seen = {}

    def fails(run_id, *a, **k):
        seen.update(k)
        db.execute("UPDATE runs SET status='failed', error='No Task column' WHERE id=%s", (run_id,))
        return runs.summary(run_id)

    monkeypatch.setattr(runs, "execute_run", fails)
    r = lead.post("/api/admin/runs").json()
    assert r["status"] == "failed" and r["error"] == "No Task column"
    assert seen["deadline"] > 0


def test_slack_runs_count_against_the_budget(slack, monkeypatch):  # noqa: F811
    key = guard._budget_key()
    before = kv.redis().get(key)
    kv.redis().set(key, 0)
    try:
        s = slack_app.job_run("C1", "U1")
        assert int(kv.redis().get(key)) == s["llm_calls"] > 0
        kv.redis().set(key, 10_000)
        slack_app.job_run("C1", "U1")
        assert any("budget is used up" in kw["text"] for op, kw in slack.calls if op == "update")
        assert int(kv.redis().get(key)) == 10_000
    finally:
        kv.redis().set(key, before or 0)


class FakeSchedules:
    def __init__(self, fail=False):
        self.live, self.fail, self.log = {"old"}, fail, []

    def create_json(self, **k):
        if self.fail:
            raise RuntimeError("bad cron")
        self.live.add("new")
        self.log.append("create")
        return "new"

    def delete(self, sid):
        self.live.discard(sid)
        self.log.append("delete")


@pytest.fixture
def schedules(demo_ws, monkeypatch):
    import qstash

    f = FakeSchedules()
    monkeypatch.setattr(qstash, "QStash", lambda *a, **k: type("C", (), {"schedule": f})())
    db.execute("UPDATE workspaces SET schedule_cron='0 8 * * *', settings = settings || %s WHERE id=%s",
               (db.jsonb({"qstash_schedule_id": "old"}), demo_ws))
    return f


def test_saving_settings_keeps_the_names_and_replaces_the_schedule(lead, schedules, demo_ws):
    r = lead.post("/api/admin/workspace", json={"agency_name": "Acorn", "sender_name": "Demo Lead", "schedule_cron": "0 9 * * *"})
    assert r.status_code == 200
    st = workspace.get(demo_ws)["settings"]
    assert (st["agency_name"], st["sender_name"], st["qstash_schedule_id"]) == ("Acorn", "Demo Lead", "new")
    assert schedules.live == {"new"} and schedules.log == ["create", "delete"]


def test_a_bad_schedule_leaves_the_old_one_running(lead, schedules, demo_ws):
    schedules.fail = True
    r = lead.post("/api/admin/workspace", json={"agency_name": "Acorn", "schedule_cron": "nonsense"})
    assert r.status_code == 400 and "earlier schedule is still active" in r.json()["detail"]
    assert schedules.live == {"old"} and workspace.get(demo_ws)["schedule_cron"] == "0 8 * * *"
    assert workspace.get(demo_ws)["settings"]["agency_name"] == "Acorn"


def test_an_unchanged_schedule_is_left_alone(lead, schedules):
    lead.post("/api/admin/workspace", json={"agency_name": "Acorn", "schedule_cron": "0 8 * * *"})
    assert schedules.log == []
