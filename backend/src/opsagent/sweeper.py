"""Finishes anything that got stuck, so no approved email waits for a person to notice.

The queue delivers almost everything. This covers what it can't: a publish that failed, a worker
that died after its last retry, a decision whose resume crashed, a run whose process was killed.
Safe to run at any time, any number of times: every action it takes is idempotent.
"""

from __future__ import annotations

import logging
from typing import Any

from opsagent import db, kv, queue, runs
from opsagent.config import get_settings
from opsagent.outbox import service as outbox

log = logging.getLogger(__name__)

QUIET_S = 60  # leave fresh work to the queue
RUN_TIMEOUT_S = 6 * 60  # longer than any function may run (300 s)
# Older than this, an approved email may no longer make sense, so a person decides, not a timer.
TOO_OLD_H = 24


def sweep(workspace_id: str | None = None, limit: int = 50) -> dict[str, int]:
    scope = "" if workspace_id is None else " AND {}.workspace_id = %(ws)s"
    args: dict[str, Any] = {"ws": workspace_id, "quiet": QUIET_S, "n": limit}
    out = {"runs_closed": 0, "decisions_resumed": 0, "sends_requeued": 0, "sends_expired": 0,
           "decisions_reopened": 0, "drafts_closed": 0, "errors": 0}

    out["runs_closed"] = db.execute(
        "UPDATE runs SET status='failed', error='Stopped before finishing: the process was shut down.', finished_at=now() "
        f"WHERE status='running' AND started_at < now() - make_interval(secs => {RUN_TIMEOUT_S})"
        + scope.format("runs"), args,
    )

    out["drafts_closed"] = db.execute(
        "UPDATE proposals SET status='closed', decided_at=now() FROM runs "
        "WHERE runs.id = proposals.run_id AND runs.status = 'failed' AND proposals.status = 'pending'"
        + scope.format("proposals"), args,
    )

    decided = db.fetchall(
        "SELECT d.proposal_id, p.run_id, p.workspace_id, "
        f"  d.created_at < now() - interval '{TOO_OLD_H} hours' AS expired "
        "FROM decisions d JOIN proposals p ON p.id = d.proposal_id "
        "JOIN runs r ON r.id = p.run_id WHERE d.applied_at IS NULL AND r.status = 'awaiting_approval' "
        "AND d.created_at < now() - make_interval(secs => %(quiet)s)"
        + scope.format("p") + " ORDER BY d.id LIMIT %(n)s", args,
    )
    for d in decided:
        try:
            if d["expired"]:
                if runs.reopen_expired(d["run_id"], d["proposal_id"]) == "reopened":
                    out["decisions_reopened"] += 1
                    _tell_slack(d["proposal_id"])
            elif runs.resume_decided(d["run_id"], d["proposal_id"]):
                out["decisions_resumed"] += 1
        except Exception:  # noqa: BLE001 - one broken run must not block the rest
            log.exception("sweeper: could not resume %s", d["proposal_id"])
            out["errors"] += 1

    stuck = db.fetchall(
        "SELECT o.idempotency_key, o.attempts, o.checks, p.run_id, o.workspace_id, o.proposal_id, o.to_email, "
        f"  o.queued_at < now() - interval '{TOO_OLD_H} hours' AS expired "
        "FROM outbox o JOIN proposals p ON p.id = o.proposal_id "
        "WHERE o.state IN ('queued','sending') "
        "AND GREATEST(o.queued_at, o.last_attempt_at, o.next_try_at) < now() - make_interval(secs => %(quiet)s)"
        + scope.format("o") + " ORDER BY o.created_at LIMIT %(n)s", args,
    )
    for o in stuck:
        try:
            if o["expired"]:
                outbox.mark_failed(o, "Waited more than a day to be sent. Check it still makes sense, then retry.", "sweeper")
                out["sends_expired"] += 1
            else:
                queue.publish_retry(o["idempotency_key"], 0, f"sweep-a{o['attempts']}c{o['checks']}")
                out["sends_requeued"] += 1
        except Exception:  # noqa: BLE001
            log.exception("sweeper: could not requeue %s", o["idempotency_key"])
            out["errors"] += 1
    return out


def _tell_slack(proposal_id: str) -> None:
    """A draft decided in Slack has to come back in Slack: its card says "Approved" and has no buttons."""
    p = db.fetchone("SELECT * FROM proposals WHERE id=%s", (proposal_id,))
    if p is None or not (p["slack_channel"] and p["slack_ts"] and get_settings().slack_bot_token):
        return
    try:
        from opsagent.slack import app as slack

        slack.card_reopened(p)
    except Exception:  # noqa: BLE001 - it is back in /admin either way
        log.exception("sweeper: could not put %s back in Slack", proposal_id)


def sweep_quietly(workspace_id: str) -> None:
    """Called when someone is looking at unfinished work; at most every 20 s per workspace."""
    try:
        if kv.redis().set(kv.k("swept", workspace_id), "1", nx=True, ex=20):
            sweep(workspace_id, limit=10)
    except Exception:  # noqa: BLE001 - a page load must never fail because of this
        log.exception("sweep of %s failed", workspace_id)
