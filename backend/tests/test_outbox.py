"""The exactly-once guarantee, tested without an LLM."""

import threading

import pytest

from opsagent import db
from opsagent.connectors.mail import duplicates
from opsagent.graph.graph import insert_proposal
from opsagent.models import ProposalDraft
from opsagent.outbox import service as outbox
from opsagent.runs import create_run
from opsagent.workspace import get


def _approved(ws):
    run_id = create_run(ws, "eval")
    d = ProposalDraft(kind="followup_email", task_ids=["T-102"], to_name="Demo Photographer",
                      to_email="photographer@sample-photo.example", subject="Photos", body="Hi Demo Photographer, how are the photos going?", reason="test")
    insert_proposal(run_id, ws, "p_" + run_id, d)
    p = db.fetchone("SELECT * FROM proposals WHERE id=%s", ("p_" + run_id,))
    return outbox.enqueue(p, get(ws), "tester")


def _row(key):
    return db.fetchone("SELECT * FROM outbox WHERE idempotency_key=%s", (key,))


def deliveries(key):
    return db.fetchone("SELECT COUNT(*) AS n FROM sandbox_mailbox m JOIN outbox o ON o.message_id=m.message_id "
                       "WHERE o.idempotency_key=%s", (key,))["n"]


def test_enqueue_is_idempotent(demo_ws):
    k1 = _approved(demo_ws)
    p = db.fetchone("SELECT * FROM proposals WHERE workspace_id=%s", (demo_ws,))
    assert outbox.enqueue(p, get(demo_ws), "tester") == k1
    assert db.fetchone("SELECT COUNT(*) AS n FROM outbox WHERE workspace_id=%s", (demo_ws,))["n"] == 1


def test_retry_after_success_is_skipped(demo_ws):
    key = _approved(demo_ws)
    assert outbox.send(key).status == "sent"
    for _ in range(3):
        r = outbox.send(key)
        assert r.status == "already_sent"
        assert r.message == "Already sent, skipped safely"
    assert deliveries(key) == 1
    assert db.fetchone("SELECT skipped_retries FROM outbox WHERE idempotency_key=%s", (key,))["skipped_retries"] == 3


def test_crash_after_delivery_reconciles_without_resending(demo_ws):
    key = _approved(demo_ws)
    outbox.arm_crash(_row(key)["proposal_id"])
    with pytest.raises(outbox.SimulatedCrash):
        outbox.send(key)
    row = db.fetchone("SELECT state FROM outbox WHERE idempotency_key=%s", (key,))
    assert row["state"] == "sending" and deliveries(key) == 1  # delivered, but unrecorded
    r = outbox.send(key)  # the queue's retry
    assert r.status == "reconciled"
    assert deliveries(key) == 1 and duplicates(demo_ws) == 0


def test_crash_before_delivery_sends_on_retry(demo_ws):
    key = _approved(demo_ws)
    db.execute("UPDATE outbox SET state='sending', attempts=1 WHERE idempotency_key=%s", (key,))  # died pre-delivery
    assert outbox.send(key).status == "sent"
    assert deliveries(key) == 1


def test_concurrent_sends_deliver_once(demo_ws):
    key = _approved(demo_ws)
    results = []
    threads = [threading.Thread(target=lambda: results.append(outbox.send(key).status)) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("sent") == 1
    assert set(results) <= {"sent", "already_sent", "in_progress"}
    assert deliveries(key) == 1


def test_provider_error_keeps_row_retryable(demo_ws, monkeypatch):
    key = _approved(demo_ws)
    from opsagent.connectors import mail

    def boom(self, msg):
        raise TimeoutError("provider timeout")

    monkeypatch.setattr(mail.SandboxMail, "deliver", boom)
    assert outbox.send(key).status == "retry_later"
    monkeypatch.undo()
    assert outbox.send(key).status == "sent"
    assert deliveries(key) == 1


def test_failed_lookup_after_crash_never_resends(demo_ws, monkeypatch):
    """If the provider can't be asked whether the message went out, the retry stops; it doesn't guess."""
    key = _approved(demo_ws)
    db.execute("UPDATE outbox SET state='sending', attempts=1, started_at=now() WHERE idempotency_key=%s", (key,))
    sent = []

    class Unreachable:
        def find(self, msg):
            raise RuntimeError("403 SERVICE_DISABLED")

        def deliver(self, msg):
            sent.append(msg)
            return "x"

    monkeypatch.setattr(outbox, "adapter_for", lambda channel, ws: Unreachable())
    assert outbox.send(key).status == "retry_later"
    assert sent == []
    assert db.fetchone("SELECT state FROM outbox WHERE idempotency_key=%s", (key,))["state"] == "sending"


def test_requeued_failed_send_checks_before_sending(demo_ws, monkeypatch):
    key = _approved(demo_ws)
    db.execute("UPDATE outbox SET state='failed', attempts=5, last_error='403' WHERE idempotency_key=%s", (key,))
    assert outbox.send(key).status == "failed"          # gave up: plain retries do nothing
    assert outbox.requeue_failed(key, "lead@x") is True
    assert outbox.requeue_failed(key, "lead@x") is False  # only failed rows
    calls = []

    class Provider:
        def find(self, msg):
            calls.append("find")
            return None

        def deliver(self, msg):
            calls.append("deliver")
            return "p1"

    monkeypatch.setattr(outbox, "adapter_for", lambda channel, ws: Provider())
    assert outbox.send(key).status == "sent"
    assert calls == ["find", "deliver"]  # asked first, then sent once


def test_search_lag_window_defers_resend(demo_ws, monkeypatch):
    """Gmail finds earlier sends by search; right after an attempt, 'not found' means 'wait'."""
    key = _approved(demo_ws)
    db.execute("UPDATE outbox SET state='sending', attempts=1, started_at=now(), last_attempt_at=now() WHERE idempotency_key=%s", (key,))
    sent = []

    class LaggySearch:
        SEARCH_SETTLE_S = 90

        def find(self, msg):
            return None

        def deliver(self, msg):
            sent.append(msg)
            return "p1"

    monkeypatch.setattr(outbox, "adapter_for", lambda channel, ws: LaggySearch())
    assert outbox.send(key).status == "retry_later" and sent == []
    db.execute("UPDATE outbox SET last_attempt_at=now() - interval '2 minutes' WHERE idempotency_key=%s", (key,))
    assert outbox.send(key).status == "sent" and len(sent) == 1
