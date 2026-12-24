"""Gmail: read recent threads, and send approved emails exactly once.

Exactly-once on Gmail: every approved email is first saved as a draft, and the draft's ID is stored
before it is sent. Sending a draft deletes it, so after a crash the draft's existence says whether
the email went out. Every message also carries a deterministic Message-ID and an
X-Ops-Idempotency-Key header, which identify the sent copy.
"""

from __future__ import annotations

import base64
import re
from datetime import UTC, datetime
from email.message import EmailMessage as MimeMessage
from email.utils import formatdate, getaddresses, parseaddr
from html.parser import HTMLParser
from typing import Any

import httpx

from opsagent.connectors import google
from opsagent.connectors.mail import DraftGone, OutgoingMessage
from opsagent.models import EmailMessage, EmailThread

API = "https://gmail.googleapis.com/gmail/v1/users/me"


def _b64url_decode(s: str) -> str:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode("utf-8", errors="replace")


def _plain_text(payload: dict[str, Any]) -> str:
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        return _b64url_decode(payload["body"]["data"])
    for part in payload.get("parts", []) or []:
        t = _plain_text(part)
        if t.strip():
            return t
    return ""


def _html(payload: dict[str, Any]) -> str:
    if payload.get("mimeType") == "text/html" and payload.get("body", {}).get("data"):
        return _b64url_decode(payload["body"]["data"])
    return next((h for part in payload.get("parts", []) or [] if (h := _html(part))), "")


class _Text(HTMLParser):
    """Enough HTML to read an email: drops styles and quoted history, keeps line breaks."""

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.skip: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("style", "script", "head", "title", "blockquote"):
            self.skip.append(tag)
        elif tag in ("br", "p", "div", "tr", "li"):
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.skip and self.skip[-1] == tag:
            self.skip.pop()
        elif tag in ("p", "div", "tr", "li"):
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.out.append(data)


def _body_text(payload: dict[str, Any]) -> str:
    text = _plain_text(payload)
    if not text.strip():  # an HTML-only email must not read as empty
        p = _Text()
        p.feed(_html(payload))
        text = re.sub(r"\n\s*\n+", "\n\n", "".join(p.out))
    return _strip_quoted(text)


# "On Mon, 23 Nov 2026 at 09:30, Demo Customer <customer@x> wrote:", which mail clients often wrap onto two lines
_WROTE = re.compile(r"^>?\s*On [^\n]{4,200}(?:\n[^\n]{0,120})?\bwrote:[ \t]*$", re.MULTILINE)


def _strip_quoted(text: str) -> str:
    keep = []
    text = _WROTE.sub("", text)
    for line in text.splitlines():
        if line.startswith(("-----Original Message", "________________________________")):
            break  # everything below is the earlier email, unmarked
        # Skip the quoted lines rather than stop at them: some people answer underneath.
        if line.lstrip().startswith(">"):
            continue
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
                    to=[a.lower() for _, a in getaddresses([h.get("to", "")]) if a],
                    sent_at=datetime.fromtimestamp(int(m.get("internalDate", 0)) / 1000, tz=UTC),
                    body=_body_text(m["payload"])[:1500],
                ))
            if msgs:
                out.append(EmailThread(id=th["id"], subject=subject, messages=msgs[-4:]))
        return out


class GmailMail:
    # How long the outbox waits after an attempt before another may start: far longer than one can
    # take, so a request that timed out on our side isn't still being processed on Gmail's.
    SEARCH_SETTLE_S = 120

    def __init__(self, ws: dict[str, Any]) -> None:
        self.ws = ws

    def _mime(self, msg: OutgoingMessage) -> str:
        m = MimeMessage()
        m["To"] = msg.to_email or ""
        m["Subject"] = " ".join(msg.subject.split())
        m["Date"] = formatdate(localtime=False)
        m["Message-ID"] = msg.message_id
        m["X-Ops-Idempotency-Key"] = msg.idempotency_key
        m.set_content(msg.body)
        return base64.urlsafe_b64encode(m.as_bytes()).decode()

    def prepare(self, msg: OutgoingMessage) -> tuple[str, str]:
        """Save the message as a draft. Nothing is sent, so a crash here costs at most a stray draft."""
        google.require_scope(self.ws, google.COMPOSE)
        with google.client(self.ws) as c:
            r = c.post(f"{API}/drafts", json={"message": {"raw": self._mime(msg)}})
            r.raise_for_status()
            d = r.json()
            return d["id"], d["message"]["threadId"]

    def deliver(self, msg: OutgoingMessage) -> str:
        """Send the stored draft. The text goes along again, so it is the approved text even if someone
        opened the draft in Gmail and changed it meanwhile."""
        if not msg.draft_id:
            raise RuntimeError("refusing to send without a stored draft")
        with google.client(self.ws) as c:
            r = c.post(f"{API}/drafts/send", json={"id": msg.draft_id, "message": {"raw": self._mime(msg)}})
            r.raise_for_status()
            return "gmail:" + r.json()["id"]

    def discard(self, draft_id: str) -> None:
        with google.client(self.ws) as c:
            c.delete(f"{API}/drafts/{draft_id}")

    def find(self, msg: OutgoingMessage) -> str | None:
        """Was this message already sent? Errors raise: "couldn't check" must never read as "not sent",
        or a retry after a crash would send a duplicate.

        Sending a draft deletes it, so a draft that still exists was not sent. One that is gone was
        sent, or thrown away by hand: the sent copy decides, and without one a person does."""
        with google.client(self.ws) as c:
            if msg.draft_id:
                r = c.get(f"{API}/drafts/{msg.draft_id}", params={"format": "minimal"})
                if r.status_code != 404:
                    r.raise_for_status()
                    return self._sent_in_thread(c, msg)  # none, unless the draft we were shown is a stale one
                sent = self._sent_in_thread(c, msg) or self._search(c, msg)
                if sent:
                    return sent
                raise DraftGone("The draft is no longer in Gmail and no sent copy was found. "
                                "Check the Sent folder before retrying.")
            return self._search(c, msg)  # sent before drafts were used, or nothing was prepared yet

    @staticmethod
    def _get(c: httpx.Client, path: str, params: dict[str, Any]) -> dict[str, Any]:
        r = c.get(f"{API}{path}", params=params)
        r.raise_for_status()
        return r.json()

    @staticmethod
    def _is_ours(message: dict[str, Any], msg: OutgoingMessage) -> bool:
        hdrs = {x["name"].lower(): x["value"] for x in message.get("payload", {}).get("headers", [])}
        return hdrs.get("x-ops-idempotency-key") == msg.idempotency_key

    def _sent_in_thread(self, c: httpx.Client, msg: OutgoingMessage) -> str | None:
        """Reads the thread directly, so it doesn't wait for the search index."""
        r = c.get(f"{API}/threads/{msg.draft_thread_id}",
                  params={"format": "metadata", "metadataHeaders": "X-Ops-Idempotency-Key"})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        for m in r.json().get("messages", []):
            if "SENT" in m.get("labelIds", []) and self._is_ours(m, msg):
                return "gmail:" + m["id"]
        return None

    def _search(self, c: httpx.Client, msg: OutgoingMessage) -> str | None:
        mid = msg.message_id.strip("<>")
        hits = self._get(c, "/messages", {"q": f"in:sent rfc822msgid:{mid}"}).get("messages", [])
        if hits:
            return "gmail:" + hits[0]["id"]
        # Fallback: Gmail may replace Message-ID. Search a narrow window and check our header.
        after = ""
        if isinstance(msg.started_at, datetime):
            after = f" after:{int(msg.started_at.timestamp()) - 120}"
        # Narrowed by recipient and time only. The header decides, so a subject with quotes
        # or odd characters can't make an earlier send invisible.
        q = f"in:sent to:{msg.to_email}{after}"
        for h in self._get(c, "/messages", {"q": q, "maxResults": 100}).get("messages", []):
            meta = self._get(c, f"/messages/{h['id']}", {"format": "metadata", "metadataHeaders": "X-Ops-Idempotency-Key"})
            if self._is_ours(meta, msg):
                return "gmail:" + h["id"]
        return None
