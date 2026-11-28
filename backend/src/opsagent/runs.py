"""Run lifecycle: start (streamed), decide (resume an interrupt), finalize, summarise."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from functools import lru_cache
from typing import Any

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command

from opsagent import db, kv, llm
from opsagent.connectors.mail import duplicates
from opsagent.graph.graph import build
from opsagent.trace.recorder import emit
from opsagent.workspace import new_id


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


def create_run(workspace_id: str, trigger: str, as_of: date | None = None) -> str:
    run_id = new_id("run")
    db.execute(
        "INSERT INTO runs (id, workspace_id, trigger, as_of_date) VALUES (%s,%s,%s,%s)",
        (run_id, workspace_id, trigger, as_of or date.today()),
    )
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
    _update_cost(run_id)
    yield {"type": "done", **summary(run_id)}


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


def edit(proposal_id: str, body: str, actor: str) -> dict[str, Any]:
    body = body.strip()
    if not body or len(body) > 4000:
        raise DecisionError("Draft must be between 1 and 4000 characters.")
    with db.tx() as c:
        p = c.execute("SELECT * FROM proposals WHERE id=%s FOR UPDATE", (proposal_id,)).fetchone()
        if p is None:
            raise DecisionError("Unknown draft.", "not_found")
        if p["status"] != "pending":
            raise DecisionError("This draft was already decided.", "conflict")
        if body == p["body_current"]:
            return p
        c.execute(
            "INSERT INTO proposal_edits (proposal_id, version, body_before, body_after, actor) VALUES (%s,%s,%s,%s,%s)",
            (proposal_id, p["version"] + 1, p["body_current"], body, actor),
        )
        p = c.execute(
            "UPDATE proposals SET body_current=%s, version=version+1 WHERE id=%s RETURNING *", (body, proposal_id)
        ).fetchone()
        c.execute(
            "INSERT INTO audit_log (workspace_id, run_id, proposal_id, actor, action, detail) VALUES (%s,%s,%s,%s,'edited',%s)",
            (p["workspace_id"], p["run_id"], proposal_id, actor, db.jsonb({"version": p["version"]})),
        )
    emit(p["run_id"], "decision", "edit", f"{actor} edited the draft to {p['to_name'] or 'ops lead'} (v{p['version']})",
         output={"proposal_id": proposal_id, "version": p["version"]}, actor=actor)
    return p


def decide(
    proposal_id: str, decision: str, actor: str, source: str, reason: str | None = None, body: str | None = None
) -> dict[str, Any]:
    if decision not in ("approve", "reject"):
        raise DecisionError("decision must be approve or reject")
    p = db.fetchone("SELECT * FROM proposals WHERE id=%s", (proposal_id,))
    if p is None:
        raise DecisionError("Unknown draft.", "not_found")
    if body is not None and decision == "approve":
        p = edit(proposal_id, body, actor)
    with db.tx() as c:
        inserted = c.execute(
            "INSERT INTO decisions (proposal_id, decision, actor, source, reason) VALUES (%s,%s,%s,%s,%s) "
            "ON CONFLICT (proposal_id) DO NOTHING",
            (proposal_id, decision, actor, source, (reason or "")[:500] or None),
        ).rowcount
        prev = None
        if not inserted:
            prev = c.execute("SELECT decision, actor, source, reason FROM decisions WHERE proposal_id=%s", (proposal_id,)).fetchone()
    if prev is not None:
        # The same person re-sending the same decision (a retried request, or a resume
        # that failed half-way) finishes the resume. Anyone else gets a conflict.
        if prev["decision"] == decision and prev["actor"] == actor and pending_interrupt(p["run_id"], proposal_id):
            _resume(p["run_id"], proposal_id, {"decision": decision, "actor": prev["actor"], "source": prev["source"], "reason": prev["reason"]})
            return db.fetchone("SELECT * FROM proposals WHERE id=%s", (proposal_id,))  # type: ignore[return-value]
        past = {"approve": "approved", "reject": "rejected"}[prev["decision"]]
        raise DecisionError(f"Already {past} by {prev['actor']}.", "conflict")
    with db.tx() as c:
        c.execute(
            "INSERT INTO audit_log (workspace_id, run_id, proposal_id, actor, action, detail) VALUES (%s,%s,%s,%s,%s,%s)",
            (p["workspace_id"], p["run_id"], proposal_id, actor, {"approve": "approved", "reject": "rejected"}[decision],
             db.jsonb({"source": source, "reason": reason, "version": p["version"]})),
        )
    _resume(p["run_id"], proposal_id, {"decision": decision, "actor": actor, "source": source, "reason": reason})
    return db.fetchone("SELECT * FROM proposals WHERE id=%s", (proposal_id,))  # type: ignore[return-value]


def _resume(run_id: str, proposal_id: str, payload: dict[str, Any]) -> None:
    # One resume at a time per run: parallel approvals on the same checkpoint thread
    # are serialised instead of racing each other.
    with kv.lock(f"run:{run_id}", ttl_ms=120_000, wait_ms=60_000):
        iid = pending_interrupt(run_id, proposal_id)
        if iid is None:
            return  # already resumed (e.g. a retried request); the decision row is the truth
        graph().invoke(Command(resume={iid: payload}), _config(run_id))
    _update_cost(run_id)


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
               COUNT(*) FILTER (WHERE status IN ('approved','sent')) AS approved,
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
        "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
    }


__all__ = ["create_run", "decide", "duplicates", "edit", "execute_run", "finalize", "stream_run", "summary"]
