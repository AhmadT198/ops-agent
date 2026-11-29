"""Public-demo protections: signed anonymous sessions, Turnstile, per-IP limits, daily budget."""

from __future__ import annotations

import hmac
import logging
import os
from datetime import date

import httpx
from fastapi import HTTPException, Request, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer

from opsagent import db, kv, workspace
from opsagent.config import get_settings

log = logging.getLogger(__name__)

DEMO_COOKIE = "ops_demo"
LEAD_COOKIE = "ops_lead"
HUMAN_COOKIE = "ops_human"
DEMO_MAX_AGE = 7 * 86_400
NEW_SANDBOXES_PER_IP_PER_HOUR = 60  # far above a person; stops a script filling the database
HUMAN_MAX_AGE = 3_600  # one passed Turnstile check covers an hour of runs


def _signer(salt: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().signing_secret, salt=salt)


def demo_workspace(request: Request, response: Response) -> str:
    """Each visitor gets a private sandbox workspace tied to a signed cookie."""
    raw = request.cookies.get(DEMO_COOKIE)
    ws_id = None
    if raw:
        try:
            ws_id = _signer("demo").loads(raw, max_age=DEMO_MAX_AGE)
        except BadSignature:
            ws_id = None
    ws = workspace.get(ws_id) if ws_id else None
    if ws and ws["kind"] != "demo":  # a visitor's cookie only ever opens a demo sandbox
        ws_id = ws = None
    if ws is None:
        _limit_new_sandboxes(request)
        ws_id = ws_id or workspace.new_id("demo")
        workspace.ensure_fixture_workspace(ws_id, kind="demo")
    set_demo_cookie(response, ws_id)  # type: ignore[arg-type]
    return ws_id  # type: ignore[return-value]


def visitor_today(request: Request) -> date:
    """Today where the visitor is. The browser says which timezone that is; anything odd means UTC."""
    tz = request.headers.get("x-timezone", "")
    return workspace.today(tz if workspace.valid_timezone(tz) else "UTC")


def set_demo_cookie(response: Response, ws_id: str) -> None:
    response.set_cookie(
        DEMO_COOKIE, _signer("demo").dumps(ws_id), max_age=DEMO_MAX_AGE, httponly=True,
        samesite="lax", secure=get_settings().is_prod, path="/",
    )


def _limit_new_sandboxes(request: Request) -> None:
    try:
        n = kv.incr_window(f"ws:{client_ip(request)}", 3600)
    except Exception:  # noqa: BLE001 - the limiter being down must not take the demo down
        return
    if n > NEW_SANDBOXES_PER_IP_PER_HOUR:
        raise HTTPException(429, "Too many new sandboxes from your network. Try again a little later.")


def require_cron(request: Request) -> None:
    """Scheduled jobs delete data, so with no secret configured they are closed, not open."""
    secret = get_settings().cron_secret
    if not secret:
        raise HTTPException(503, "CRON_SECRET is not configured")
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {secret}".encode()):
        raise HTTPException(401)


def set_lead_session(response: Response, email: str) -> None:
    response.set_cookie(
        LEAD_COOKIE, _signer("lead").dumps(email), max_age=86_400, httponly=True,
        samesite="lax", secure=get_settings().is_prod, path="/",
    )


def lead_email(request: Request) -> str:
    raw = request.cookies.get(LEAD_COOKIE)
    try:
        email = _signer("lead").loads(raw or "", max_age=86_400)
    except BadSignature:
        raise HTTPException(401, "Sign in as the ops lead first.") from None
    if email.lower() not in get_settings().ops_leads:
        raise HTTPException(403, "Not an ops lead.")
    return email


def client_ip(request: Request) -> str:
    """The caller's address. X-Forwarded-For only counts where a platform we run on sets it: anyone
    can send the header, and a made-up address would get around the per-visitor limits."""
    fwd = [x.strip() for x in request.headers.get("x-forwarded-for", "").split(",") if x.strip()]
    ip = ""
    if fwd and os.environ.get("VERCEL"):  # Vercel overwrites the header
        ip = fwd[0]
    elif fwd and os.environ.get("K_SERVICE"):  # Cloud Run appends to it
        ip = fwd[-1]
    return (ip or (request.client.host if request.client else "unknown"))[:64]


def passed_human_check(request: Request, ws: str) -> bool:
    try:
        return _signer("human").loads(request.cookies.get(HUMAN_COOKIE) or "", max_age=HUMAN_MAX_AGE) == ws
    except BadSignature:
        return False


def set_human(response: Response, ws: str) -> None:
    response.set_cookie(
        HUMAN_COOKIE, _signer("human").dumps(ws), max_age=HUMAN_MAX_AGE, httponly=True,
        samesite="lax", secure=get_settings().is_prod, path="/",
    )


def require_human(token: str | None, request: Request, ws: str, ip: str) -> bool:
    """Turnstile tokens are single-use, so a passed check is remembered for an hour.

    Returns True when the check was just passed and the cookie should be set."""
    if not get_settings().turnstile_secret_key or passed_human_check(request, ws):
        return False
    verify_turnstile(token, ip)
    return True


def verify_turnstile(token: str | None, ip: str) -> None:
    secret = get_settings().turnstile_secret_key
    if not secret:  # local dev
        return
    if not token:
        raise HTTPException(400, "Please complete the human check.")
    r = httpx.post(
        "https://challenges.cloudflare.com/turnstile/v0/siteverify",
        data={"secret": secret, "response": token, "remoteip": ip},
        timeout=10,
    )
    if not r.json().get("success"):
        raise HTTPException(400, "Human check failed, please try again.")


def check_run_limit(ip: str) -> None:
    limit = get_settings().demo_runs_per_ip_per_hour
    if kv.incr_window(f"runs:{ip}", 3600) > limit:
        raise HTTPException(429, f"That's {limit} runs this hour from your network. Try again a little later.")


def check_recorded_limit() -> None:
    """Recorded runs need no bot check: they cost no AI requests. They still write rows and can queue
    sends, so together they get a daily ceiling that no number of addresses gets around."""
    if kv.incr_window("recorded", 86_400) > get_settings().demo_recorded_runs_per_day:
        raise HTTPException(429, "Today's recorded runs are used up. The video shows the same run from start to finish.")


RUN_COST_ESTIMATE = 5  # LLM requests per demo run, roughly


def _budget_key() -> str:
    return kv.k("budget", date.today().isoformat())


def budget_left() -> bool:
    try:
        used = int(kv.redis().get(_budget_key()) or 0)
    except Exception:  # noqa: BLE001 - can't tell, so don't promise a live run
        return False
    return used + RUN_COST_ESTIMATE <= get_settings().daily_llm_request_budget


def reserve_budget() -> bool:
    """Take a run's worth of requests out of today's budget before starting, in one atomic step, so
    runs starting together can't all see the same room left. Settle the difference afterwards."""
    try:
        used = kv.redis().incrby(_budget_key(), RUN_COST_ESTIMATE)
        kv.redis().expire(_budget_key(), 2 * 86_400)
    except Exception:  # noqa: BLE001
        return False
    if used > get_settings().daily_llm_request_budget:
        settle_budget(0)
        return False
    return True


def settle_budget(actual: int) -> None:
    try:
        kv.redis().incrby(_budget_key(), actual - RUN_COST_ESTIMATE)
    except Exception:  # noqa: BLE001
        log.exception("could not settle the LLM budget")


def settle_run(run_id: str) -> None:
    """Replace the reservation with what the run really used (kept as is if the run is gone)."""
    r = db.fetchone("SELECT llm_calls FROM runs WHERE id=%s", (run_id,))
    if r:
        settle_budget(int(r["llm_calls"]))
