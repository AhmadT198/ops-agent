"""Public-demo protections: signed anonymous sessions, Turnstile, per-IP limits, daily budget."""

from __future__ import annotations

from datetime import date

import httpx
from fastapi import HTTPException, Request, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer

from opsagent import kv, workspace
from opsagent.config import get_settings

DEMO_COOKIE = "ops_demo"
LEAD_COOKIE = "ops_lead"
HUMAN_COOKIE = "ops_human"
DEMO_MAX_AGE = 7 * 86_400
HUMAN_MAX_AGE = 3_600  # one passed Turnstile check covers an hour of runs


def _signer(salt: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().session_secret, salt=salt)


def demo_workspace(request: Request, response: Response) -> str:
    """Each visitor gets a private sandbox workspace tied to a signed cookie."""
    raw = request.cookies.get(DEMO_COOKIE)
    ws_id = None
    if raw:
        try:
            ws_id = _signer("demo").loads(raw, max_age=DEMO_MAX_AGE)
        except BadSignature:
            ws_id = None
    if not ws_id:
        ws_id = workspace.new_id("demo")
    workspace.ensure_fixture_workspace(ws_id, kind="demo")
    response.set_cookie(
        DEMO_COOKIE, _signer("demo").dumps(ws_id), max_age=DEMO_MAX_AGE, httponly=True,
        samesite="lax", secure=get_settings().is_prod, path="/",
    )
    return ws_id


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
    fwd = request.headers.get("x-forwarded-for", "")
    return (fwd.split(",")[0].strip() or (request.client.host if request.client else "unknown"))[:64]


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


RUN_COST_ESTIMATE = 5  # LLM requests per demo run, roughly


def budget_left() -> bool:
    used = int(kv.redis().get(kv.k("budget", date.today().isoformat())) or 0)
    return used + RUN_COST_ESTIMATE <= get_settings().daily_llm_request_budget


def spend_budget(requests: int) -> None:
    key = kv.k("budget", date.today().isoformat())
    kv.redis().incrby(key, requests)
    kv.redis().expire(key, 2 * 86_400)
