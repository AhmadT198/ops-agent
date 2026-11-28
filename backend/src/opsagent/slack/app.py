"""Slack approvals (Bolt). Acks within 3 seconds; slow work runs as QStash jobs.

/ops run          -> run the agent, post one card per draft
Approve           -> decision job -> resume graph -> outbox
Edit / Reject     -> modal -> decision job
Only the assignee (if mapped to a Slack user) or an ops lead may decide a card.
"""

from __future__ import annotations

import os
import time
from functools import lru_cache
from typing import Any

from slack_bolt import App
from slack_sdk import WebClient

from opsagent import db, queue, runs, workspace
from opsagent.config import get_settings
from opsagent.slack import blocks

SLACK_WS = "slack_demo"  # the public Slack sandbox workspace (shared, fake data)


@lru_cache
def client() -> WebClient:
    return WebClient(token=get_settings().slack_bot_token)


def ops_leads() -> set[str]:
    ids = {x.strip() for x in os.environ.get("SLACK_OPS_LEAD_IDS", "").split(",") if x.strip()}
    rows = db.fetchall("SELECT slack_user_id FROM people WHERE role='ops_lead' AND slack_user_id IS NOT NULL")
    return ids | {r["slack_user_id"] for r in rows}


def can_decide(p: dict[str, Any], user_id: str) -> tuple[bool, str | None]:
    if user_id in ops_leads():
        return True, None
    if not p.get("assignee"):
        return True, None
    row = db.fetchone("SELECT slack_user_id FROM people WHERE workspace_id=%s AND name=%s", (p["workspace_id"], p["assignee"]))
    if not row or not row["slack_user_id"]:
        return True, None  # assignee not mapped to Slack: anyone in the channel may decide
    return user_id == row["slack_user_id"], row["slack_user_id"]


def _user_name(user_id: str) -> str:
    try:
        u = client().users_info(user=user_id)["user"]
        return u.get("profile", {}).get("display_name") or u.get("real_name") or u["name"]
    except Exception:  # noqa: BLE001
        return user_id


# ---- jobs (run from QStash, no 3-second limit) ------------------------------------------


SLACK_LIVE_BUDGET_S = 120  # runs in a QStash job, so it can wait longer than the web demo


def job_run(channel: str, user_id: str) -> dict[str, Any]:
    workspace.ensure_fixture_workspace(SLACK_WS, kind="slack_demo")
    run_id = runs.create_run(SLACK_WS, "slack")
    head = client().chat_postMessage(channel=channel, text=f"<@{user_id}> started an ops run… reading the tracker")
    db.execute("UPDATE runs SET slack_channel=%s, slack_ts=%s WHERE id=%s", (channel, head["ts"], run_id))
    summary = runs.execute_run(run_id, deadline=time.time() + SLACK_LIVE_BUDGET_S)
    note = ""
    if summary["status"] == "failed":
        # Every model failed (free tier busy or out of quota). The Slack sandbox is a demo too, so
        # continue as the recorded run and say so, rather than posting drafts nobody can approve.
        db.execute("DELETE FROM runs WHERE id=%s", (run_id,))
        run_id = runs.create_run(SLACK_WS, "replay")
        db.execute("UPDATE runs SET slack_channel=%s, slack_ts=%s WHERE id=%s", (channel, head["ts"], run_id))
        summary = runs.execute_run(run_id, "replay", "demo")
        note = " · _recorded run: the free AI tier is busy right now_"
    props = db.fetchall("SELECT * FROM proposals WHERE run_id=%s ORDER BY created_at", (run_id,))
    web = get_settings().web_origin
    client().chat_update(
        channel=channel, ts=head["ts"],
        text=(f":white_check_mark: Ops run done: *{summary['drafted']} drafts ready* · 0 sent until you approve · "
              f"<{web}/runs?id={run_id}|trace>{note}"),
    )
    for p in props:
        r = client().chat_postMessage(channel=channel, thread_ts=None, text=f"Draft: {p['subject']}",
                                      blocks=blocks.proposal_card(p))
        db.execute("UPDATE proposals SET slack_channel=%s, slack_ts=%s WHERE id=%s", (channel, r["ts"], p["id"]))
    return summary


def job_decision(pid: str, decision: str, user_id: str, reason: str | None = None, body: str | None = None) -> None:
    name = _user_name(user_id)
    p = db.fetchone("SELECT * FROM proposals WHERE id=%s", (pid,))
    if p is None:
        return
    before = p["body_current"]
    try:
        p = runs.decide(pid, decision, f"{name} (Slack)", "slack", reason=reason, body=body)
    except runs.DecisionError as e:
        if p.get("slack_channel"):
            client().chat_postEphemeral(channel=p["slack_channel"], user=user_id, text=str(e))
        return
    verb = ":white_check_mark: Approved" if decision == "approve" else ":x: Rejected"
    line = f"{verb} by <@{user_id}>" + (f" · _{reason}_" if reason else "") + (" · queued to send" if decision == "approve" else "")
    if p.get("slack_channel") and p.get("slack_ts"):
        client().chat_update(channel=p["slack_channel"], ts=p["slack_ts"], text=line, blocks=blocks.proposal_card(p, line))
        if body is not None and body.strip() != before.strip():
            client().chat_postMessage(channel=p["slack_channel"], thread_ts=p["slack_ts"],
                                      text="Tracked changes: " + blocks.diff_text(before, body))
        run = runs.summary(p["run_id"])
        if run["status"] == "complete":
            r = db.fetchone("SELECT slack_channel, slack_ts FROM runs WHERE id=%s", (p["run_id"],))
            if r and r["slack_ts"]:
                client().chat_postMessage(
                    channel=r["slack_channel"], thread_ts=r["slack_ts"],
                    text=(f"Run summary: {run['drafted']} drafted · {run['approved']} approved · {run['rejected']} rejected · "
                          f"{run['duplicates']} duplicates · ${run['cost_usd']:.2f} (≈${run['paid_cost_usd']:.4f} at paid rates)"))


def _enqueue(path: str, body: dict[str, Any]) -> None:
    if get_settings().queue_mode == "inline":
        if path.endswith("/run"):
            job_run(**body)
        else:
            job_decision(**body)
        return
    queue.publish_run(path, body)


# ---- Bolt app ---------------------------------------------------------------------------


@lru_cache
def bolt() -> App:
    s = get_settings()
    app = App(token=s.slack_bot_token, signing_secret=s.slack_signing_secret, process_before_response=True)

    @app.command("/ops")
    def ops_cmd(ack, command, respond):  # type: ignore[no-untyped-def]
        text = (command.get("text") or "").strip().lower()
        if text not in ("run", "run now", ""):
            ack("Try `/ops run` to draft today's client updates and follow-ups.")
            return
        ack(response_type="in_channel", text=":hourglass_flowing_sand: Running today's ops run… drafts will appear here.")
        _enqueue("/api/slack/jobs/run", {"channel": command["channel_id"], "user_id": command["user_id"]})

    def _guard(body: dict[str, Any], pid: str) -> dict[str, Any] | None:
        p = db.fetchone("SELECT * FROM proposals WHERE id=%s", (pid,))
        if p is None:
            return None
        ok, owner = can_decide(p, body["user"]["id"])
        if not ok:
            client().chat_postEphemeral(channel=body["channel"]["id"], user=body["user"]["id"],
                                        text=f"This draft is assigned to <@{owner}>. Only they or an ops lead can decide it.")
            return None
        if p["status"] != "pending":
            client().chat_postEphemeral(channel=body["channel"]["id"], user=body["user"]["id"], text="Already decided.")
            return None
        return p

    @app.action("approve")
    def on_approve(ack, body, action):  # type: ignore[no-untyped-def]
        ack()
        if _guard(body, action["value"]):
            _enqueue("/api/slack/jobs/decision", {"pid": action["value"], "decision": "approve", "user_id": body["user"]["id"]})

    @app.action("edit")
    def on_edit(ack, body, action):  # type: ignore[no-untyped-def]
        ack()
        p = _guard(body, action["value"])
        if p:
            client().views_open(trigger_id=body["trigger_id"], view=blocks.edit_modal(p))

    @app.action("reject")
    def on_reject(ack, body, action):  # type: ignore[no-untyped-def]
        ack()
        p = _guard(body, action["value"])
        if p:
            client().views_open(trigger_id=body["trigger_id"], view=blocks.reject_modal(p))

    @app.view("edit_submit")
    def on_edit_submit(ack, body, view):  # type: ignore[no-untyped-def]
        ack()
        text = view["state"]["values"]["body"]["v"]["value"] or ""
        _enqueue("/api/slack/jobs/decision", {"pid": view["private_metadata"], "decision": "approve",
                                               "user_id": body["user"]["id"], "body": text})

    @app.view("reject_submit")
    def on_reject_submit(ack, body, view):  # type: ignore[no-untyped-def]
        ack()
        reason = view["state"]["values"]["reason"]["v"].get("value")
        _enqueue("/api/slack/jobs/decision", {"pid": view["private_metadata"], "decision": "reject",
                                               "user_id": body["user"]["id"], "reason": reason})

    return app
