"""When every model fails, a public demo run continues as the recorded run instead of dead-ending."""

from opsagent import db, runs
from opsagent.api import app as api
from opsagent.graph import graph


def test_all_models_down_falls_back_to_recorded_run(demo_ws, monkeypatch):
    def down(*_a, **_k):
        raise RuntimeError("all models failed: 429 RESOURCE_EXHAUSTED | 503 UNAVAILABLE")

    monkeypatch.setattr(graph, "_invoke_with_fallbacks", down)
    run_id = runs.create_run(demo_ws, "web")
    events = list(api.demo_events(demo_ws, run_id, live=True))

    kinds = [e["type"] for e in events]
    assert "error" not in kinds
    assert {"type": "notice", "message": api.BUSY_NOTICE} in events
    done = events[-1]
    assert done["type"] == "done" and done["trigger"] == "replay" and done["drafted"] == 3
    # the half-finished live run is gone; the sandbox holds one clean run
    assert db.fetchone("SELECT 1 FROM runs WHERE id=%s", (run_id,)) is None
    assert [r["trigger"] for r in db.fetchall("SELECT trigger FROM runs WHERE workspace_id=%s", (demo_ws,))] == ["replay"]


def test_healthy_run_has_no_notice(demo_ws, monkeypatch):
    run_id = runs.create_run(demo_ws, "web")
    monkeypatch.setattr(runs, "stream_run", lambda rid, mode, cas, deadline=0, chain="": iter([{"type": "run"}, {"type": "done", "run_id": rid}]))
    events = list(api.demo_events(demo_ws, run_id, live=True))
    assert [e["type"] for e in events] == ["run", "done"]


def test_closing_the_page_mid_run_marks_it_stopped(demo_ws):
    run_id = runs.create_run(demo_ws, "web")
    stream = runs.stream_run(run_id, "replay", "demo")
    next(stream)  # "run" event
    next(stream)  # first progress event, then the visitor leaves
    stream.close()  # what the server does when the client disconnects
    r = db.fetchone("SELECT status, error FROM runs WHERE id=%s", (run_id,))
    assert r["status"] == "failed" and "page was closed" in r["error"]


def test_models_failing_after_drafts_keeps_the_drafts(demo_ws, monkeypatch):
    real = graph._next_message

    def flaky(state):
        if len(state.get("proposal_ids") or []) >= 3:
            raise RuntimeError("all models failed: 504 DEADLINE_EXCEEDED")
        return real(state)

    monkeypatch.setattr(graph, "_next_message", flaky)
    run_id = runs.create_run(demo_ws, "web")
    s = runs.execute_run(run_id, "replay", "demo")
    assert s["status"] == "awaiting_approval" and s["drafted"] == 3
    labels = [r["label"] for r in db.fetchall("SELECT label FROM trace_events WHERE run_id=%s", (run_id,))]
    assert any("Models unavailable after 3 draft(s)" in x for x in labels)
    assert any("Every overdue task has a draft" in x for x in labels)
