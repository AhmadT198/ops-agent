"""The full approve-first flow on the recorded demo run: no LLM, no network."""

import pytest

from opsagent import db, runs


def test_full_flow(demo_ws):
    run_id = runs.create_run(demo_ws, "replay")
    s = runs.execute_run(run_id, "replay", "demo")
    assert s["status"] == "awaiting_approval" and s["drafted"] == 3
    props = {p["to_name"]: p for p in db.fetchall("SELECT * FROM proposals WHERE run_id=%s", (run_id,))}
    assert set(props) == {"Demo Writer", "Demo Photographer", "Demo Customer"}
    covered = {t for p in props.values() for t in p["task_ids"]}
    assert {"T-101", "T-102", "T-103"} <= covered

    # nothing is sent before a human decides
    assert db.fetchone("SELECT COUNT(*) AS n FROM outbox WHERE workspace_id=%s", (demo_ws,))["n"] == 0

    customer = props["Demo Customer"]
    runs.decide(customer["id"], "approve", "Demo Lead", "web", body=customer["body_current"] + "\nP.S. Preview on Thursday.")
    runs.decide(props["Demo Photographer"]["id"], "approve", "Demo Lead", "web")
    with pytest.raises(runs.DecisionError):
        runs.decide(props["Demo Photographer"]["id"], "reject", "Demo Developer", "slack")
    runs.decide(props["Demo Writer"]["id"], "reject", "Demo Lead", "web", reason="Too formal, two lines max.")

    s = runs.summary(run_id)
    assert (s["drafted"], s["approved"], s["rejected"], s["duplicates"], s["status"]) == (3, 2, 1, 0, "complete")
    sent = db.fetchone("SELECT body FROM outbox o JOIN proposals p ON p.id=o.proposal_id WHERE p.id=%s", (customer["id"],))
    assert "Preview on Thursday" in sent["body"]  # the edited version is what was sent
    fb = db.fetchall("SELECT reason FROM feedback WHERE workspace_id=%s", (demo_ws,))
    assert fb[0]["reason"] == "Too formal, two lines max."

    kinds = [e["kind"] for e in db.fetchall("SELECT kind FROM trace_events WHERE run_id=%s ORDER BY seq", (run_id,))]
    assert kinds.count("decision") >= 4 and "send" in kinds


def test_feedback_reaches_next_run_prompt(demo_ws):
    db.execute("INSERT INTO feedback (workspace_id, proposal_kind, reason) VALUES (%s,'followup_email','Never start with Dear')", (demo_ws,))
    from datetime import date

    from opsagent.graph.prompts import system_prompt
    from opsagent.workspace import load_context

    assert "Never start with Dear" in system_prompt(load_context(demo_ws, date.today()))
