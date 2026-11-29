"""Slack HTTP endpoints: Bolt events + the QStash jobs they enqueue."""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from opsagent import runs
from opsagent.config import get_settings

router = APIRouter()


@router.post("/api/slack/events")
async def slack_events(request: Request):  # type: ignore[no-untyped-def]
    if not get_settings().slack_bot_token:
        raise HTTPException(503, "Slack is not configured")
    from slack_bolt.adapter.fastapi import SlackRequestHandler

    from opsagent.slack.app import bolt

    return await SlackRequestHandler(bolt()).handle(request)


async def _job_body(request: Request) -> dict:
    raw = (await request.body()).decode()
    from opsagent.api.app import _verify_qstash

    _verify_qstash(request, raw)
    return json.loads(raw)


@router.post("/api/slack/jobs/run")
async def job_run(request: Request) -> dict:
    from opsagent.slack.app import job_run as run

    body = await _job_body(request)
    try:
        s = await run_in_threadpool(run, body["channel"], body["user_id"], request.headers.get("upstash-message-id"))
    except runs.AlreadyStarted:
        return {"ok": True, "already_started": True}
    return {"ok": True, "drafted": s["drafted"]}


@router.post("/api/slack/jobs/decision")
async def job_decision(request: Request) -> dict:
    from opsagent.slack.app import job_decision as decide

    body = await _job_body(request)
    await run_in_threadpool(decide, **body)
    return {"ok": True}
