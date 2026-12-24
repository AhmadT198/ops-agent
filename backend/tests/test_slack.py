"""Slack flow against a fake Slack client: cards, decisions, card updates, assignee rule."""



import pytest

from opsagent import db, runs, workspace
from opsagent.slack import app as slack_app
from opsagent.slack import blocks


class FakeSlack:
    def __init__(self):
        self.calls = []
        self.n = 0

    def _ts(self):
        self.n += 1
        return f"1700000000.{self.n:06d}"

    def chat_postMessage(self, **kw):
        self.calls.append(("post", kw))
        return {"ts": self._ts()}

    def chat_update(self, **kw):
        self.calls.append(("update", kw))
        return {"ok": True}

    def chat_postEphemeral(self, **kw):
        self.calls.append(("ephemeral", kw))

    def users_info(self, user):
        return {"user": {"name": "jordan", "profile": {"display_name": "Demo Lead"}}}


@pytest.fixture
def slack(monkeypatch):
    fake = FakeSlack()
    monkeypatch.setattr(slack_app, "client", lambda: fake)
    real = runs.execute_run
    monkeypatch.setattr(runs, "execute_run", lambda run_id, *a, **k: real(run_id, "replay", "demo"))
    db.execute("DELETE FROM workspaces WHERE id=%s", (slack_app.SLACK_WS,))
    yield fake
    db.execute("DELETE FROM sandbox_mailbox WHERE workspace_id=%s", (slack_app.SLACK_WS,))
    workspace.reset(slack_app.SLACK_WS)


def test_run_posts_one_card_per_draft(slack):
    s = slack_app.job_run("C1", "U1")
    cards = [kw for op, kw in slack.calls if op == "post" and kw.get("blocks")]
    assert s["drafted"] == 3 and len(cards) == 3
    actions = [b for b in cards[0]["blocks"] if b["type"] == "actions"][0]
    assert [e["action_id"] for e in actions["elements"]] == ["approve", "edit", "reject"]


def test_edit_approve_updates_card_and_posts_diff(slack):
    slack_app.job_run("C1", "U1")
    p = db.fetchone("SELECT * FROM proposals WHERE workspace_id=%s AND kind='stakeholder_update'", (slack_app.SLACK_WS,))
    slack_app.job_decision(p["id"], "approve", "U1", body=p["body_current"] + "\nSee you Thursday.")
    updates = [kw for op, kw in slack.calls if op == "update" and kw.get("blocks")]
    assert "Approved by <@U1>" in updates[-1]["text"]
    assert not any(b["type"] == "actions" for b in updates[-1]["blocks"])  # buttons gone
    diffs = [kw for op, kw in slack.calls if op == "post" and "Tracked changes" in kw.get("text", "")]
    assert diffs and "*See you Thursday.*" in diffs[0]["text"]
    assert db.fetchone("SELECT actor, source FROM decisions WHERE proposal_id=%s", (p["id"],)) == {"actor": "Demo Lead (Slack U1)", "source": "slack"}


def test_assignee_rule(slack):
    slack_app.job_run("C1", "U1")
    p = db.fetchone("SELECT * FROM proposals WHERE workspace_id=%s AND kind='followup_email' LIMIT 1", (slack_app.SLACK_WS,))
    db.execute("UPDATE proposals SET assignee='Demo Developer' WHERE id=%s", (p["id"],))
    db.execute("UPDATE people SET slack_user_id='U_SAM' WHERE workspace_id=%s AND name='Demo Developer'", (slack_app.SLACK_WS,))
    p = db.fetchone("SELECT * FROM proposals WHERE id=%s", (p["id"],))
    assert slack_app.can_decide(p, "U_SAM")[0] is True
    assert slack_app.can_decide(p, "U_OTHER")[0] is False


def test_summary_posted_when_run_completes(slack):
    slack_app.job_run("C1", "U1")
    ps = db.fetchall("SELECT id FROM proposals WHERE workspace_id=%s", (slack_app.SLACK_WS,))
    for i, p in enumerate(ps):
        slack_app.job_decision(p["id"], "approve" if i < 2 else "reject", "U1", reason=None if i < 2 else "not needed")
    texts = [kw["text"] for op, kw in slack.calls if op == "post"]
    assert any(t.startswith("Run summary: 3 drafted · 2 approved · 1 rejected · 0 duplicates") for t in texts)


def test_diff_text():
    assert blocks.diff_text("a b c", "a x c") == "a ~b~ *x* c"





def test_models_down_falls_back_to_recorded_run(slack, monkeypatch):
    from opsagent.graph import graph

    def down(*_a, **_k):
        raise RuntimeError("all models failed: 429 RESOURCE_EXHAUSTED")

    monkeypatch.setattr(graph, "_invoke_with_fallbacks", down)
    real = runs.stream_run
    monkeypatch.setattr(runs, "execute_run", lambda run_id, mode="live", cas="", deadline=0, chain="": [
        *real(run_id, mode, cas, deadline, chain)] and runs.summary(run_id))
    s = slack_app.job_run("C1", "U1")
    head = [kw for op, kw in slack.calls if op == "update"][0]
    assert s["drafted"] == 3 and s["trigger"] == "replay"
    assert "recorded run" in head["text"]
    assert len([kw for op, kw in slack.calls if op == "post" and kw.get("blocks")]) == 3
