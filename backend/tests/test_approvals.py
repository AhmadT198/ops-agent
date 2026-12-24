"""Approve-first: what is sent is exactly what a permitted person saw and approved."""

import threading

import pytest
from fastapi.testclient import TestClient

from opsagent import db, kv, runs, sweeper, workspace
from opsagent.api import app as api
from opsagent.graph import graph
from opsagent.outbox import service as outbox
from opsagent.security import guard
from opsagent.slack import app as slack_app


@pytest.fixture
def run(demo_ws):
    run_id = runs.create_run(demo_ws, "replay")
    runs.execute_run(run_id, "replay", "demo")
    return run_id


@pytest.fixture
def web(demo_ws):
    api.app.dependency_overrides[guard.demo_workspace] = lambda: demo_ws
    yield TestClient(api.app)
    api.app.dependency_overrides.clear()


def drafts(run_id):
    return db.fetchall("SELECT * FROM proposals WHERE run_id=%s ORDER BY id", (run_id,))


def draft(pid):
    return db.fetchone("SELECT * FROM proposals WHERE id=%s", (pid,))


def outbox_rows(pid):
    return db.fetchall("SELECT * FROM outbox WHERE proposal_id=%s", (pid,))


# ---- the text that was seen is the text that is sent ----


def test_approving_from_a_stale_tab_is_refused(run, web):
    p = drafts(run)[0]
    ok = web.post(f"/api/proposals/{p['id']}/edit", json={"body": "Edited in the other tab, please read.", "version": 1})
    assert ok.status_code == 200
    r = web.post(f"/api/proposals/{p['id']}/decision", json={"decision": "approve", "version": 1})
    assert r.status_code == 409 and r.json()["code"] == "stale"
    assert outbox_rows(p["id"]) == [] and draft(p["id"])["status"] == "pending"
    r = web.post(f"/api/proposals/{p['id']}/decision", json={"decision": "approve", "version": 2})
    assert r.status_code == 200
    assert outbox_rows(p["id"])[0]["body"] == "Edited in the other tab, please read."


def test_a_decision_must_name_the_version_it_is_about(run, web):
    p = drafts(run)[0]
    assert web.post(f"/api/proposals/{p['id']}/decision", json={"decision": "approve"}).status_code == 422


def test_saving_an_edit_over_someone_elses_is_refused(run):
    p = drafts(run)[0]
    runs.edit(p["id"], "First person's edit of this draft.", "A", 1)
    with pytest.raises(runs.DecisionError) as e:
        runs.edit(p["id"], "Second person's edit of this draft.", "B", 1)
    assert e.value.code == "stale"
    assert draft(p["id"])["body_current"].startswith("First")


def test_edit_after_approval_cannot_change_what_is_sent(run, monkeypatch):
    p = drafts(run)[0]
    real = runs.resume_decided

    def edit_first(run_id, pid):  # the decision is recorded, the send isn't queued yet
        with pytest.raises(runs.DecisionError):
            runs.edit(p["id"], "Text nobody approved, slipped in late.", "Mallory", None)
        return real(run_id, pid)

    monkeypatch.setattr(runs, "resume_decided", edit_first)
    runs.decide(p["id"], "approve", "A", "web", version=1)
    assert [o["body"] for o in outbox_rows(p["id"])] == [p["body_current"]]


def test_the_send_uses_the_recorded_decision_not_the_current_draft(run, monkeypatch):
    p = drafts(run)[0]
    real = runs.resume_decided

    def tamper(run_id, pid):
        db.execute("UPDATE proposals SET body_current='changed underneath', version=9 WHERE id=%s", (pid,))
        return real(run_id, pid)

    monkeypatch.setattr(runs, "resume_decided", tamper)
    runs.decide(p["id"], "approve", "A", "web", version=1)
    o = outbox_rows(p["id"])
    assert len(o) == 1 and o[0]["body"] == p["body_current"]


def test_edit_and_approve_race_never_sends_unseen_text(run):
    """QA measured the wrong text sent in 9 of 50 races. Whoever wins, the outcome must be consistent."""
    for p in drafts(run):
        seen = p["body_current"]
        barrier = threading.Barrier(2)
        errors = []

        def go(fn, *a, barrier=barrier, errors=errors, **k):
            barrier.wait()
            try:
                fn(*a, **k)
            except runs.DecisionError as e:
                errors.append(e.code)

        ts = [threading.Thread(target=go, args=(runs.edit, p["id"], "A different text, saved at the same moment.", "B", 1)),
              threading.Thread(target=go, args=(runs.decide, p["id"], "approve", "A", "web"), kwargs={"version": 1})]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert len(errors) == 1  # one of them lost, and was told so
        sent = outbox_rows(p["id"])
        assert [o["body"] for o in sent] in ([], [seen])


@pytest.mark.parametrize("action", ["edit", "approve"])
def test_a_change_being_saved_is_waited_for_and_noticed(run, action):
    """The same race with the timing pinned: another edit is mid-transaction while this one starts."""
    p = drafts(run)[0]
    got = []

    def go():
        try:
            if action == "edit":
                runs.edit(p["id"], "Mine, saved a moment later.", "B", 1)
            else:
                runs.decide(p["id"], "approve", "B", "web", version=1, body="Mine, approved a moment later.")
        except runs.DecisionError as e:
            got.append(e.code)

    t = threading.Thread(target=go)
    with db.tx() as c:
        c.execute("UPDATE proposals SET body_current='Theirs, saved first.', version=2 WHERE id=%s", (p["id"],))
        t.start()
        t.join(0.5)
        assert t.is_alive()  # waiting for the lock
    t.join()
    assert got == ["stale"]
    assert draft(p["id"])["body_current"] == "Theirs, saved first." and outbox_rows(p["id"]) == []


def test_one_draft_has_one_outbox_row_whatever_its_version(run):
    p = drafts(run)[0]
    ws = workspace.get(p["workspace_id"])
    k1 = outbox.enqueue(p, ws, "A", 1, "text one")
    assert outbox.enqueue(p, ws, "A", 2, "text two") == k1
    assert [o["body"] for o in outbox_rows(p["id"])] == ["text one"]


def test_many_approvals_at_once(run, demo_ws):
    errors = []

    def go(pid, who):
        try:
            runs.decide(pid, "approve", who, "web", version=1)
        except runs.DecisionError as e:
            errors.append(e.code)

    ts = [threading.Thread(target=go, args=(p["id"], f"person {i}")) for p in drafts(run) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert errors == ["conflict"] * 15
    assert runs.summary(run)["status"] == "complete"
    assert db.fetchone("SELECT COUNT(*) AS n FROM sandbox_mailbox WHERE workspace_id=%s", (demo_ws,))["n"] == 3


# ---- a recorded decision always takes effect, or is refused ----


@pytest.mark.parametrize("status", ["running", "failed"])
def test_deciding_on_a_run_that_is_not_waiting_is_refused(run, status):
    p = drafts(run)[0]
    db.execute("UPDATE runs SET status=%s WHERE id=%s", (status, run))
    with pytest.raises(runs.DecisionError):
        runs.decide(p["id"], "approve", "A", "web", version=1)
    assert db.fetchone("SELECT 1 FROM decisions WHERE proposal_id=%s", (p["id"],)) is None


def test_deciding_before_the_run_has_paused_is_refused(demo_ws):
    run_id = runs.create_run(demo_ws, "replay")
    stream = runs.stream_run(run_id, "replay", "demo")
    for _ in stream:
        mine = drafts(run_id)
        if mine:
            break
    db.execute("UPDATE runs SET status='awaiting_approval' WHERE id=%s", (run_id,))  # even if it says so
    with pytest.raises(runs.DecisionError):
        runs.decide(mine[0]["id"], "approve", "A", "web", version=1)
    assert db.fetchone("SELECT 1 FROM decisions WHERE proposal_id=%s", (mine[0]["id"],)) is None
    stream.close()


def _age_decisions(run_id):
    db.execute("UPDATE decisions SET created_at = now() - interval '5 minutes' WHERE proposal_id IN "
               "(SELECT id FROM proposals WHERE run_id=%s)", (run_id,))


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_a_resume_that_crashes_is_finished_by_the_sweeper(run, demo_ws, monkeypatch, decision):
    p = drafts(run)[0]
    real = graph.emit

    def boom(*a, **k):
        if a[1] == "decision":
            raise RuntimeError("function shut down")
        return real(*a, **k)

    monkeypatch.setattr(graph, "emit", boom)
    runs.decide(p["id"], decision, "A", "web", reason="Too long", version=1)  # recorded; the person isn't shown an error
    assert draft(p["id"])["status"] in ("approved", "rejected")
    monkeypatch.undo()
    assert sweeper.sweep(demo_ws)["decisions_resumed"] == 0  # too fresh: the request may still be working on it
    _age_decisions(run)
    assert sweeper.sweep(demo_ws)["decisions_resumed"] == 1
    assert draft(p["id"])["status"] == ("sent" if decision == "approve" else "rejected")
    assert len(outbox_rows(p["id"])) == (1 if decision == "approve" else 0)
    assert sweeper.sweep(demo_ws)["decisions_resumed"] == 0


def test_lock_service_down_still_records_the_decision(run, demo_ws, monkeypatch):
    p = drafts(run)[0]

    def down(*a, **k):
        raise ConnectionError("redis is down")

    monkeypatch.setattr(kv, "lock", down)
    assert runs.decide(p["id"], "approve", "A", "web", version=1)["status"] == "approved"
    monkeypatch.undo()
    _age_decisions(run)
    sweeper.sweep(demo_ws)
    assert draft(p["id"])["status"] == "sent"


def test_decisions_over_a_day_old_are_not_acted_on(run, demo_ws, monkeypatch):
    p = drafts(run)[0]
    monkeypatch.setattr(runs, "resume_decided", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
    runs.decide(p["id"], "approve", "A", "web", version=1)
    monkeypatch.undo()
    db.execute("UPDATE decisions SET created_at = now() - interval '30 hours' WHERE proposal_id=%s", (p["id"],))
    sweeper.sweep(demo_ws)
    assert draft(p["id"])["status"] == "pending" and outbox_rows(p["id"]) == []  # a person decides: test_nothing_lost.py


def test_bad_tool_arguments_do_not_fail_the_run(demo_ws, monkeypatch):
    from langchain_core.messages import AIMessage

    good = graph._replayed
    calls = [0]

    def weird_first(state):
        calls[0] += 1
        if calls[0] == 1:
            return AIMessage("", tool_calls=[
                {"name": "draft_followup_email", "args": {"task_ids": 101, "to_name": 5, "subject": [], "body": {}}, "id": "x1"},
                {"name": "create_task_note", "args": {"task_ids": [None], "body": 7}, "id": "x2"}]), "m"
        return good({**state, "steps": state["steps"] - 1})

    monkeypatch.setattr(graph, "_replayed", weird_first)
    run_id = runs.create_run(demo_ws, "replay")
    s = runs.execute_run(run_id, "replay", "demo")
    assert s["status"] == "awaiting_approval" and s["drafted"] == 3


# ---- who may decide, in Slack ----


@pytest.fixture
def real_run(monkeypatch):
    """A run in a workspace that sends real email (the demo story, with the kind switched)."""
    ws = workspace.new_id("test")
    workspace.ensure_fixture_workspace(ws)
    run_id = runs.create_run(ws, "replay")
    runs.execute_run(run_id, "replay", "demo")
    db.execute("UPDATE workspaces SET kind='real' WHERE id=%s", (ws,))
    said = []

    class Slack:
        def chat_postEphemeral(self, **k):
            said.append(k["text"])

        def users_info(self, user):
            return {"user": {"name": "x", "profile": {"display_name": "Demo Lead"}}}

        def chat_update(self, **k):
            pass

        chat_postMessage = chat_update

    monkeypatch.setattr(slack_app, "client", lambda: Slack())
    monkeypatch.setattr(outbox, "send", lambda key, actor="worker": outbox.SendResult("sent", key, "stubbed"))
    db.execute("UPDATE proposals SET slack_channel='C1', slack_ts='1' WHERE run_id=%s", (run_id,))
    yield run_id, ws, said
    workspace.reset(ws)


def test_seeing_a_real_card_is_not_permission_to_approve_it(real_run):
    run_id, _, said = real_run
    p = drafts(run_id)[0]
    assert p["assignee"] is None
    slack_app.job_decision(p["id"], "approve", "U_ANYONE", version=1)
    assert draft(p["id"])["status"] == "pending" and outbox_rows(p["id"]) == []
    assert said == ["Only an ops lead can decide this draft."]


def test_real_card_with_an_unmapped_assignee_is_denied(real_run):
    run_id, _, _ = real_run
    p = drafts(run_id)[0]
    db.execute("UPDATE proposals SET assignee='Demo Developer' WHERE id=%s", (p["id"],))
    assert slack_app.can_decide(draft(p["id"]), "U_ANYONE")[0] is False


def test_ops_lead_and_mapped_assignee_can_decide_a_real_card(real_run):
    run_id, ws, _ = real_run
    a, b = drafts(run_id)[:2]
    db.execute("UPDATE people SET slack_user_id='U_LEAD' WHERE workspace_id=%s AND role='ops_lead'", (ws,))
    db.execute("UPDATE people SET slack_user_id='U_SAM' WHERE workspace_id=%s AND name='Demo Developer'", (ws,))
    db.execute("UPDATE proposals SET assignee='Demo Developer' WHERE id=%s", (b["id"],))
    assert slack_app.can_decide(a, "U_LEAD")[0] and slack_app.can_decide(draft(b["id"]), "U_SAM")[0]
    assert not slack_app.can_decide(a, "U_SAM")[0]
    slack_app.job_decision(a["id"], "approve", "U_LEAD", version=1)
    d = db.fetchone("SELECT actor FROM decisions WHERE proposal_id=%s", (a["id"],))
    assert d["actor"] == "Demo Lead (Slack U_LEAD)"


def test_an_ops_lead_of_another_workspace_is_not_one_here(real_run, demo_ws):
    run_id, _, _ = real_run
    db.execute("UPDATE people SET slack_user_id='U_DEMO_LEAD' WHERE workspace_id=%s AND role='ops_lead'", (demo_ws,))
    assert slack_app.can_decide(drafts(run_id)[0], "U_DEMO_LEAD")[0] is False


def test_slack_card_of_an_older_version_is_refused(real_run):
    run_id, ws, said = real_run
    p = drafts(run_id)[0]
    db.execute("UPDATE people SET slack_user_id='U_LEAD' WHERE workspace_id=%s AND role='ops_lead'", (ws,))
    runs.edit(p["id"], "Edited on the web after the card was posted.", "A", 1)
    slack_app.job_decision(p["id"], "approve", "U_LEAD", version=1)
    assert said == [runs.STALE] and draft(p["id"])["status"] == "pending"


def test_ops_lead_ids_are_read_from_settings(monkeypatch, demo_ws):
    from opsagent.config import Settings

    monkeypatch.setattr(slack_app, "get_settings", lambda: Settings(slack_ops_lead_ids="U1, U2"))
    assert slack_app.ops_leads(demo_ws) == {"U1", "U2"}
