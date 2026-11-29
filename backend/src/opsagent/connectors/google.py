"""Google OAuth tokens for the ops lead (one real workspace, single-tenant)."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
from cryptography.fernet import Fernet

from opsagent import db
from opsagent.config import get_settings

# Drafts and sending. gmail.send alone can't save the draft that makes a retry safe.
COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
SCOPES = [
    "openid",
    "email",
    "https://www.googleapis.com/auth/gmail.readonly",
    COMPOSE,
    "https://www.googleapis.com/auth/spreadsheets.readonly",
]
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"


def _fernet() -> Fernet:
    key = get_settings().fernet_key
    if not key:
        raise RuntimeError("FERNET_KEY is not set")
    return Fernet(key.encode())


def save_tokens(workspace_id: str, tokens: dict[str, Any]) -> None:
    db.execute("UPDATE workspaces SET tokens_enc=%s WHERE id=%s",
               (_fernet().encrypt(json.dumps(tokens).encode()).decode(), workspace_id))


def load_tokens(ws: dict[str, Any]) -> dict[str, Any]:
    if not ws.get("tokens_enc"):
        raise RuntimeError("Gmail/Sheets not connected for this workspace")
    return json.loads(_fernet().decrypt(ws["tokens_enc"].encode()))


def has_scope(ws: dict[str, Any], scope: str) -> bool:
    try:
        return scope in load_tokens(ws).get("scope", "").split()
    except Exception:  # noqa: BLE001 - not connected, or the key changed: either way, not usable
        return False


def require_scope(ws: dict[str, Any], scope: str) -> None:
    if not has_scope(ws, scope):
        raise RuntimeError("Gmail needs a new permission (managing drafts): reconnect Gmail in /admin")


def auth_url(redirect_uri: str, state: str) -> str:
    s = get_settings()
    q = httpx.QueryParams({
        "client_id": s.google_oauth_client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent", "state": state,
        "include_granted_scopes": "true",
    })
    return f"{AUTH_URL}?{q}"


def exchange_code(code: str, redirect_uri: str) -> dict[str, Any]:
    s = get_settings()
    r = httpx.post(TOKEN_URL, data={
        "code": code, "client_id": s.google_oauth_client_id, "client_secret": s.google_oauth_client_secret,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code",
    }, timeout=20)
    r.raise_for_status()
    tok = r.json()
    tok["expires_at"] = time.time() + int(tok.get("expires_in", 3600)) - 60
    return tok


def userinfo(access_token: str) -> dict[str, Any]:
    r = httpx.get("https://openidconnect.googleapis.com/v1/userinfo",
                  headers={"Authorization": f"Bearer {access_token}"}, timeout=15)
    r.raise_for_status()
    return r.json()


def access_token(ws: dict[str, Any]) -> str:
    """A valid access token, refreshing (and persisting) it when needed."""
    tok = load_tokens(ws)
    if tok.get("access_token") and tok.get("expires_at", 0) > time.time():
        return tok["access_token"]
    s = get_settings()
    r = httpx.post(TOKEN_URL, data={
        "client_id": s.google_oauth_client_id, "client_secret": s.google_oauth_client_secret,
        "refresh_token": tok["refresh_token"], "grant_type": "refresh_token",
    }, timeout=20)
    if r.status_code == 400 and "invalid_grant" in r.text:
        raise RuntimeError("Google access expired: reconnect Gmail in /admin (Testing-mode tokens last 7 days)")
    r.raise_for_status()
    new = r.json()
    tok.update(access_token=new["access_token"], expires_at=time.time() + int(new.get("expires_in", 3600)) - 60)
    save_tokens(ws["id"], tok)
    return tok["access_token"]


def client(ws: dict[str, Any]) -> httpx.Client:
    return httpx.Client(headers={"Authorization": f"Bearer {access_token(ws)}"}, 
                        # short enough that an attempt is over well before GmailMail.SEARCH_SETTLE_S
                        timeout=httpx.Timeout(20, connect=5))
