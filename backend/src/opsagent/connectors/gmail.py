"""Gmail: read recent threads, and send approved emails exactly once.

Exactly-once on Gmail: every message carries a deterministic Message-ID and an
X-Ops-Idempotency-Key header. After a crash, `find()` asks Gmail whether that message
is already in Sent: first by rfc822msgid, then (if Gmail rewrote the Message-ID) by
recipient + subject + time window, verifying our header on each candidate.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from email.message import EmailMessage as MimeMessage
from email.utils import formatdate, parseaddr
from typing import Any

import httpx

from opsagent.connectors import google
from opsagent.connectors.mail import OutgoingMessage
from opsagent.models import EmailMessage, EmailThread

API = "https://gmail.googleapis.com/gmail/v1/users/me"


def _b64url_decode(s: str) -> str:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode("utf-8", errors="replace")


def _plain_text(payload: dict[str, Any]) -> str:
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        return _b64url_decode(payload["body"]["data"])
    for part in payload.get("parts", []) or []:
        t = _plain_text(part)
        if t:
            return t
    return ""


def _strip_quoted(text: str) -> str:
    keep = []
    for line in text.splitlines():
        if line.startswith(">") or (line.startswith("On ") and line.rstrip().endswith("wrote:")):
            break
        keep.append(line)
    return "\n".join(keep).strip()


def contacts_query(emails: list[str], days: int = 14) -> str | None:
    """Gmail search for recent threads with the people on the contacts list, and nobody else.

    The agent must never read the rest of the inbox: unrelated mail would go to the model and
    into the trace. With no contacts there is nothing to read."""
    addrs = sorted({e.strip().lower() for e in emails if e and "@" in e and " " not in e.strip()})
    if not addrs:
        return None
    who = " ".join(f"from:{a} to:{a} cc:{a}" for a in addrs)
    return f"newer_than:{days}d {{{who}}} -in:chats"


def recent_threads(ws: dict[str, Any], emails: list[str], days: int = 14, limit: int = 12) -> list[EmailThread]:
    q = contacts_query(emails, days)
    if q is None:
        return []
    with google.client(ws) as c:
        r = c.get(f"{API}/threads", params={"q": q, "maxResults": limit})
        r.raise_for_status()  # a disabled API or missing scope must fail loudly, not look like "no mail"
        ids = r.json().get("threads", [])
        out = []
        for t in ids:
            tr = c.get(f"{API}/threads/{t['id']}", params={"format": "full"})
            tr.raise_for_status()
            th = tr.json()
            msgs = []
            subject = ""
            for m in th.get("messages", []):
                h = {x["name"].lower(): x["value"] for x in m["payload"].get("headers", [])}
                subject = subject or h.get("subject", "")
                name, addr = parseaddr(h.get("from", ""))
                msgs.append(EmailMessage(
                    sender=name or addr, sender_email=addr.lower(),
                    to=[parseaddr(x)[1].lower() for x in h.get("to", "").split(",") if x.strip()],
                    sent_at=datetime.fromtimestamp(int(m.get("internalDate", 0)) / 1000, tz=UTC),
                    body=_strip_quoted(_plain_text(m["payload"]))[:1500],
                ))
            if msgs:
                out.append(EmailThread(id=th["id"], subject=subject, messages=msgs[-4:]))
        return out


class GmailMail:
    # find() relies on Gmail search, which can lag behind a send; the outbox waits this long after an
    # attempt before treating "not found" as "not sent" (see outbox.service).
    SEARCH_SETTLE_S = 120

    def __init__(self, ws: dict[str, Any]) -> None:
        self.ws = ws

    def _mime(self, msg: OutgoingMessage) -> str:
        m = MimeMessage()
        m["To"] = msg.to_email or ""
        m["Subject"] = msg.subject
        m["Date"] = formatdate(localtime=False)
        m["Message-ID"] = msg.message_id
        m["X-Ops-Idempotency-Key"] = msg.idempotency_key
        m.set_content(msg.body)
        return base64.urlsafe_b64encode(m.as_bytes()).decode()

    def deliver(self, msg: OutgoingMessage) -> str:
        with google.client(self.ws) as c:
            r = c.post(f"{API}/messages/send", json={"raw": self._mime(msg)})
            r.raise_for_status()
            return "gmail:" + r.json()["id"]

    def find(self, msg: OutgoingMessage) -> str | None:
        """Was this message already sent? Errors raise: "couldn't check" must never read as "not sent",
        or a retry after a crash would send a duplicate."""

        def get(c: httpx.Client, path: str, params: dict[str, Any]) -> dict[str, Any]:
            r = c.get(f"{API}{path}", params=params)
            r.raise_for_status()
            return r.json()

        with google.client(self.ws) as c:
            mid = msg.message_id.strip("<>")
            hits = get(c, "/messages", {"q": f"in:sent rfc822msgid:{mid}"}).get("messages", [])
            if hits:
                return "gmail:" + hits[0]["id"]
            # Fallback: Gmail may replace Message-ID. Search a narrow window and check our header.
            after = ""
            if isinstance(msg.started_at, datetime):
                after = f" after:{int(msg.started_at.timestamp()) - 120}"
            q = f'in:sent to:{msg.to_email} subject:"{msg.subject[:60]}"{after}'
            for h in get(c, "/messages", {"q": q, "maxResults": 10}).get("messages", []):
                meta = get(c, f"/messages/{h['id']}", {"format": "metadata", "metadataHeaders": "X-Ops-Idempotency-Key"})
                hdrs = {x["name"].lower(): x["value"] for x in meta.get("payload", {}).get("headers", [])}
                if hdrs.get("x-ops-idempotency-key") == msg.idempotency_key:
                    return "gmail:" + h["id"]
        return None
