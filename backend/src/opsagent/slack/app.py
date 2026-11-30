"""Slack approvals (Bolt). Acks within 3 seconds; slow work runs as QStash jobs.

/ops run          -> run the agent, post one card per draft
Approve           -> decision job -> resume graph -> outbox
Edit / Reject     -> modal -> decision job
Real drafts: only an ops lead, or the assignee if mapped to a Slack user, may decide a card.
"""

from __future__ import annotations

import time
from functools import lru_cache
from typing import Any

from slack_bolt import App
from slack_sdk import WebClient

from opsagent import db, queue, runs, workspace
from opsagent.config import get_settings
from opsagent.security import guard
from opsagent.slack import blocks

SLACK_WS = "slack_demo"  # the public Slack sandbox workspace (shared, fake data)


@lru_cache
def client() -> WebClient:
    return WebClient(token=get_settings().slack_bot_token)


def ops_leads(workspace_id: str) -> set[str]:
    rows = db.fetchall(
        "SELECT slack_user_id FROM people WHERE workspace_id=%s AND role='ops_lead' AND slack_user_id IS NOT NULL", (workspace_id,)
    )
    return get_settings().slack_leads | {r["slack_user_id"] for r in rows}


def can_decide(p: dict[str, Any], user_id: str) -> tuple[bool, str]:
    """May this Slack user decide this draft? Returns (allowed, why not).

    Real drafts send real email, so they are denied unless the user is an ops lead or the mapped
    assignee: being able to see the channel is not permission. Only the public Slack sandbox,
    where nothing leaves the system, lets anyone decide an unassigned draft."""
    if user_id in ops_leads(p["workspace_id"]):
        return True, ""
    ws = workspace.get(p["workspace_id"]) or {}
    row = None
    if p.get("assignee"):
        row = db.fetchone("SELECT slack_user_id FROM people WHERE workspace_id=%s AND name=%s", (p["workspace_id"], p["assignee"]))
    owner = row["slack_user_id"] if row else None
    if owner:
        return user_id == owner, f"This draft is assigned to <@{owner}>. Only they or an ops lead can decide it."
    return ws.get("kind") == "slack_demo", "Only an ops lead can decide this draft."


def _user_name(user_id: str) -> str:
    try:
        u = client().users_info(user=user_id)["user"]
        return u.get("profile", {}).get("display_name") or u.get("real_name") or u["name"]
    except Exception:  # noqa: BLE001
        return user_id


# ---- jobs (run from QStash, no 3-second limit) ------------------------------------------


SLACK_LIVE_BUDGET_S = 120  # runs in a QStash job, so it can wait longer than the web demo


def job_run(channel: str, user_id: str, job_id: str | None = None) -> dict[str, Any]:
    workspace.ensure_fixture_workspace(SLACK_WS, kind="slack_demo")
    run_id = runs.create_run(SLACK_WS, "slack", run_id=runs.run_id_for_job(job_id))
    head = client().chat_postMessage(channel=channel, text=f"<@{user_id}> started an ops run… reading the tracker")
    db.execute("UPDATE runs SET slack_channel=%s, slack_ts=%s WHERE id=%s", (channel, head["ts"], run_id))
    note = ""
    if guard.reserve_budget():
        try:
            summary = runs.execute_run(run_id, deadline=time.time() + SLACK_LIVE_BUDGET_S)
        finally:
            guard.settle_run(run_id)
    else:
        summary = runs.execute_run(run_id, "replay", "demo")
        note = " · _recorded run: today's live AI budget is used up_"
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


def job_decision(
    pid: str, decision: str, user_id: str, reason: str | None = None, body: str | None = None, version: int | None = None
) -> None:
    name = _user_name(user_id)
    p = db.fetchone("SELECT * FROM proposals WHERE id=%s", (pid,))
    if p is None:
        return
    before = p["body_current"]
    try:
        # checked again here: the button's check ran earlier, in another process
        allowed, why = can_decide(p, user_id)
        if not allowed:
            raise runs.DecisionError(why, "forbidden")
        # the ID, not only the display name, which anyone can change
        p = runs.decide(pid, decision, f"{name} (Slack {user_id})", "slack", reason=reason, body=body, version=version)
    except runs.DecisionError as e:
        if p.get("slack_channel"):
            client().chat_postEphemeral(channel=p["slack_channel"], user=user_id, text=str(e))
        return
    verb = ":white_check_mark: Approved" if decision == "approve" else ":x: Rejected"
    line = f"{verb} by <@{user_id}>" + (f" · _{blocks.esc(reason)}_" if reason else "") + (" · queued to send" if decision == "approve" else "")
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


def card_reopened(p: dict[str, Any]) -> None:
    text = "This approval couldn't be sent for a day. Please check the draft and decide again."
    client().chat_update(channel=p["slack_channel"], ts=p["slack_ts"], text=text, blocks=blocks.proposal_card(p))
    # an updated card notifies nobody
    client().chat_postMessage(channel=p["slack_channel"], thread_ts=p["slack_ts"], text=f":warning: {text}")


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

    def _guard(body: dict[str, Any], ref: str) -> dict[str, Any] | None:
        pid, version = blocks.parse_ref(ref)
        p = db.fetchone("SELECT * FROM proposals WHERE id=%s", (pid,))
        if p is None:
            return None
        ok, why = can_decide(p, body["user"]["id"])
        if not ok:
            client().chat_postEphemeral(channel=body["channel"]["id"], user=body["user"]["id"], text=why)
            return None
        if p["status"] != "pending":
            client().chat_postEphemeral(channel=body["channel"]["id"], user=body["user"]["id"], text="Already decided.")
            return None
        if p["version"] != version:
            client().chat_postEphemeral(channel=body["channel"]["id"], user=body["user"]["id"], text=runs.STALE)
            return None
        return p

    @app.action("approve")
    def on_approve(ack, body, action):  # type: ignore[no-untyped-def]
        ack()
        p = _guard(body, action["value"])
        if p:
            _enqueue("/api/slack/jobs/decision", {"pid": p["id"], "version": p["version"], "decision": "approve",
                                                  "user_id": body["user"]["id"]})

    @app.action("edit")
    def on_edit(ack, body, action):  # type: ignore[no-untyped-def]
        ack()
        p = _guard(body, action["value"])
        if p and len(p["body_current"]) > blocks.MODAL_LIMIT:
            client().chat_postEphemeral(channel=body["channel"]["id"], user=body["user"]["id"],
                                        text="This draft is too long to edit in Slack. Approve or reject it here, or edit it on the web.")
        elif p:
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
        pid, version = blocks.parse_ref(view["private_metadata"])
        text = view["state"]["values"]["body"]["v"]["value"] or ""
        _enqueue("/api/slack/jobs/decision", {"pid": pid, "version": version, "decision": "approve",
                                               "user_id": body["user"]["id"], "body": text})

    @app.view("reject_submit")
    def on_reject_submit(ack, body, view):  # type: ignore[no-untyped-def]
        ack()
        pid, version = blocks.parse_ref(view["private_metadata"])
        reason = view["state"]["values"]["reason"]["v"].get("value")
        _enqueue("/api/slack/jobs/decision", {"pid": pid, "version": version, "decision": "reject",
                                               "user_id": body["user"]["id"], "reason": reason})

    return app
