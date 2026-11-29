"""The outbox: exactly-once execution of approved actions.

State machine per idempotency key:  queued -> sending -> sent   (or -> failed after 5 tries)

    1. Redis lock on the key keeps two workers apart. It can expire under a slow worker, so step 4
       also claims the attempt in Postgres (compare-and-swap) before anything is delivered.
    2. state == sent      -> skip, count a safely-skipped retry.
    3. state == sending   -> an earlier attempt died at an unknown point. Ask the
                             provider whether the message went out. If yes, mark
                             sent without sending again (reconcile). "Not found" only counts
                             once the latest attempt is old enough to be over and searchable.
    4. otherwise          -> mark sending, deliver, mark sent (separate transactions,
                             so a crash in between is a real, tested failure).

Nothing is left waiting: a send that has to be retried later is re-queued with a delay
(`process`), and opsagent.sweeper picks up anything whose queue message was lost.
"""

from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass
from typing import Any, Literal

from opsagent import db, kv, queue
from opsagent.config import get_settings
from opsagent.connectors.mail import DraftGone, OutgoingMessage, adapter_for
from opsagent.trace.recorder import emit

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
MAX_GONE_CHECKS = 3  # a draft that stays missing: ask a person after a few minutes
MAX_CHECKS = 10  # failed "did it go out?" lookups in a row (about 6 hours of backoff)
# A send takes seconds. If a worker dies holding the lock, the lock expires after this
# and the queue's exponential retries (4s, 8s, 16s …) pick the job up again.
SEND_LOCK_MS = 10_000
# An attempt that never reported back may still be running. Nobody else delivers until this passes.
IN_FLIGHT_S = 30

Status = Literal["sent", "already_sent", "reconciled", "in_progress", "retry_later", "failed"]


@dataclass
class SendResult:
    status: Status
    idempotency_key: str
    message: str
    provider_id: str | None = None
    retry_in_s: int = 0  # with "retry_later": when the next attempt makes sense

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def idempotency_key(workspace_id: str, proposal_id: str, version: int) -> str:
    return hashlib.sha256(f"{workspace_id}|{proposal_id}|v{version}".encode()).hexdigest()


def message_id_for(key: str) -> str:
    return f"<ops-{key[:40]}@opsagent.mail>"


def channel_for(proposal: dict[str, Any], workspace: dict[str, Any], to_email: str | None) -> str:
    if workspace["kind"] == "real" and to_email:
        return "gmail"  # notes too: a note nobody receives helps nobody
    return "note" if proposal["kind"] == "task_note" else "sandbox"


def note_recipient(workspace_id: str, actor: str) -> str | None:
    """Notes go to an ops lead: the one who approved it, if that's who it was."""
    row = db.fetchone(
        "SELECT email FROM people WHERE workspace_id=%s AND role='ops_lead' AND email <> '' "
        "ORDER BY lower(email) = lower(%s) DESC, name LIMIT 1",
        (workspace_id, actor),
    )
    return row["email"] if row else None


def enqueue(
    proposal: dict[str, Any], workspace: dict[str, Any], actor: str, version: int | None = None, body: str | None = None
) -> str:
    """Create the outbox row for an approved proposal. Safe to call any number of times: a proposal
    has at most one row. `version` and `body` are what the person approved."""
    version = proposal["version"] if version is None else version
    body = proposal["body_current"] if body is None else body
    key = idempotency_key(proposal["workspace_id"], proposal["id"], version)
    to_email = proposal["to_email"]
    if proposal["kind"] == "task_note":
        to_email = note_recipient(proposal["workspace_id"], actor)
    with db.tx() as c:
        inserted = c.execute(
            """
            INSERT INTO outbox (idempotency_key, proposal_id, workspace_id, channel, message_id,
                                to_email, subject, body)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
            """,
            (
                key,
                proposal["id"],
                proposal["workspace_id"],
                channel_for(proposal, workspace, to_email),
                message_id_for(key),
                to_email,
                proposal["subject"],
                body,
            ),
        ).rowcount
        if inserted:
            c.execute(
                "INSERT INTO audit_log (workspace_id, run_id, proposal_id, actor, action, detail) "
                "VALUES (%s,%s,%s,%s,'outbox_enqueued',%s)",
                (proposal["workspace_id"], proposal["run_id"], proposal["id"], actor, db.jsonb({"key": key})),
            )
        row = c.execute("SELECT idempotency_key FROM outbox WHERE proposal_id=%s", (proposal["id"],)).fetchone()
    return row["idempotency_key"] if row else key


def _row(key: str) -> dict[str, Any] | None:
    return db.fetchone(
        "SELECT o.*, p.run_id FROM outbox o JOIN proposals p ON p.id = o.proposal_id WHERE o.idempotency_key = %s",
        (key,),
    )


def _audit(row: dict[str, Any], action: str, detail: dict[str, Any], actor: str = "worker") -> None:
    db.execute(
        "INSERT INTO audit_log (workspace_id, run_id, proposal_id, actor, action, detail) VALUES (%s,%s,%s,%s,%s,%s)",
        (row["workspace_id"], row["run_id"], row["proposal_id"], actor, action, db.jsonb(detail)),
    )


def requeue_failed(key: str, actor: str) -> bool:
    """Give a send that gave up (e.g. during a provider outage) a fresh set of attempts.

    The row goes back to `sending`, not `queued`, so the next attempt first asks the provider
    whether an earlier attempt got through, and only sends if it didn't. Returns False if the
    row isn't in `failed`."""
    row = _row(key)
    if row is None or row["state"] != "failed":
        return False
    with db.tx() as c:
        c.execute(
            "UPDATE outbox SET state='sending', attempts=0, checks=0, next_try_at=NULL, queued_at=now(), "
            "started_at=COALESCE(started_at, now()) "
            "WHERE idempotency_key=%s AND state='failed'",
            (key,),
        )
        c.execute("UPDATE proposals SET status='approved' WHERE id=%s", (row["proposal_id"],))
    _audit(row, "requeued", {"key": key, "last_error": row["last_error"]}, actor)
    emit(row["run_id"], "step", "send", f"{actor} retried a failed send to {row['to_email'] or 'notes log'}",
         output={"key": key}, actor=actor)
    return True


def retry_stuck(key: str, actor: str) -> bool:
    """The ops lead's Retry: works on a send that failed, or one that has gone quiet.

    Safe in every state: the worker still asks the provider before sending anything again."""
    row = _row(key)
    if row is None or row["state"] == "sent":
        return False
    if row["state"] == "failed":
        requeue_failed(key, actor)
    else:
        _audit(row, "retry_requested", {"key": key, "state": row["state"]}, actor)
    queue.publish_retry(key, 0, f"lead{row['attempts']}")
    return True


def _mark_sent(row: dict[str, Any], provider_id: str) -> None:
    with db.tx() as c:
        c.execute(
            "UPDATE outbox SET state='sent', provider_id=%s, sent_at=now(), last_error=NULL, in_flight=false "
            "WHERE idempotency_key=%s",
            (provider_id, row["idempotency_key"]),
        )
        c.execute("UPDATE proposals SET status='sent' WHERE id=%s", (row["proposal_id"],))


def mark_failed(row: dict[str, Any], error: str, actor: str) -> SendResult:
    key = row["idempotency_key"]
    with db.tx() as c:
        c.execute("UPDATE outbox SET state='failed', last_error=%s, in_flight=false "
                  "WHERE idempotency_key=%s", (error, key))
        c.execute("UPDATE proposals SET status='failed' WHERE id=%s", (row["proposal_id"],))
    _audit(row, "send_failed", {"key": key, "attempts": row["attempts"], "error": error}, actor)
    emit(row["run_id"], "error", "send", f"Gave up sending to {row['to_email'] or 'notes log'}: {error}",
         output={"key": key}, actor=actor)
    return SendResult("failed", key, error)


def send(key: str, actor: str = "worker") -> SendResult:
    try:
        with kv.lock(f"send:{key}", ttl_ms=SEND_LOCK_MS):
            res = _send_locked(key, actor)
            if res.status == "retry_later":
                db.execute("UPDATE outbox SET next_try_at = now() + make_interval(secs => %s) WHERE idempotency_key=%s",
                           (res.retry_in_s, key))
            return res
    except kv.LockBusy:
        return SendResult("in_progress", key, "Another worker is sending this right now.")


def process(key: str, actor: str = "worker") -> SendResult:
    """Send, and if it has to be tried again later, queue that now. QStash's own retries are over
    within about 30 s, which is too soon for a provider outage or a lagging search index."""
    res = send(key, actor)
    if res.status == "retry_later":
        row = _row(key) or {}
        queue.publish_retry(key, res.retry_in_s, f"a{row.get('attempts', 0)}c{row.get('checks', 0)}")
    return res


def _wait_left(row: dict[str, Any], adapter: Any) -> int:
    """Seconds until a "not found" can be trusted. Counted from the latest attempt: every attempt
    may have got through, not only the first."""
    settle = getattr(adapter, "SEARCH_SETTLE_S", 0)
    window = max(settle, IN_FLIGHT_S if row["in_flight"] else 0)
    if not window or row["last_attempt_at"] is None:
        return 0
    age = db.fetchone("SELECT EXTRACT(EPOCH FROM now() - %s) AS s", (row["last_attempt_at"],))["s"]  # type: ignore[index]
    return max(0, int(window - float(age)) + 1) if float(age) < window else 0


def _send_locked(key: str, actor: str) -> SendResult:
    row = _row(key)
    if row is None:
        raise KeyError(f"no outbox row for {key}")
    label = row["to_email"] or "notes log"

    if row["state"] == "sent":
        db.execute("UPDATE outbox SET skipped_retries = skipped_retries + 1 WHERE idempotency_key=%s", (key,))
        _audit(row, "retry_skipped", {"key": key, "reason": "already_sent"}, actor)
        emit(row["run_id"], "skip", "send", f"Already sent to {label}, skipped safely", output={"key": key}, actor=actor)
        return SendResult("already_sent", key, "Already sent, skipped safely", row["provider_id"])

    if row["state"] == "failed":
        return SendResult("failed", key, row["last_error"] or "failed")

    ws = db.fetchone("SELECT * FROM workspaces WHERE id=%s", (row["workspace_id"],))
    adapter = adapter_for(row["channel"], ws or {})
    msg = OutgoingMessage(
        workspace_id=row["workspace_id"],
        idempotency_key=key,
        message_id=row["message_id"],
        to_email=row["to_email"],
        subject=row["subject"],
        body=row["body"],
        channel=row["channel"],
        started_at=row["started_at"],
        draft_id=row["draft_id"],
        draft_thread_id=row["draft_thread_id"],
    )

    if row["state"] == "sending":
        try:
            existing = adapter.find(msg)
        except Exception as e:  # couldn't check: never guess, look again later
            return _check_failed(row, e, actor)
        if existing:
            _mark_sent(row, existing)
            _audit(row, "reconciled", {"key": key, "provider_id": existing}, actor)
            emit(
                row["run_id"], "skip", "send",
                f"Previous attempt had already delivered to {label}; marked sent without resending",
                output={"key": key, "provider_id": existing}, actor=actor,
            )
            return SendResult("reconciled", key, "Already delivered by an earlier attempt, not resent", existing)
        # Gmail finds an earlier send by search, and its index can lag a little behind the send.
        # Right after an attempt, "not found" may only mean "not indexed yet", so wait it out.
        wait = _wait_left(row, adapter)
        if wait:
            return SendResult("retry_later", key, "Checking whether the last attempt got through; will retry shortly",
                              retry_in_s=wait + 5)

    if row["attempts"] >= MAX_ATTEMPTS:
        return mark_failed(row, row["last_error"] or "Gave up after too many attempts", actor)

    # Everything that can fail without having sent anything goes before the claim.
    armed = row["channel"] == "sandbox" and _crash_armed(row["proposal_id"])
    claimed = db.execute(
        "UPDATE outbox SET state='sending', attempts=attempts+1, checks=0, in_flight=true, last_attempt_at=now(), next_try_at=NULL, "
        "started_at=COALESCE(started_at, now()) WHERE idempotency_key=%s AND state=%s AND attempts=%s",
        (key, row["state"], row["attempts"]),
    )
    if not claimed:  # our lock expired and another worker took this attempt
        return SendResult("in_progress", key, "Another worker is sending this right now.")
    try:
        if hasattr(adapter, "prepare") and not msg.draft_id and not _prepare(key, row["attempts"] + 1, adapter, msg):
            return SendResult("in_progress", key, "Another worker is sending this right now.")
        provider_id = adapter.deliver(msg)
    except Exception as e:  # outcome unknown: stay in `sending`, the retry reconciles
        db.execute("UPDATE outbox SET last_error=%s, in_flight=false WHERE idempotency_key=%s", (str(e)[:500], key))
        _audit(row, "send_error", {"key": key, "error": str(e)[:500]}, actor)
        backoff = 4 * 2 ** row["attempts"]
        return SendResult("retry_later", key, f"Send failed, will retry: {e}",
                          retry_in_s=max(backoff, getattr(adapter, "SEARCH_SETTLE_S", 0) + 5))

    if get_settings().fault_crash_after_provider_send or os.environ.get("FAULT_CRASH_ONCE_FILE") and _crash_once():
        os._exit(1)  # real process kill: delivered, but the outbox doesn't know yet
    if armed:
        _audit(row, "worker_crashed", {"key": key, "note": "simulated crash after delivery"}, actor)
        emit(row["run_id"], "error", "send", f"Worker crashed right after delivering to {label}", output={"key": key}, actor=actor)
        raise SimulatedCrash(key)

    _mark_sent(row, provider_id)
    _audit(row, "sent", {"key": key, "provider_id": provider_id, "to": row["to_email"]}, actor)
    emit(row["run_id"], "send", "send", f"Sent to {label}", output={"key": key, "provider_id": provider_id}, actor=actor)
    return SendResult("sent", key, "Sent", provider_id)


def _prepare(key: str, attempt: int, adapter: Any, msg: OutgoingMessage) -> bool:
    """Save the draft at the provider and store its ID before anything is sent. False if another
    worker took over meanwhile: there must only ever be one draft that can be sent."""
    draft_id, thread_id = adapter.prepare(msg)
    stored = db.execute(
        "UPDATE outbox SET draft_id=%s, draft_thread_id=%s WHERE idempotency_key=%s AND draft_id IS NULL "
        "AND state='sending' AND attempts=%s",
        (draft_id, thread_id, key, attempt),
    )
    if not stored:
        try:
            adapter.discard(draft_id)
        except Exception:  # an unsent draft left in Gmail is harmless
            log.warning("could not discard an unused draft for %s", key)
        return False
    msg.draft_id, msg.draft_thread_id = draft_id, thread_id
    return True


def _check_failed(row: dict[str, Any], e: Exception, actor: str) -> SendResult:
    key, n = row["idempotency_key"], row["checks"] + 1
    gone = isinstance(e, DraftGone)
    db.execute("UPDATE outbox SET checks=%s, last_error=%s WHERE idempotency_key=%s", (n, str(e)[:500], key))
    _audit(row, "check_failed", {"key": key, "error": str(e)[:500], "checks": n}, actor)
    if gone and n >= MAX_GONE_CHECKS:
        # A person's Retry starts over with a new draft, after one more search for a sent copy.
        db.execute("UPDATE outbox SET draft_id=NULL, draft_thread_id=NULL WHERE idempotency_key=%s", (key,))
        return mark_failed(row, str(e), actor)
    if n >= MAX_CHECKS:
        return mark_failed(row, f"Couldn't confirm whether the last attempt went out: {str(e)[:200]}", actor)
    return SendResult("retry_later", key, "Couldn't check whether the last attempt got through; will check again",
                      retry_in_s=min(30 * 2**n, 3600))


def _crash_once() -> bool:
    """Crash exactly once: used by `make kill-test` so the retry can succeed."""
    path = os.environ["FAULT_CRASH_ONCE_FILE"]
    if os.path.exists(path):
        os.remove(path)
        return True
    return False


class SimulatedCrash(Exception):
    """Raised after delivery but before the outbox records it: the worker 'dies'."""


def arm_crash(proposal_id: str) -> None:
    """Demo control: the next send of this draft delivers, then crashes before recording it.

    The queue then retries for real (QStash), and the retry must reconcile rather than
    resend. Works inside serverless functions, where killing the process isn't possible.
    """
    kv.redis().set(kv.k("crash", proposal_id), "1", ex=600)


def disarm_crash(proposal_id: str) -> None:
    kv.redis().delete(kv.k("crash", proposal_id))


def _crash_armed(proposal_id: str) -> bool:
    return bool(kv.redis().getdel(kv.k("crash", proposal_id)))


def outbox_for(workspace_id: str) -> list[dict[str, Any]]:
    return db.fetchall(
        """
        SELECT o.idempotency_key, o.proposal_id, o.channel, o.message_id, o.to_email, o.subject, o.body,
               o.state, o.attempts, o.skipped_retries, o.provider_id, o.last_error, o.sent_at, o.created_at,
               p.kind, p.run_id, p.to_name,
               (SELECT COUNT(*) FROM sandbox_mailbox m WHERE m.message_id = o.message_id) AS deliveries,
               EXISTS (SELECT 1 FROM audit_log a WHERE a.proposal_id = o.proposal_id AND a.action = 'reconciled')
                   AS reconciled
        FROM outbox o JOIN proposals p ON p.id = o.proposal_id
        WHERE o.workspace_id = %s ORDER BY o.created_at DESC
        """,
        (workspace_id,),
    )
