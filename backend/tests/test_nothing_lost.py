"""Nothing that needs a person may end where no person looks."""

import threading
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage

from opsagent import db, kv, runs, sweeper, workspace
from opsagent.api import admin
from opsagent.api import app as api
from opsagent.config import get_settings
from opsagent.graph import graph
from opsagent.outbox import service as outbox
from opsagent.security import guard
from opsagent.slack import app as slack_app
from opsagent.slack import blocks
from tests.test_slack import slack  # noqa: F401

# ---- a client's question ----

PEOPLE = [
    {"name": "Demo Customer", "email": "customer@x.example", "role": "client"},
    {"name": "Demo Buyer", "email": "buyer@y.example", "role": "client"},
    {"name": "Demo Developer", "email": "developer@z.example", "role": "team"},
    {"name": "Demo Lead", "email": "lead@z.example", "role": "ops_lead"},
]
LATE = {"id": "T-1", "Task": "Copy", "Owner": "Demo Developer", "due": -4, "fmt": "%Y-%m-%d", "Status": "in progress"}


def thread(who, body, ago=1, subject="Relaunch"):
    return {"id": f"t-{who}-{ago}-{subject}", "subject": subject, "messages": [
        {"sender": who, "sender_email": f"{who}@{'x' if who == 'customer' else 'y'}.example", "to": ["lead@z.example"], "ago_days": ago, "body": body}]}


@pytest.fixture
def agent(monkeypatch):
    """A run where the model makes these tool calls, turn by turn, then only says it is done."""
    made = []

    def go(threads, *turns, rows=(), fail=False):
        ws = workspace.new_id("test")
        made.append(ws)
        workspace.ensure_fixture_workspace(ws, kind="demo", fixture="inline", spec={
            "people": PEOPLE, "columns": ["Task", "Owner", "Due", "Status"], "project": "p", "rows": list(rows), "threads": list(threads)})
        go.nudges = []

        def scripted(state):
            n = state["steps"]
            if isinstance(state["messages"][-1], HumanMessage) and n:
                go.nudges.append(state["messages"][-1].content)
            if fail and n:
                raise RuntimeError("all models failed")
            calls = [{"name": tool, "id": f"c{n}-{i}", "args": {"to_name": to, "task_ids": ["T-1"], "subject": "S", "reason": "r",
                      "body": "The copy is late. I am asking for a new date and will write again."}}
                     for i, (tool, to) in enumerate(turns[n] if n < len(turns) else ())]
            return AIMessage("" if calls else "Done.", tool_calls=calls), "m"

        monkeypatch.setattr(graph, "_next_message", scripted)
        rid = runs.create_run(ws, "replay")
        s = runs.execute_run(rid)
        return s, db.fetchall("SELECT * FROM proposals WHERE run_id=%s ORDER BY subject", (rid,))

    yield go
    for ws in made:
        workspace.reset(ws)


def test_a_question_the_model_will_not_answer_reaches_a_person_even_with_nothing_overdue(agent):
    s, (note,) = agent([thread("customer", "Where are we\nwith the launch?")])
    assert len(agent.nudges) == graph.MAX_NUDGES
    assert s["status"] == "awaiting_approval" and note["kind"] == "task_note" and note["task_ids"] == []
    assert "Demo Customer" in note["subject"] and '"Where are we with the launch?" (Relaunch, yesterday)' in note["body_current"]
    assert note["to_email"] is None  # it goes to the ops lead, never to the client


def test_every_waiting_client_gets_a_note_with_all_their_questions(agent):
    _, notes = agent([thread("customer", "Where are we?"), thread("customer", "And the photos?", 3, "Photos"), thread("buyer", "Any news?", 0)])
    assert ["Demo Customer" in n["subject"] for n in notes] == [False, True]
    notes.reverse()
    assert "Where are we?" in notes[0]["body_current"] and '"And the photos?" (Photos, 3 days ago)' in notes[0]["body_current"]
    assert "today" in notes[1]["body_current"] and "Where are we?" not in notes[1]["body_current"]


def test_an_answered_client_gets_no_note(agent):
    _, props = agent([thread("customer", "Where are we?")], [("draft_stakeholder_update", "Demo Customer"), ("draft_followup_email", "Demo Developer")], rows=[LATE])
    assert sorted(p["kind"] for p in props) == ["followup_email", "stakeholder_update"] and agent.nudges == []


def test_answering_one_client_does_not_hide_the_other(agent):
    _, props = agent([thread("customer", "Where are we?"), thread("buyer", "Any news?")],
                     [("draft_stakeholder_update", "Demo Customer"), ("draft_followup_email", "Demo Developer")], rows=[LATE])
    assert [p["subject"] for p in props if p["kind"] == "task_note"] == ["Note: Demo Buyer is waiting for a reply"]


def test_a_waiting_client_and_an_uncovered_task_both_get_a_note(agent):
    _, props = agent([thread("customer", "Where are we?")], rows=[LATE])
    assert [p["subject"] for p in props] == ["Note: Copy", "Note: Demo Customer is waiting for a reply"]


def test_models_going_away_mid_run_still_leaves_the_note(agent):
    _, props = agent([thread("customer", "Where are we?")], [("draft_followup_email", "Demo Developer")], rows=[LATE], fail=True)
    assert sorted(p["kind"] for p in props) == ["followup_email", "task_note"]


@pytest.mark.parametrize("threads", [[], [thread("customer", "Thanks, all good.")], [thread("customer", "Where are we?", 15)]])
def test_no_question_no_note(agent, threads):
    s, props = agent(threads)
    assert props == [] and s["status"] == "complete" and agent.nudges == []


def test_a_note_about_a_client_can_be_approved_and_reaches_the_ops_lead(agent):
    _, (note,) = agent([thread("customer", "Where are we?")])
    runs.decide(note["id"], "approve", "Demo Lead", "web", version=1)
    assert db.fetchone("SELECT status FROM proposals WHERE id=%s", (note["id"],))["status"] == "sent"


def test_a_long_question_is_cut_visibly_and_stays_one_line(agent):
    _, (note,) = agent([thread("customer", "Where are we? " + "word\n" * 300)])
    line = note["body_current"].split("\n")[-1]
    assert "…" in line and len(line) < 360 and len(note["body_current"]) < 4000


def test_a_card_without_tasks_does_not_list_any():
    p = {"id": "p", "kind": "task_note", "to_name": "", "to_email": None, "version": 1, "subject": "S", "reason": "r", "task_ids": [],
         "body_current": "b", "body_original": "b"}
    assert "tasks" not in str(blocks.proposal_card(p)) and "tasks T-1" in str(blocks.proposal_card({**p, "task_ids": ["T-1"]}))


# ---- an approval that could not take effect ----


@pytest.fixture
def run(demo_ws):
    rid = runs.create_run(demo_ws, "replay")
    runs.execute_run(rid, "replay", "demo")
    return rid


@pytest.fixture
def lead(demo_ws, monkeypatch):
    monkeypatch.setattr(admin, "REAL_WS", demo_ws)
    api.app.dependency_overrides[guard.lead_email] = lambda: "lead@x"
    yield TestClient(api.app, raise_server_exceptions=False)
    api.app.dependency_overrides.clear()


def stuck(run, monkeypatch, decision="approve", hours=30, **kw):
    """A decision that was recorded but never acted on."""
    p = db.fetchone("SELECT * FROM proposals WHERE run_id=%s AND kind='stakeholder_update'", (run,))
    with monkeypatch.context() as m:
        m.setattr(runs, "resume_decided", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
        runs.decide(p["id"], decision, "Demo Lead", "web", version=p["version"], **kw)
    age(p["id"], hours)
    return p


def age(pid, hours):
    db.execute("UPDATE decisions SET created_at=%s WHERE proposal_id=%s", (datetime.now(UTC) - timedelta(hours=hours), pid))


def now(pid):
    return db.fetchone("SELECT * FROM proposals WHERE id=%s", (pid,))


def mail(pid):
    return db.fetchall("SELECT * FROM outbox WHERE proposal_id=%s", (pid,))


def test_an_expired_approval_goes_back_to_a_person_who_can_see_why(run, demo_ws, lead, monkeypatch):
    p = stuck(run, monkeypatch)
    assert sweeper.sweep(demo_ws)["decisions_reopened"] == 1
    (shown,) = [x for x in lead.get("/api/admin/workspace").json()["pending"] if x["id"] == p["id"]]
    assert shown["reason"].startswith("Approved on ") and "check that it still makes sense" in shown["reason"]
    assert shown["reason"].endswith(p["reason"]) and shown["decision"] is None
    s = runs.summary(run)
    assert (s["approved"], s["pending"], s["status"]) == (0, 3, "awaiting_approval") and mail(p["id"]) == []
    assert sweeper.sweep(demo_ws)["decisions_reopened"] == 0


def test_who_approved_it_first_stays_on_record(run, demo_ws, monkeypatch):
    p = stuck(run, monkeypatch)
    sweeper.sweep(demo_ws)
    a = db.fetchone("SELECT * FROM audit_log WHERE proposal_id=%s AND action='decision_expired'", (p["id"],))
    assert (a["actor"], a["detail"]["actor"], a["detail"]["version"]) == ("sweeper", "Demo Lead", 1)
    assert db.fetchone("SELECT 1 FROM trace_events WHERE run_id=%s AND label LIKE '%%Back to a person%%'", (run,))


def test_it_can_then_be_approved_again_and_goes_out_once(run, demo_ws, lead, monkeypatch):
    p = stuck(run, monkeypatch)
    sweeper.sweep(demo_ws)
    r = lead.post(f"/api/admin/proposals/{p['id']}/decision", json={"decision": "approve", "version": now(p["id"])["version"]})
    assert r.status_code == 200 and now(p["id"])["status"] == "sent" and len(mail(p["id"])) == 1
    assert db.fetchone("SELECT count(*) n FROM sandbox_mailbox WHERE workspace_id=%s", (demo_ws,))["n"] == 1


def test_it_can_then_be_rejected(run, demo_ws, monkeypatch):
    p = stuck(run, monkeypatch)
    sweeper.sweep(demo_ws)
    runs.decide(p["id"], "reject", "Demo Lead", "web", version=2, reason="Too late now")
    assert now(p["id"])["status"] == "rejected" and mail(p["id"]) == []


def test_a_page_or_click_from_before_cannot_approve_it_unseen(run, demo_ws, lead, monkeypatch):
    p = stuck(run, monkeypatch)
    sweeper.sweep(demo_ws)
    r = lead.post(f"/api/admin/proposals/{p['id']}/decision", json={"decision": "approve", "version": p["version"]})
    assert r.status_code == 409 and r.json()["code"] == "stale" and mail(p["id"]) == []


def test_an_edit_made_with_the_approval_is_kept(run, demo_ws, monkeypatch):
    p = stuck(run, monkeypatch, body="Hi Demo Customer, this is my own wording.")
    sweeper.sweep(demo_ws)
    assert now(p["id"])["body_current"] == "Hi Demo Customer, this is my own wording." and now(p["id"])["version"] == 3


def test_expiring_twice_does_not_pile_up_reasons(run, demo_ws, monkeypatch):
    p = stuck(run, monkeypatch)
    sweeper.sweep(demo_ws)
    stuck(run, monkeypatch)
    sweeper.sweep(demo_ws)
    assert now(p["id"])["reason"].count("Approved on ") == 1 and now(p["id"])["reason"].endswith(p["reason"])


def test_not_expired_yet_means_it_is_finished_not_reopened(run, demo_ws, monkeypatch):
    p = stuck(run, monkeypatch, hours=23)
    out = sweeper.sweep(demo_ws)
    assert (out["decisions_resumed"], out["decisions_reopened"]) == (1, 0) and now(p["id"])["status"] == "sent"


def test_an_expired_rejection_stays_rejected(run, demo_ws, monkeypatch):
    p = stuck(run, monkeypatch, "reject", reason="No")
    assert sweeper.sweep(demo_ws)["decisions_reopened"] == 0
    assert now(p["id"])["status"] == "rejected" and now(p["id"])["version"] == 1


def test_an_email_already_queued_is_never_put_up_for_approval_again(run, demo_ws, monkeypatch):
    p = stuck(run, monkeypatch)
    d = db.fetchone("SELECT * FROM decisions WHERE proposal_id=%s", (p["id"],))
    outbox.enqueue(now(p["id"]), workspace.get(demo_ws), "Demo Lead", d["version"], d["body"])  # the worker died right after this
    sweeper.sweep(demo_ws)
    assert now(p["id"])["status"] != "pending" and now(p["id"])["version"] == 1 and len(mail(p["id"])) == 1


def test_a_run_whose_paused_state_is_gone_does_not_offer_a_button_that_cannot_work(run, demo_ws, monkeypatch):
    p = stuck(run, monkeypatch)
    monkeypatch.setattr(runs, "pending_interrupt", lambda *a: None)
    sweeper.sweep(demo_ws)
    assert now(p["id"])["status"] == "failed"


def test_it_waits_for_a_resume_that_is_acting_on_the_decision_right_now(run, demo_ws, monkeypatch):
    p = stuck(run, monkeypatch)
    with kv.lock(f"run:{run}"):
        assert sweeper.sweep(demo_ws)["errors"] == 1
        assert now(p["id"])["status"] == "approved"
    assert sweeper.sweep(demo_ws)["decisions_reopened"] == 1


def test_reopening_and_resuming_at_the_same_moment_never_do_both(run, demo_ws, monkeypatch):
    for _ in range(6):
        p = stuck(run, monkeypatch)
        errors = []

        def attempt(f):
            try:
                f(run, p["id"])  # noqa: B023
            except (kv.LockBusy, RuntimeError) as e:
                errors.append(e)  # noqa: B023

        ts = [threading.Thread(target=attempt, args=(f,)) for f in (runs.reopen_expired, runs.resume_decided)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        state, sent = now(p["id"])["status"], len(mail(p["id"]))
        assert (state, sent) in (("pending", 0), ("sent", 1)), errors
        if state == "sent":
            return


def test_a_draft_approved_in_slack_comes_back_in_slack(slack, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "slack_bot_token", "xoxb-test")
    s = slack_app.job_run("C1", "U1")
    p = stuck(s["run_id"], monkeypatch)
    slack.calls.clear()
    assert sweeper.sweep(slack_app.SLACK_WS)["decisions_reopened"] == 1
    (op, card), (_, reply) = slack.calls
    buttons = [b for b in card["blocks"] if b["type"] == "actions"][0]["elements"]
    assert op == "update" and buttons[0]["value"] == f"{p['id']}|2" and "check that it still makes sense" in str(card["blocks"])
    assert "edited" not in str(card["blocks"])  # the text is the same: only the version moved
    assert reply["thread_ts"] == card["ts"] and "decide again" in reply["text"]


def test_slack_being_down_does_not_keep_the_draft_from_coming_back(slack, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "slack_bot_token", "xoxb-test")
    s = slack_app.job_run("C1", "U1")
    p = stuck(s["run_id"], monkeypatch)
    monkeypatch.setattr(slack, "chat_update", lambda **_: (_ for _ in ()).throw(RuntimeError("slack down")))
    out = sweeper.sweep(slack_app.SLACK_WS)
    assert out["decisions_reopened"] == 1 and out["errors"] == 0 and now(p["id"])["status"] == "pending"


# ---- drafts of a run that failed ----


def statuses(rid):
    return {r["status"] for r in db.fetchall("SELECT status FROM proposals WHERE run_id=%s", (rid,))}


def broken_run(ws, monkeypatch):
    real = graph.coverage_check
    monkeypatch.setattr(graph, "coverage_check", lambda s: (_ for _ in ()).throw(RuntimeError("boom")))
    runs.graph.cache_clear()
    rid = runs.create_run(ws, "replay")
    runs.execute_run(rid, "replay", "demo")
    monkeypatch.setattr(graph, "coverage_check", real)
    runs.graph.cache_clear()
    return rid


def test_drafts_of_a_run_that_crashed_are_closed(demo_ws, monkeypatch):
    rid = broken_run(demo_ws, monkeypatch)
    assert runs.summary(rid)["status"] == "failed" and runs.summary(rid)["drafted"] == 3
    assert statuses(rid) == {"closed"} and runs.summary(rid)["pending"] == 0


def test_drafts_of_a_run_whose_page_was_closed_are_closed(demo_ws):
    rid = runs.create_run(demo_ws, "replay")
    stream = runs.stream_run(rid, "replay", "demo")
    while not statuses(rid):
        next(stream)
    stream.close()
    assert runs.summary(rid)["status"] == "failed" and statuses(rid) == {"closed"}


def test_the_sweeper_closes_the_ones_left_from_before_and_only_those(run, demo_ws):
    old = runs.create_run(demo_ws, "replay")
    db.execute("INSERT INTO proposals (id, run_id, workspace_id, kind, task_ids, to_name, subject, body_original, body_current, reason, status) "
               "SELECT id || '-old', %s, workspace_id, kind, task_ids, to_name, subject, body_original, body_current, reason, "
               "CASE WHEN kind='stakeholder_update' THEN 'rejected' ELSE 'pending' END FROM proposals WHERE run_id=%s", (old, run))
    db.execute("UPDATE runs SET status='failed' WHERE id=%s", (old,))
    other = workspace.new_id("test")
    assert sweeper.sweep(other)["drafts_closed"] == 0  # another workspace's sweep leaves them alone
    assert sweeper.sweep(demo_ws)["drafts_closed"] == 2
    assert statuses(old) == {"closed", "rejected"} and statuses(run) == {"pending"}
    assert sweeper.sweep(demo_ws)["drafts_closed"] == 0


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_a_closed_draft_cannot_be_decided_or_edited_and_says_why(demo_ws, monkeypatch, decision):
    rid = broken_run(demo_ws, monkeypatch)
    p = db.fetchone("SELECT * FROM proposals WHERE run_id=%s LIMIT 1", (rid,))
    for act in (lambda: runs.decide(p["id"], decision, "J", "web", version=1), lambda: runs.edit(p["id"], "A new text for this draft.", "J", 1)):
        with pytest.raises(runs.DecisionError, match="didn't finish, so its drafts were closed"):
            act()
    assert mail(p["id"]) == []


def test_a_run_still_waiting_keeps_its_drafts(run):
    assert runs.close_drafts(run) == 0 and statuses(run) == {"pending"}


def test_closing_leaves_what_a_person_already_decided(run):
    a, b, c = db.fetchall("SELECT * FROM proposals WHERE run_id=%s ORDER BY id", (run,))
    runs.decide(a["id"], "approve", "J", "web", version=1)
    runs.decide(b["id"], "reject", "J", "web", version=1)
    db.execute("UPDATE runs SET status='failed' WHERE id=%s", (run,))
    assert runs.close_drafts(run) == 1
    assert [now(p["id"])["status"] for p in (a, b, c)] == ["sent", "rejected", "closed"]


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_a_decision_that_took_effect_is_never_reopened(run, decision):
    p = db.fetchone("SELECT * FROM proposals WHERE run_id=%s LIMIT 1", (run,))
    runs.decide(p["id"], decision, "J", "web", version=1)
    before = db.fetchone("SELECT * FROM decisions WHERE proposal_id=%s", (p["id"],))
    assert runs.reopen_expired(run, p["id"]) == "resumed"
    assert db.fetchone("SELECT * FROM decisions WHERE proposal_id=%s", (p["id"],)) == before and now(p["id"])["version"] == 1
