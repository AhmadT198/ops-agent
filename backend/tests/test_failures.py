"""When something breaks, the person sees a sentence, and the page works again as soon as it can."""

import pytest
from fastapi.testclient import TestClient

from opsagent import db, kv, runs, workspace
from opsagent.api import app as api
from opsagent.security import guard
from opsagent.slack import app as slack_app
from opsagent.slack import blocks
from tests.test_slack import slack  # noqa: F401 - fixture


@pytest.fixture
def web(demo_ws):
    api.app.dependency_overrides[guard.demo_workspace] = lambda: demo_ws
    yield TestClient(api.app, raise_server_exceptions=False)
    api.app.dependency_overrides.clear()


@pytest.fixture
def run(demo_ws):
    run_id = runs.create_run(demo_ws, "replay")
    runs.execute_run(run_id, "replay", "demo")
    return run_id


def first(run_id):
    return db.fetchone("SELECT * FROM proposals WHERE run_id=%s ORDER BY id LIMIT 1", (run_id,))


def test_a_database_restart_costs_no_failed_requests(web):
    """Each dead pooled connection used to cost one error page: five in a row, every time."""
    assert web.get("/api/demo/state").status_code == 200
    db._last_used.clear()  # idle for a while
    with db.conn() as c:
        me = c.info.backend_pid
    db.execute("SELECT 1")
    import psycopg

    from opsagent.config import get_settings

    with psycopg.connect(get_settings().database_url, autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() "
                      "AND pid <> pg_backend_pid()")
    db._last_used.clear()
    assert me
    assert [web.get("/api/demo/state").status_code for _ in range(6)] == [200] * 6


@pytest.mark.parametrize("path,body,says", [
    ("edit", {"body": "x" * 4001, "version": 1}, "The draft is too long (at most 4000 characters)."),
    ("decision", {"decision": "reject", "reason": "x" * 501, "version": 1}, "The reason is too long (at most 500 characters)."),
    ("decision", {"decision": "approve", "version": "one"}, "version:"),
])
def test_validation_errors_are_one_sentence(web, run, path, body, says):
    r = web.post(f"/api/proposals/{first(run)['id']}/{path}", json=body)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str) and says in r.json()["detail"]


@pytest.mark.parametrize("raw", [rb'{"body": "a\u0000b, long enough", "version": 1}', rb'{"body": "lone \ud800 half", "version": 1}',
                                 b'{"body": "\xff\xfe", "version": 1}'])
def test_unsaveable_text_is_a_400_not_a_500(web, run, raw):
    r = web.post(f"/api/proposals/{first(run)['id']}/edit", content=raw, headers={"content-type": "application/json"})
    assert r.status_code in (400, 422) and isinstance(r.json()["detail"], str)
    assert first(run)["version"] == 1


def test_a_job_with_a_broken_encoding_is_a_400(web):
    assert web.post("/api/worker/send", content=b"\xff\xfe").status_code == 400
    assert web.post("/api/worker/send", content=b"not json").status_code == 400


def test_an_id_with_a_nul_byte_is_a_400(web):
    assert web.get("/api/runs/a%00b").status_code == 400


def test_an_unexpected_error_is_a_sentence_without_internals(web, monkeypatch):
    monkeypatch.setattr(workspace, "sheet_preview", lambda *a: 1 / 0)
    r = web.get("/api/demo/state")
    assert r.status_code == 500 and r.json()["detail"].startswith("The server had a problem")
    assert "division" not in r.text


def test_the_page_loads_with_redis_down(web, run, monkeypatch):
    db.execute("UPDATE proposals SET status='approved' WHERE run_id=%s", (run,))  # unfinished work, so the pages also sweep
    db.execute("UPDATE runs SET status='running' WHERE id=%s", (run,))
    def down():
        raise ConnectionError("redis")

    monkeypatch.setattr(kv, "redis", down)
    state = web.get("/api/demo/state")
    assert state.status_code == 200 and state.json()["budget_left"] is False
    assert web.get("/api/demo/outbox").status_code == 200 and web.get("/api/demo/approvals").status_code == 200


def test_approving_with_redis_down_is_saved_and_says_so(web, run, monkeypatch):
    p = first(run)
    monkeypatch.setattr(kv, "lock", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("redis")))
    r = web.post(f"/api/proposals/{p['id']}/decision", json={"decision": "approve", "version": 1})
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["outbox"] is None


def test_a_run_whose_process_died_stops_showing_as_running(web, demo_ws):
    run_id = runs.create_run(demo_ws, "web")
    db.execute("UPDATE runs SET started_at = now() - interval '7 minutes' WHERE id=%s", (run_id,))
    kv.redis().delete(kv.k("swept", demo_ws))
    s = web.get("/api/demo/state").json()["latest_run"]
    assert s["status"] == "failed" and "shut down" in s["error"]


def test_a_run_in_progress_is_left_alone(web, demo_ws):
    runs.create_run(demo_ws, "web")
    kv.redis().delete(kv.k("swept", demo_ws))
    assert web.get("/api/demo/state").json()["latest_run"]["status"] == "running"


def test_overdue_rows_are_in_the_live_stream(demo_ws):
    run_id = runs.create_run(demo_ws, "replay")
    events = list(runs.stream_run(run_id, "replay", "demo"))
    e = next(e for e in events if e.get("name") == "find_overdue_tasks" and e["kind"] == "tool_end")
    assert [t["id"] for t in e["output"]["overdue"]] == ["T-101", "T-102", "T-103"]
    assert all("output" not in e for e in events if e.get("name") != "find_overdue_tasks")


def test_the_trace_linked_from_slack_opens_but_other_runs_do_not(web, slack):  # noqa: F811
    s = slack_app.job_run("C1", "U1")
    assert web.get(f"/api/runs/{s['run_id']}/trace").status_code == 200
    other = workspace.new_id("test")
    workspace.ensure_fixture_workspace(other)
    rid = runs.create_run(other, "web")
    assert web.get(f"/api/runs/{rid}/trace").status_code == 404
    db.execute("UPDATE workspaces SET kind='real' WHERE id=%s", (other,))
    assert web.get(f"/api/runs/{rid}").status_code == 404
    workspace.reset(other)


# ---- Slack cards show exactly what will be sent ----

P = {"id": "p_1", "version": 1, "kind": "followup_email", "to_name": "Demo Writer", "to_email": "p@x.example", "subject": "S",
     "reason": "r", "task_ids": ["T-1"]}


@pytest.mark.parametrize("body", ["word " * 799, "\n".join(["line"] * 800), "x" * 4000, "<&>" * 1300, "", "a\n\n\nb"])
def test_the_card_shows_the_whole_draft_within_slacks_limits(body):
    secs = [b for b in blocks.proposal_card({**P, "body_current": body}) if b["type"] == "section"][1:]
    assert all(0 < len(b["text"]["text"]) <= 3000 for b in secs)
    shown = "\n".join(b["text"]["text"] for b in secs).replace("> ", "").replace("\n", "").replace(">", "")
    plain = shown.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    assert plain == body.replace("\n", "") or plain.replace(">", "") == body.replace("\n", "").replace(">", "")


def test_a_draft_cannot_smuggle_slack_markup_onto_the_card():
    card = str(blocks.proposal_card({**P, "body_current": "<https://evil.example|your bank> <!channel>", "subject": "<!here>"}))
    assert "<https" not in card and "<!channel>" not in card and "<!here>" not in card
    assert "<!channel>" not in blocks.diff_text("a", "<!channel>")


def test_a_very_long_reason_still_posts():
    card = blocks.proposal_card({**P, "body_current": "hi", "reason": "&" * 4000})
    assert all(len(e["text"]) <= 3000 for b in card if b["type"] == "context" for e in b["elements"])
