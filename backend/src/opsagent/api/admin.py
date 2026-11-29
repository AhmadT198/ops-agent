"""Ops-lead admin: Google sign-in, connect Gmail + Sheets, settings, schedule, run now.

Single-tenant by design: one real workspace (`REAL_WS`) for the agency.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel, ConfigDict, Field

from opsagent import db, runs, workspace
from opsagent.config import get_settings
from opsagent.connectors import google, sheets
from opsagent.security import guard

log = logging.getLogger(__name__)

router = APIRouter()
REAL_WS = "real_main"
STATE_COOKIE = "ops_oauth"


def _redirect_uri() -> str:
    return f"{get_settings().web_origin}/api/auth/google/callback"


def _state_signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().signing_secret, salt="oauth-state")


def ensure_real_ws() -> dict[str, Any]:
    db.execute(
        "INSERT INTO workspaces (id, kind, name, settings) VALUES (%s,'real','Agency',%s) ON CONFLICT DO NOTHING",
        (REAL_WS, db.jsonb({"agency_name": "", "sender_name": ""})),
    )
    return db.fetchone("SELECT * FROM workspaces WHERE id=%s", (REAL_WS,))  # type: ignore[return-value]


@router.get("/api/auth/google/start")
def google_start() -> RedirectResponse:
    if not get_settings().google_oauth_client_id:
        raise HTTPException(503, "Google OAuth is not configured")
    nonce = secrets.token_urlsafe(16)
    resp = RedirectResponse(google.auth_url(_redirect_uri(), _state_signer().dumps(nonce)))
    resp.set_cookie(STATE_COOKIE, nonce, max_age=600, httponly=True, samesite="lax",
                    secure=get_settings().is_prod, path="/api/auth/google")
    return resp


@router.get("/api/auth/google/callback")
def google_callback(request: Request, code: str, state: str) -> RedirectResponse:
    try:
        nonce = _state_signer().loads(state, max_age=600)
        # The sign-in must finish in the browser that started it, or a lead could be tricked into
        # completing someone else's and connecting the wrong mailbox.
        if not secrets.compare_digest(str(nonce), request.cookies.get(STATE_COOKIE, "")):
            raise BadSignature("state was issued to another browser")
    except BadSignature:
        raise HTTPException(400, "Sign-in expired, please try again.") from None
    tok = google.exchange_code(code, _redirect_uri())
    email = google.userinfo(tok["access_token"]).get("email", "").lower()
    if email not in get_settings().ops_leads:
        raise HTTPException(403, "This Google account is not an ops lead for this deployment.")
    ws = ensure_real_ws()
    if tok.get("refresh_token"):
        google.save_tokens(ws["id"], tok)
    db.execute(
        "INSERT INTO people (workspace_id, name, email, role) VALUES (%s,%s,%s,'ops_lead') "
        "ON CONFLICT (workspace_id, name) DO UPDATE SET email=EXCLUDED.email, role='ops_lead'",
        (ws["id"], email.split("@")[0].replace(".", " ").title(), email),
    )
    resp = RedirectResponse(f"{get_settings().web_origin}/admin", status_code=303)
    resp.delete_cookie(STATE_COOKIE, path="/api/auth/google")
    guard.set_lead_session(resp, email)
    return resp


class PersonIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(max_length=120)
    email: str | None = Field(default=None, max_length=200)
    role: str = Field(default="team", pattern="^(team|client|freelancer|ops_lead)$")
    slack_user_id: str | None = Field(default=None, max_length=40)


class SettingsIn(BaseModel):
    sheet: str | None = None
    agency_name: str | None = Field(default=None, max_length=120)
    sender_name: str | None = Field(default=None, max_length=120)
    schedule_cron: str | None = Field(default=None, max_length=60)  # e.g. "0 8 * * 1-5", in the workspace's timezone
    timezone: str | None = Field(default=None, max_length=64)  # IANA, e.g. "Europe/Berlin"
    slack_channel: str | None = Field(default=None, max_length=40)
    people: list[PersonIn] | None = None


@router.get("/api/admin/workspace")
def get_ws(email: str = Depends(guard.lead_email)) -> Any:
    ws = ensure_real_ws()
    people = db.fetchall("SELECT name, email, role, slack_user_id FROM people WHERE workspace_id=%s ORDER BY name", (ws["id"],))
    pending = db.fetchall(
        "SELECT p.* FROM proposals p JOIN runs r ON r.id = p.run_id WHERE p.workspace_id=%s AND p.status='pending' "
        "AND r.status = 'awaiting_approval' ORDER BY p.created_at DESC LIMIT 50", (ws["id"],)
    )
    from opsagent import sweeper
    from opsagent.api.app import proposal_view
    from opsagent.outbox import service as outbox

    mail = outbox.outbox_for(ws["id"])
    unsent = [o for o in mail if o["state"] != "sent"]
    sent = sorted((o for o in mail if o["state"] == "sent"), key=lambda o: o["sent_at"] or o["created_at"], reverse=True)[:5]
    if unsent:
        sweeper.sweep_quietly(ws["id"])

    return json.loads(json.dumps({
        "you": email, "gmail_connected": bool(ws["tokens_enc"]) and google.has_scope(ws, google.COMPOSE),
        "gmail_reconnect": bool(ws["tokens_enc"]) and not google.has_scope(ws, google.COMPOSE), "sheet_id": ws["sheet_id"],
        "schedule_cron": ws["schedule_cron"], "slack_channel": ws["slack_channel"], "settings": ws["settings"],
        "people": people, "pending": [proposal_view(p) for p in pending], "unsent": unsent, "sent": sent,
    }, default=str))


@router.post("/api/admin/workspace")
def save_ws(body: SettingsIn, email: str = Depends(guard.lead_email)) -> Any:
    ws = ensure_real_ws()
    st = dict(ws["settings"] or {})
    if body.agency_name is not None:
        st["agency_name"] = body.agency_name
    if body.sender_name is not None:
        st["sender_name"] = body.sender_name
    if body.timezone is not None:
        tz = body.timezone.strip() or "UTC"
        if not workspace.valid_timezone(tz):
            raise HTTPException(400, f"{tz!r} isn't a timezone. Use a name such as Europe/Berlin. Nothing was saved.")
        st["timezone"] = tz
    sheet_id = sheets.sheet_id_from_url(body.sheet) if body.sheet else ws["sheet_id"]
    db.execute("UPDATE workspaces SET sheet_id=%s, settings=%s, slack_channel=COALESCE(%s, slack_channel) WHERE id=%s",
               (sheet_id, db.jsonb(st), body.slack_channel, ws["id"]))
    if body.people is not None:
        with db.tx() as c:
            c.execute("DELETE FROM people WHERE workspace_id=%s AND role <> 'ops_lead'", (ws["id"],))
            for p in body.people:
                if not p.name:
                    continue  # an empty row in the form
                c.execute(
                    "INSERT INTO people (workspace_id, name, email, role, slack_user_id) VALUES (%s,%s,%s,%s,%s) "
                    "ON CONFLICT (workspace_id, name) DO UPDATE SET email=EXCLUDED.email, role=EXCLUDED.role, "
                    "slack_user_id=EXCLUDED.slack_user_id",
                    (ws["id"], p.name, p.email, p.role, p.slack_user_id),
                )
    cron = ws["schedule_cron"] or "" if body.schedule_cron is None else body.schedule_cron.strip()
    _set_schedule(ws, cron, st.get("timezone", "UTC"))
    db.execute("INSERT INTO audit_log (workspace_id, actor, action, detail) VALUES (%s,%s,'settings_updated',%s)",
               (ws["id"], email, db.jsonb(body.model_dump(exclude={"people"}))))
    return get_ws(email)


def _set_schedule(ws: dict[str, Any], cron: str, tz: str) -> None:
    """Create the new schedule first and delete the old one last, so a failure in between never
    leaves the agency with no daily run."""
    from qstash import QStash

    if (ws["schedule_cron"] or "") == cron and (not cron or (ws["settings"] or {}).get("schedule_tz", "UTC") == tz):
        return
    if cron.upper().startswith(("CRON_TZ", "TZ")):
        raise HTTPException(400, "Set the timezone in its own field. The other settings were saved.")
    s = get_settings()
    client = QStash(s.qstash_token, base_url=s.qstash_url)
    old_id = (ws["settings"] or {}).get("qstash_schedule_id")
    new_id = None
    if cron:
        try:
            new_id = client.schedule.create_json(
                destination=f"{s.public_base_url}/api/scheduled/run", cron=cron if tz == "UTC" else f"CRON_TZ={tz} {cron}", body={"workspace_id": ws["id"]}, retries=1,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("could not create schedule %r: %s", cron, e)
            raise HTTPException(400, "The schedule wasn't saved. Use cron format, such as 0 8 * * 1-5. "
                                     "The earlier schedule is still active; the other settings were saved.") from None
    # merge into what is stored now: the settings may have been saved earlier in this same request
    db.execute("UPDATE workspaces SET schedule_cron=%s, settings = settings || %s WHERE id=%s",
               (cron or None, db.jsonb({"qstash_schedule_id": new_id, "schedule_tz": tz}), ws["id"]))
    if old_id:
        try:
            client.schedule.delete(old_id)
        except Exception:  # noqa: BLE001 - already gone, or it can be removed in the QStash console
            log.warning("could not delete schedule %s", old_id)


def _execute(run_id: str) -> dict[str, Any]:
    s = runs.execute_run(run_id, deadline=time.time() + runs.BACKGROUND_BUDGET_S)
    r = db.fetchone("SELECT error FROM runs WHERE id=%s", (run_id,))
    return {**s, "error": r["error"] if r else None}


@router.post("/api/admin/runs")
def admin_run(email: str = Depends(guard.lead_email)) -> Any:
    ws = ensure_real_ws()
    run_id = runs.create_run(ws["id"], "web")
    return _execute(run_id)


class LeadDecision(BaseModel):
    decision: str
    version: int
    reason: str | None = Field(default=None, max_length=500)
    body: str | None = Field(default=None, max_length=4000)


@router.post("/api/admin/proposals/{pid}/decision")
def admin_decide(pid: str, body: LeadDecision, email: str = Depends(guard.lead_email)) -> Any:
    p = db.fetchone("SELECT workspace_id FROM proposals WHERE id=%s", (pid,))
    if p is None or p["workspace_id"] != REAL_WS:
        raise HTTPException(404)
    runs.decide(pid, body.decision, email, "web", reason=body.reason, body=body.body, version=body.version)
    return {"ok": True}


@router.post("/api/admin/outbox/{key}/retry")
def admin_retry_failed(key: str, email: str = Depends(guard.lead_email)) -> Any:
    from opsagent.outbox import service as outbox

    o = db.fetchone("SELECT workspace_id FROM outbox WHERE idempotency_key=%s", (key,))
    if o is None or o["workspace_id"] != REAL_WS:
        raise HTTPException(404)
    try:
        if not outbox.retry_stuck(key, email):
            raise HTTPException(409, "This email was already sent.")
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - the row is ready; only the queue was unreachable
        log.exception("retry of %s could not be queued", key)
        return {"ok": True, "message": "The queue is unreachable right now. The send will be retried automatically."}
    return {"ok": True, "message": "Retrying. It checks for an earlier delivery before sending again."}


@router.post("/api/scheduled/run")
async def scheduled_run(request: Request) -> Any:
    """Daily run, triggered by the QStash schedule the ops lead set."""
    from starlette.concurrency import run_in_threadpool

    from opsagent.api.app import _verify_qstash

    raw = (await request.body()).decode()
    _verify_qstash(request, raw)
    ws_id = json.loads(raw or "{}").get("workspace_id", REAL_WS)
    try:
        run_id = runs.create_run(ws_id, "schedule", run_id=runs.run_id_for_job(request.headers.get("upstash-message-id")))
    except runs.AlreadyStarted:
        return {"ok": True, "already_started": True}
    summary = await run_in_threadpool(_execute, run_id)
    ws = db.fetchone("SELECT slack_channel FROM workspaces WHERE id=%s", (ws_id,))
    if ws and ws["slack_channel"] and get_settings().slack_bot_token and summary["status"] == "failed":
        from opsagent.slack.app import client

        # No cards: their buttons couldn't do anything. But silence would look like "nothing overdue".
        client().chat_postMessage(channel=ws["slack_channel"],
                                  text=":warning: Today's ops run didn't finish, so there are no drafts to review. "
                                       f"Run it again from {get_settings().web_origin}/admin.")
    elif ws and ws["slack_channel"] and get_settings().slack_bot_token:
        from opsagent.slack import blocks
        from opsagent.slack.app import client

        client().chat_postMessage(channel=ws["slack_channel"], text=f"Daily ops run: {summary['drafted']} drafts ready for review.")
        for p in db.fetchall("SELECT * FROM proposals WHERE run_id=%s ORDER BY created_at", (run_id,)):
            r = client().chat_postMessage(channel=ws["slack_channel"], text=p["subject"], blocks=blocks.proposal_card(p))
            db.execute("UPDATE proposals SET slack_channel=%s, slack_ts=%s WHERE id=%s", (ws["slack_channel"], r["ts"], p["id"]))
    return summary
