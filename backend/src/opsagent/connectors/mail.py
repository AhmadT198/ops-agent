"""Mail adapters. All share one contract that makes exactly-once possible:

- `deliver(msg)` sends a message carrying our deterministic Message-ID and
  X-Ops-Idempotency-Key header, and returns the provider's id.
- `find(msg)` asks the provider whether that message already exists. This is how a
  retry after a crash learns that the earlier attempt actually got through.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from opsagent import db


@dataclass
class OutgoingMessage:
    workspace_id: str
    idempotency_key: str
    message_id: str
    to_email: str | None
    subject: str
    body: str
    channel: str
    started_at: object | None = None
    draft_id: str | None = None  # Gmail: the saved draft this send goes through
    draft_thread_id: str | None = None


class DraftGone(Exception):
    """The saved draft no longer exists and no sent copy was found. Either answer could be wrong, so a
    person has to look: this must never turn into an automatic resend."""


class MailAdapter(Protocol):
    def deliver(self, msg: OutgoingMessage) -> str: ...

    def find(self, msg: OutgoingMessage) -> str | None: ...

    # Optional: `prepare(msg) -> (draft_id, thread_id)` saves the message at the provider without
    # sending it, and `discard(draft_id)` drops one that turned out not to be needed. The outbox
    # stores the ID before it lets `deliver` run.


class SandboxMail:
    """The demo's simulated external mail server.

    It is deliberately *not* idempotent itself (no unique constraint): if our outbox
    logic were wrong, duplicates would show up here and in the run summary.
    """

    def deliver(self, msg: OutgoingMessage) -> str:
        row = db.fetchone(
            "INSERT INTO sandbox_mailbox (workspace_id, message_id, to_email, subject, body, headers) "
            "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
            (
                msg.workspace_id,
                msg.message_id,
                msg.to_email,
                msg.subject,
                msg.body,
                db.jsonb({"X-Ops-Idempotency-Key": msg.idempotency_key, "kind": msg.channel}),
            ),
        )
        return f"sandbox:{row['id']}"  # type: ignore[index]

    def find(self, msg: OutgoingMessage) -> str | None:
        row = db.fetchone(
            "SELECT id FROM sandbox_mailbox WHERE message_id = %s ORDER BY id LIMIT 1", (msg.message_id,)
        )
        return f"sandbox:{row['id']}" if row else None


def adapter_for(channel: str, workspace: dict) -> MailAdapter:
    if channel == "gmail":
        from opsagent.connectors.gmail import GmailMail

        return GmailMail(workspace)
    return SandboxMail()  # sandbox + note channels


def duplicates(workspace_id: str) -> int:
    """Provider-side duplicate deliveries, measured (not assumed)."""
    row = db.fetchone(
        "SELECT COUNT(*) - COUNT(DISTINCT message_id) AS dups FROM sandbox_mailbox WHERE workspace_id = %s",
        (workspace_id,),
    )
    return int(row["dups"]) if row else 0
