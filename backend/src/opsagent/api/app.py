"""HTTP API (FastAPI). Thin: all behaviour lives in runs / outbox / workspace."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator
from typing import Any

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from opsagent import db, runs, sweeper, workspace
from opsagent.config import get_settings
from opsagent.outbox import service as outbox
from opsagent.security import guard
from opsagent.trace.recorder import events as trace_events

log = logging.getLogger(__name__)

get_settings().require_safe()

app = FastAPI(title="Ops Agent", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[get_settings().web_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(runs.DecisionError)
def _decision_error(_: Request, e: runs.DecisionError) -> JSONResponse:
    code = {"not_found": 404, "conflict": 409, "stale": 409, "forbidden": 403}.get(e.code, 400)
    return JSONResponse({"detail": str(e), "code": e.code}, status_code=code)


@app.exception_handler(RequestValidationError)
def _bad_request(_: Request, e: RequestValidationError) -> JSONResponse:
    """One readable sentence instead of a list of objects."""
    parts = []
    for err in e.errors():
        field = str(err["loc"][-1]) if err.get("loc") else ""
        if err["type"] == "string_too_long":
            parts.append(f"The {'reason' if field == 'reason' else 'draft'} is too long "
                         f"(at most {err['ctx']['max_length']} characters).")
        else:
            parts.append(f"{field}: {err['msg']}")
    return JSONResponse({"detail": " ".join(parts) or "Invalid request."}, status_code=422)


@app.exception_handler(UnicodeError)
@app.exception_handler(json.JSONDecodeError)
@app.exception_handler(psycopg.DataError)
def _bad_text(_: Request, e: Exception) -> JSONResponse:
    """Text Postgres or UTF-8 can't represent (NUL bytes, lone surrogates, broken encoding)."""
    return JSONResponse({"detail": "That contains characters that can't be saved."}, status_code=400)


@app.exception_handler(Exception)
def _unexpected(_: Request, e: Exception) -> JSONResponse:
    """Also what a page shows when Postgres, Redis or QStash is unreachable."""
    log.error("unhandled error", exc_info=e)
    return JSONResponse({"detail": "The server had a problem. Please try again in a moment."}, status_code=500)


def _json(v: Any) -> Any:
    return json.loads(json.dumps(v, default=str))


# ---- health ----------------------------------------------------------------------------


@app.get("/api/health")
def health() -> dict[str, Any]:
    db.fetchone("SELECT 1 AS ok")
    s = get_settings()
    return {"ok": True, "model": s.llm_model, "env": s.env}


# ---- demo: landing -----------------------------------------------------------------------


@app.get("/api/demo/state")
def demo_state(request: Request, ws: str = Depends(guard.demo_workspace)) -> Any:
    latest = db.fetchone("SELECT id, status FROM runs WHERE workspace_id=%s ORDER BY started_at DESC LIMIT 1", (ws,))
    if latest and latest["status"] == "running":  # closes it if the process behind it is long gone
        sweeper.sweep_quietly(ws)
    today = guard.visitor_today(request)
    return _json({
        "workspace_id": ws,
        "today": today.isoformat(),
        "sheet": workspace.sheet_preview(ws, today),
        "latest_run": runs.summary(latest["id"]) if latest else None,
        "budget_left": guard.budget_left(),
        "human_verified": guard.passed_human_check(request, ws),
    })


@app.post("/api/demo/reset")
def demo_reset(response: Response, ws: str = Depends(guard.demo_workspace)) -> dict[str, Any]:
    workspace.reset(ws)
    workspace.ensure_fixture_workspace(ws, kind="demo")
    return {"ok": True}


class RunRequest(BaseModel):
    turnstile_token: str | None = None
    recorded: bool = False  # the visitor's bot check didn't pass: show the recorded run, which needs none


def _sse(gen: Iterator[dict[str, Any]]) -> Iterator[str]:
    for ev in gen:
        yield f"data: {json.dumps(ev, default=str)}\n\n"


DEMO_LIVE_BUDGET_S = 45  # a visitor waits this long at most before the recorded run takes over

BUSY_NOTICE = (
    "The free AI tier is busy right now, so this is a recorded run. "
    "Approvals, the outbox and the trace are still fully live."
)


BUDGET_NOTICE = "Today's live AI budget is used up, so this is a recorded run."
RECORDED_NOTICE = "This is a recorded run. Approvals, the outbox and the trace are fully live."


def demo_events(ws: str, run_id: str, live: bool, notice: str = BUDGET_NOTICE) -> Iterator[dict[str, Any]]:
    """A public demo run never dead-ends: if every model fails, it continues as the recorded run."""
    if not live:
        yield {"type": "notice", "message": notice}
        yield from runs.stream_run(run_id, "replay", "demo")
        return
    started = db.fetchone("SELECT as_of_date FROM runs WHERE id=%s", (run_id,))
    failed: dict[str, Any] | None = None
    chain = get_settings().demo_llm_chain  # Gemini first here: a visitor is watching
    try:
        for ev in runs.stream_run(run_id, "live", "", deadline=time.time() + DEMO_LIVE_BUDGET_S, chain=chain):
            if ev.get("type") == "error":
                failed = ev
                break
            yield ev
    finally:  # also when the visitor closes the page mid-run: those requests were used too
        guard.settle_run(run_id)
    if failed is None:
        return
    log.warning("demo run %s failed, falling back to the recorded run: %s", run_id, failed["message"])
    # Drop the half-finished run so the visitor's sandbox holds one clean run, then replay.
    db.execute("DELETE FROM runs WHERE id=%s", (run_id,))
    replay_id = runs.create_run(ws, "replay", started["as_of_date"] if started else None)
    yield {"type": "notice", "message": BUSY_NOTICE}
    yield from runs.stream_run(replay_id, "replay", "demo")


@app.post("/api/demo/runs")
def demo_run(body: RunRequest, request: Request, ws: str = Depends(guard.demo_workspace)) -> StreamingResponse:
    ip = guard.client_ip(request)
    guard.check_run_limit(ip)  # first: a refused run must not use up the visitor's one-time human check
    fresh_human = live = False
    if body.recorded:
        guard.check_recorded_limit()
    else:
        fresh_human = guard.require_human(body.turnstile_token, request, ws, ip)
        live = guard.reserve_budget()
    run_id = runs.create_run(ws, "web" if live else "replay", guard.visitor_today(request))

    resp = StreamingResponse(
        _sse(demo_events(ws, run_id, live, RECORDED_NOTICE if body.recorded else BUDGET_NOTICE)), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Run-Id": run_id},
    )
    guard.set_demo_cookie(resp, ws)  # a Response built here doesn't inherit the dependency's cookies
    if fresh_human:
        guard.set_human(resp, ws)
    return resp


# ---- runs, proposals, trace ---------------------------------------------------------------


def _readable_run(run_id: str, ws: str) -> None:
    """Your own runs, plus the shared Slack sandbox: its cards link here, and its data is fake."""
    r = db.fetchone("SELECT w.id, w.kind FROM runs r JOIN workspaces w ON w.id = r.workspace_id WHERE r.id=%s", (run_id,))
    if r is None or not (r["id"] == ws or r["kind"] == "slack_demo"):
        raise HTTPException(404, "Run not found.")


def _own_proposal(pid: str, ws: str) -> dict[str, Any]:
    p = db.fetchone("SELECT * FROM proposals WHERE id=%s", (pid,))
    if p is None or p["workspace_id"] != ws:
        raise HTTPException(404, "Draft not found.")
    return p


def proposal_view(p: dict[str, Any]) -> dict[str, Any]:
    edits = db.fetchall(
        "SELECT version, body_before, body_after, actor, created_at FROM proposal_edits WHERE proposal_id=%s ORDER BY version",
        (p["id"],),
    )
    d = db.fetchone("SELECT decision, actor, source, reason, created_at FROM decisions WHERE proposal_id=%s", (p["id"],))
    o = db.fetchone(
        "SELECT idempotency_key, state, attempts, skipped_retries, sent_at, message_id FROM outbox WHERE proposal_id=%s "
        "ORDER BY created_at DESC LIMIT 1",
        (p["id"],),
    )
    return _json({**p, "edits": edits, "decision": d, "outbox": o})


@app.get("/api/runs/{run_id}")
def get_run(run_id: str, ws: str = Depends(guard.demo_workspace)) -> Any:
    _readable_run(run_id, ws)
    props = db.fetchall("SELECT * FROM proposals WHERE run_id=%s ORDER BY created_at", (run_id,))
    return _json({"summary": runs.summary(run_id), "proposals": [proposal_view(p) for p in props]})


@app.get("/api/runs/{run_id}/trace")
def get_trace(run_id: str, ws: str = Depends(guard.demo_workspace)) -> Any:
    _readable_run(run_id, ws)
    audit = db.fetchall(
        "SELECT actor, action, proposal_id, detail, created_at FROM audit_log WHERE run_id=%s ORDER BY id", (run_id,)
    )
    return _json({"summary": runs.summary(run_id), "events": trace_events(run_id), "audit": audit})


@app.get("/api/demo/runs")
def list_runs(ws: str = Depends(guard.demo_workspace)) -> Any:
    rows = db.fetchall("SELECT id FROM runs WHERE workspace_id=%s ORDER BY started_at DESC LIMIT 20", (ws,))
    return _json([runs.summary(r["id"]) for r in rows])


@app.get("/api/demo/approvals")
def approvals(ws: str = Depends(guard.demo_workspace)) -> Any:
    props = db.fetchall(
        "SELECT * FROM proposals WHERE workspace_id=%s ORDER BY created_at DESC LIMIT 50", (ws,)
    )
    if any(p["status"] == "approved" for p in props):
        sweeper.sweep_quietly(ws)
    return _json([proposal_view(p) for p in props])


class EditRequest(BaseModel):
    body: str = Field(max_length=4000)
    version: int  # the version on screen; a newer one means someone else changed it


class DecisionRequest(BaseModel):
    decision: str
    version: int  # required: a person can only decide on the text they were shown
    reason: str | None = Field(default=None, max_length=500)
    body: str | None = Field(default=None, max_length=4000)
    simulate_crash: bool = False


DEMO_ACTOR = "Demo visitor"


@app.post("/api/proposals/{pid}/edit")
def edit_proposal(pid: str, body: EditRequest, ws: str = Depends(guard.demo_workspace)) -> Any:
    _own_proposal(pid, ws)
    runs.edit(pid, body.body, DEMO_ACTOR, body.version)
    return proposal_view(db.fetchone("SELECT * FROM proposals WHERE id=%s", (pid,)))  # type: ignore[arg-type]


@app.post("/api/proposals/{pid}/decision")
def decide(pid: str, body: DecisionRequest, ws: str = Depends(guard.demo_workspace)) -> Any:
    _own_proposal(pid, ws)
    crash = body.simulate_crash and body.decision == "approve"
    if crash:
        outbox.arm_crash(pid)
    try:
        runs.decide(pid, body.decision, DEMO_ACTOR, "web", reason=body.reason, body=body.body, version=body.version)
    except runs.DecisionError:
        if crash:
            outbox.disarm_crash(pid)
        raise
    return proposal_view(db.fetchone("SELECT * FROM proposals WHERE id=%s", (pid,)))  # type: ignore[arg-type]


# ---- outbox -----------------------------------------------------------------------------------


@app.get("/api/demo/outbox")
def demo_outbox(ws: str = Depends(guard.demo_workspace)) -> Any:
    from opsagent.connectors.mail import duplicates

    items = outbox.outbox_for(ws)
    if any(o["state"] in ("queued", "sending") for o in items):
        sweeper.sweep_quietly(ws)
    return _json({"items": items, "duplicates": duplicates(ws)})


@app.post("/api/outbox/{key}/retry")
def retry_send(key: str, ws: str = Depends(guard.demo_workspace)) -> Any:
    row = db.fetchone("SELECT workspace_id, state FROM outbox WHERE idempotency_key=%s", (key,))
    if row is None or row["workspace_id"] != ws:
        raise HTTPException(404, "Not found.")
    if row["state"] == "failed":
        outbox.requeue_failed(key, DEMO_ACTOR)
    try:
        return outbox.process(key, actor=DEMO_ACTOR).as_dict()
    except outbox.SimulatedCrash:
        from opsagent import queue

        queue.publish_retry(key, 4, "crash")
        return {"status": "crashed", "message": "The worker crashed mid-send. It will recover by itself."}


# ---- worker (called by QStash) ---------------------------------------------------------------


@app.post("/api/worker/send")
async def worker_send(request: Request) -> Response:
    raw = (await request.body()).decode()
    _verify_qstash(request, raw)
    key = json.loads(raw)["key"]
    from starlette.concurrency import run_in_threadpool

    try:
        res = await run_in_threadpool(outbox.process, key, "worker")
    except outbox.SimulatedCrash:
        return JSONResponse({"status": "crashed"}, status_code=500)  # QStash will retry
    # "retry_later" already queued its own delayed delivery; only a busy lock needs QStash's quick retry.
    return JSONResponse(res.as_dict(), status_code=503 if res.status == "in_progress" else 200)


def _verify_qstash(request: Request, raw: str) -> None:
    s = get_settings()
    if not s.qstash_current_signing_key:
        if s.is_prod:
            raise HTTPException(500, "QStash signing keys not configured")
        return
    from opsagent import queue

    try:
        queue.verify_signature(request.headers.get("upstash-signature", ""), raw)
    except Exception:
        raise HTTPException(401, "Invalid QStash signature") from None


# ---- cron ------------------------------------------------------------------------------------


@app.post("/api/cron/nightly-reset")
@app.get("/api/cron/nightly-reset")
def nightly_reset(request: Request) -> dict[str, Any]:
    guard.require_cron(request)
    # A day without a run, not a day since creation: someone may be using an older sandbox right now.
    old = db.fetchall(
        "SELECT w.id FROM workspaces w WHERE w.kind='demo' AND w.created_at < now() - interval '24 hours' "
        "AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.workspace_id = w.id AND r.started_at > now() - interval '24 hours')"
    )
    for w in old:
        workspace.reset(w["id"])
    return {"deleted_workspaces": len(old), "deleted_checkpoints": workspace.delete_orphan_checkpoints(),
            "sweep": sweeper.sweep()}


@app.post("/api/cron/sweep")
async def cron_sweep(request: Request) -> Any:
    """Called every few minutes by a QStash schedule (signed), or by hand with the cron secret."""
    from starlette.concurrency import run_in_threadpool

    raw = (await request.body()).decode()
    if request.headers.get("upstash-signature"):
        _verify_qstash(request, raw)
    else:
        guard.require_cron(request)
    return await run_in_threadpool(sweeper.sweep)


from opsagent.api import admin, slack_routes  # noqa: E402 - they use the helpers above

app.include_router(slack_routes.router)
app.include_router(admin.router)
