"""Run lifecycle: start (streamed), decide (resume an interrupt), finalize, summarise."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Iterator
from datetime import date
from functools import lru_cache
from typing import Any

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command

from opsagent import db, kv, llm, workspace
from opsagent.connectors.mail import duplicates
from opsagent.graph.graph import build
from opsagent.trace.recorder import emit
from opsagent.workspace import new_id

log = logging.getLogger(__name__)


class DecisionError(Exception):
    def __init__(self, message: str, code: str = "invalid") -> None:
        super().__init__(message)
        self.code = code


@lru_cache
def graph():  # type: ignore[no-untyped-def]
    return build(PostgresSaver(db.pool()))  # type: ignore[arg-type]


def _config(run_id: str) -> dict[str, Any]:
    cfg: dict[str, Any] = {"configurable": {"thread_id": run_id}, "recursion_limit": 80, "run_name": "ops-run"}
    handler = _langfuse()
    if handler is not None:
        cfg["callbacks"] = [handler]
        cfg["metadata"] = {"langfuse_session_id": run_id, "langfuse_tags": ["ops-agent"]}
    return cfg


def _langfuse():  # type: ignore[no-untyped-def]
    """Langfuse tracing when keys are configured (reads LANGFUSE_* from the environment)."""
    import os

    from opsagent.config import get_settings

    s = get_settings()
    if not (s.langfuse_public_key and s.langfuse_secret_key):
        return None
    os.environ.setdefault("LANGFUSE_PUBLIC_KEY", s.langfuse_public_key)
    os.environ.setdefault("LANGFUSE_SECRET_KEY", s.langfuse_secret_key)
    os.environ.setdefault("LANGFUSE_HOST", s.langfuse_host)
    try:
        from langfuse.langchain import CallbackHandler

        return CallbackHandler()
    except Exception:  # noqa: BLE001 - tracing must never break a run
        return None


class AlreadyStarted(Exception):
    """A queue delivered the same job twice. The first delivery owns the run."""


def run_id_for_job(message_id: str | None) -> str | None:
    """The same queue message always means the same run, so a redelivery can't start a second one."""
    return "run_" + hashlib.sha256(message_id.encode()).hexdigest()[:16] if message_id else None


def create_run(workspace_id: str, trigger: str, as_of: date | None = None, run_id: str | None = None) -> str:
    run_id = run_id or new_id("run")
    n = db.execute(
        "INSERT INTO runs (id, workspace_id, trigger, as_of_date) VALUES (%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING",
        (run_id, workspace_id, trigger, as_of or workspace.today(workspace.timezone_of(workspace.get(workspace_id)))),
    )
    if not n:
        raise AlreadyStarted(run_id)
    db.execute(
        "INSERT INTO audit_log (workspace_id, run_id, actor, action, detail) VALUES (%s,%s,%s,'run_started',%s)",
        (workspace_id, run_id, trigger, db.jsonb({"trigger": trigger})),
    )
    return run_id


def stream_run(
    run_id: str, llm_mode: str = "live", cassette: str = "", deadline: float = 0, chain: str = ""
) -> Iterator[dict[str, Any]]:
    """Execute a run until it pauses for approvals, yielding live progress events."""
    run = db.fetchone("SELECT * FROM runs WHERE id=%s", (run_id,))
    if run is None:
        raise KeyError(run_id)
    init = {
        "run_id": run_id, "workspace_id": run["workspace_id"], "as_of": run["as_of_date"].isoformat(),
        "proposal_ids": [], "decisions": [], "llm_mode": llm_mode, "cassette": cassette, "deadline": deadline,
        "llm_chain": chain,
    }
    yield {"type": "run", "run_id": run_id, "status": "running"}
    finished = False
    try:
        yield from graph().stream(init, _config(run_id), stream_mode="custom")
        finished = True
    except Exception as e:
        finished = True
        db.execute("UPDATE runs SET status='failed', error=%s, finished_at=now() WHERE id=%s", (str(e)[:1000], run_id))
        close_drafts(run_id)
        emit(run_id, "error", "run", f"Run failed: {e}")
        yield {"type": "error", "message": str(e)[:300]}
        return
    finally:
        if not finished:  # the client went away mid-run (GeneratorExit): don't leave it "running"
            db.execute(
                "UPDATE runs SET status='failed', error='Stopped before finishing: the page was closed mid-run.', "
                "finished_at=now() WHERE id=%s AND status='running'",
                (run_id,),
            )
            close_drafts(run_id)
    _update_cost(run_id)
    yield {"type": "done", **summary(run_id)}


# Runs inside one serverless request (300 s): stop asking models in time to save what there is.
BACKGROUND_BUDGET_S = 220


def execute_run(run_id: str, llm_mode: str = "live", cassette: str = "", deadline: float = 0) -> dict[str, Any]:
    for _ in stream_run(run_id, llm_mode, cassette, deadline):
        pass
    return summary(run_id)


def _update_cost(run_id: str) -> None:
    r = db.fetchone("SELECT input_tokens, output_tokens, model FROM runs WHERE id=%s", (run_id,))
    if r:
        db.execute(
            "UPDATE runs SET cost_usd=%s, paid_cost_usd=%s WHERE id=%s",
            (llm.actual_cost(r["input_tokens"], r["output_tokens"], r["model"]),
             llm.paid_cost(r["input_tokens"], r["output_tokens"], r["model"]), run_id),
        )


def pending_interrupt(run_id: str, proposal_id: str) -> str | None:
    state = graph().get_state(_config(run_id))
    for t in state.tasks:
        for i in t.interrupts:
            if (i.value or {}).get("proposal_id") == proposal_id:
                return i.id
    return None


CLOSED = "This run didn't finish, so its drafts were closed. Run it again for new ones."
STALE = "This draft changed since you opened it. Read the latest version, then decide."
NOT_READY = "This run isn't waiting for approvals: it's still drafting, or it didn't finish."


def _lock_pending(c: Any, proposal_id: str, version: int | None) -> dict[str, Any]:
    """Lock a draft that is still open for changes, and check it is the version the caller saw."""
    p = c.execute("SELECT * FROM proposals WHERE id=%s FOR UPDATE", (proposal_id,)).fetchone()
    if p is None:
        raise DecisionError("Unknown draft.", "not_found")
    d = c.execute("SELECT decision, actor FROM decisions WHERE proposal_id=%s", (proposal_id,)).fetchone()
    if d:
        raise DecisionError(f"Already {_PAST[d['decision']]} by {d['actor']}.", "conflict")
    if p["status"] == "closed":
        raise DecisionError(CLOSED, "conflict")
    if p["status"] != "pending":
        raise DecisionError("This draft was already decided.", "conflict")
    if version is not None and p["version"] != version:
        raise DecisionError(STALE, "stale")
    return p


def _write_edit(c: Any, p: dict[str, Any], body: str, actor: str) -> dict[str, Any]:
    body = body.strip()
    if not body or len(body) > 4000:
        raise DecisionError("Draft must be between 1 and 4000 characters.")
    if body == p["body_current"]:
        return p
    c.execute(
        "INSERT INTO proposal_edits (proposal_id, version, body_before, body_after, actor) VALUES (%s,%s,%s,%s,%s)",
        (p["id"], p["version"] + 1, p["body_current"], body, actor),
    )
    p = c.execute(
        "UPDATE proposals SET body_current=%s, version=version+1 WHERE id=%s RETURNING *", (body, p["id"])
    ).fetchone()
    c.execute(
        "INSERT INTO audit_log (workspace_id, run_id, proposal_id, actor, action, detail) VALUES (%s,%s,%s,%s,'edited',%s)",
        (p["workspace_id"], p["run_id"], p["id"], actor, db.jsonb({"version": p["version"]})),
    )
    return p


def _emit_edit(p: dict[str, Any], actor: str) -> None:
    emit(p["run_id"], "decision", "edit", f"{actor} edited the draft to {p['to_name'] or 'ops lead'} (v{p['version']})",
         output={"proposal_id": p["id"], "version": p["version"]}, actor=actor)


def edit(proposal_id: str, body: str, actor: str, version: int | None = None) -> dict[str, Any]:
    with db.tx() as c:
        before = _lock_pending(c, proposal_id, version)
        p = _write_edit(c, before, body, actor)
    if p["version"] != before["version"]:
        _emit_edit(p, actor)
    return p


_PAST = {"approve": "approved", "reject": "rejected"}


def decide(
    proposal_id: str, decision: str, actor: str, source: str, reason: str | None = None, body: str | None = None,
    version: int | None = None,
) -> dict[str, Any]:
    """Record a human's decision and act on it.

    Checking the version, saving the edit and recording the decision happen in one transaction on
    the locked draft, so what gets sent is exactly the text this person approved. `version` is the
    one they were looking at; callers acting for a person must pass it."""
    if decision not in ("approve", "reject"):
        raise DecisionError("decision must be approve or reject")
    p = db.fetchone("SELECT * FROM proposals WHERE id=%s", (proposal_id,))
    if p is None:
        raise DecisionError("Unknown draft.", "not_found")
    waiting = pending_interrupt(p["run_id"], proposal_id) is not None
    with db.tx() as c:
        c.execute("SELECT 1 FROM proposals WHERE id=%s FOR UPDATE", (proposal_id,))
        prev = c.execute("SELECT decision, actor FROM decisions WHERE proposal_id=%s", (proposal_id,)).fetchone()
        if prev is None:
            before = _lock_pending(c, proposal_id, version)
            run = c.execute("SELECT status FROM runs WHERE id=%s", (p["run_id"],)).fetchone()
            if not waiting or run["status"] != "awaiting_approval":
                raise DecisionError(NOT_READY, "conflict")
            p = _write_edit(c, before, body, actor) if body is not None and decision == "approve" else before
            c.execute(
                "INSERT INTO decisions (proposal_id, decision, actor, source, reason, version, body) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (proposal_id, decision, actor, source, (reason or "")[:500] or None, p["version"], p["body_current"]),
            )
            c.execute("UPDATE proposals SET status=%s, decided_at=now() WHERE id=%s", (_PAST[decision], proposal_id))
            c.execute(
                "INSERT INTO audit_log (workspace_id, run_id, proposal_id, actor, action, detail) VALUES (%s,%s,%s,%s,%s,%s)",
                (p["workspace_id"], p["run_id"], proposal_id, actor, _PAST[decision],
                 db.jsonb({"source": source, "reason": reason, "version": p["version"]})),
            )
    if prev is not None:
        # The same person re-sending the same decision (a retried request, or a resume
        # that failed half-way) finishes the resume. Anyone else gets a conflict.
        if not (prev["decision"] == decision and prev["actor"] == actor and waiting):
            raise DecisionError(f"Already {_PAST[prev['decision']]} by {prev['actor']}.", "conflict")
    elif p["version"] != before["version"]:
        _emit_edit(p, actor)
    try:
        resume_decided(p["run_id"], proposal_id)
    except Exception as e:  # the decision is recorded; the sweeper finishes it
        log.exception("resume of %s failed", proposal_id)
        emit(p["run_id"], "error", "resume", "Decision saved. Acting on it was delayed and will be retried",
             output={"proposal_id": proposal_id, "error": str(e)[:300]})
    return db.fetchone("SELECT * FROM proposals WHERE id=%s", (proposal_id,))  # type: ignore[return-value]


def resume_decided(run_id: str, proposal_id: str) -> bool:
    """Let the paused run act on a recorded decision. False if there is nothing left to resume."""
    # One resume at a time per run: parallel approvals on the same checkpoint thread
    # are serialised instead of racing each other.
    with kv.lock(f"run:{run_id}", ttl_ms=120_000, wait_ms=60_000):
        iid = pending_interrupt(run_id, proposal_id)
        if iid is None:
            return False  # already resumed (e.g. a retried request); the decision row is the truth
        graph().invoke(Command(resume={iid: {"proposal_id": proposal_id}}), _config(run_id))
    _update_cost(run_id)
    return True


def close_drafts(run_id: str) -> int:
    """Drafts of a run that failed can never be decided, so they shouldn't look as if they could."""
    return db.execute(
        "UPDATE proposals p SET status='closed', decided_at=now() FROM runs r "
        "WHERE p.run_id=%s AND r.id=p.run_id AND r.status='failed' AND p.status='pending'", (run_id,))


def reopen_expired(run_id: str, proposal_id: str) -> str:
    """An approval that couldn't take effect for too long: give the draft back to a person, with the
    reason on it. Returns what happened: reopened | resumed | closed.

    Holds the run's lock, so it can't cross with a resume that is acting on the same decision. A new
    version means nobody can approve it again from a page or a card that doesn't show the reason."""
    with kv.lock(f"run:{run_id}", ttl_ms=30_000):
        iid = pending_interrupt(run_id, proposal_id)
        with db.tx() as c:
            p = c.execute("SELECT * FROM proposals WHERE id=%s FOR UPDATE", (proposal_id,)).fetchone()
            d = c.execute("SELECT * FROM decisions WHERE proposal_id=%s AND applied_at IS NULL", (proposal_id,)).fetchone()
            if p is None or d is None:
                return "resumed"  # it took effect after all
            queued = c.execute("SELECT 1 FROM outbox WHERE proposal_id=%s", (proposal_id,)).fetchone()
            if d["decision"] != "approve" or queued or iid is None:
                # Nothing to take back: a rejection sends nothing, and a queued email has its own expiry.
                c.execute("UPDATE decisions SET applied_at=now() WHERE proposal_id=%s", (proposal_id,))
                if d["decision"] == "approve" and not queued:
                    c.execute("UPDATE proposals SET status='failed' WHERE id=%s", (proposal_id,))
                return "closed"
            when = f"{d['created_at']:%-d %B}"
            reason = re.sub(r"^Approved on [^.]*\. ", "", p["reason"])
            c.execute("DELETE FROM decisions WHERE proposal_id=%s", (proposal_id,))
            c.execute(
                "UPDATE proposals SET status='pending', decided_at=NULL, version=version+1, reason=%s WHERE id=%s",
                (f"Approved on {when} but it couldn't be sent, so check that it still makes sense. {reason}", proposal_id),
            )
            c.execute(
                "INSERT INTO audit_log (workspace_id, run_id, proposal_id, actor, action, detail) VALUES (%s,%s,%s,'sweeper','decision_expired',%s)",
                (p["workspace_id"], run_id, proposal_id,
                 db.jsonb({"actor": d["actor"], "source": d["source"], "version": d["version"], "approved_at": d["created_at"].isoformat()})),
            )
    emit(run_id, "step", "expired", f"The approval by {d['actor']} couldn't take effect for a day. Back to a person to decide again",
         output={"proposal_id": proposal_id})
    return "reopened"


def finalize(run_id: str) -> None:
    db.execute("UPDATE runs SET status='complete', finished_at=now() WHERE id=%s", (run_id,))
    emit(run_id, "step", "summarize", "Run complete", output=summary(run_id))


def summary(run_id: str) -> dict[str, Any]:
    r = db.fetchone("SELECT * FROM runs WHERE id=%s", (run_id,))
    if r is None:
        raise KeyError(run_id)
    counts = db.fetchone(
        """
        SELECT COUNT(*) AS drafted,
               COUNT(*) FILTER (WHERE status IN ('approved','sent','failed')) AS approved,
               COUNT(*) FILTER (WHERE status = 'rejected') AS rejected,
               COUNT(*) FILTER (WHERE status = 'pending') AS pending,
               COUNT(*) FILTER (WHERE status = 'sent') AS sent
        FROM proposals WHERE run_id=%s
        """,
        (run_id,),
    ) or {}
    skipped = db.fetchone(
        "SELECT COALESCE(SUM(o.skipped_retries),0) AS n FROM outbox o JOIN proposals p ON p.id=o.proposal_id WHERE p.run_id=%s",
        (run_id,),
    )
    dup = db.fetchone(
        """
        SELECT COALESCE(SUM(c - 1), 0) AS dups FROM (
            SELECT COUNT(*) AS c FROM sandbox_mailbox m
            JOIN outbox o ON o.message_id = m.message_id
            JOIN proposals p ON p.id = o.proposal_id
            WHERE p.run_id = %s GROUP BY m.message_id) s
        """,
        (run_id,),
    )
    return {
        "run_id": run_id,
        "status": r["status"],
        "trigger": r["trigger"],
        "model": r["model"],
        "as_of": r["as_of_date"].isoformat(),
        "drafted": int(counts.get("drafted", 0)),
        "approved": int(counts.get("approved", 0)),
        "rejected": int(counts.get("rejected", 0)),
        "pending": int(counts.get("pending", 0)),
        "sent": int(counts.get("sent", 0)),
        "duplicates": int(dup["dups"]) if dup else 0,
        "retries_skipped": int(skipped["n"]) if skipped else 0,
        "input_tokens": r["input_tokens"],
        "output_tokens": r["output_tokens"],
        "llm_calls": r["llm_calls"],
        "cost_usd": float(r["cost_usd"]),
        "paid_cost_usd": float(r["paid_cost_usd"]),
        "started_at": r["started_at"].isoformat(),
        "error": r["error"],
        "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
    }


__all__ = ["create_run", "decide", "duplicates", "edit", "execute_run", "finalize", "stream_run", "summary"]
