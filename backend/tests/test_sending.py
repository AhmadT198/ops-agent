"""Approved emails go out once, and never just sit there: queue down, provider down, slow search."""

import pytest
from fastapi.testclient import TestClient

from opsagent import db, queue, sweeper
from opsagent.api import admin
from opsagent.api import app as api
from opsagent.config import get_settings
from opsagent.outbox import service as outbox
from opsagent.security import guard
from tests.test_outbox import _approved, _row, deliveries


class FakeQueue:
    """Records what would be published. `down` makes publishing fail."""

    def __init__(self, monkeypatch):
        self.sent, self.down = [], False
        fake = self

        class Message:
            def publish_json(self, **k):
                if fake.down:
                    raise ConnectionError("QStash is down")
                fake.sent.append(k)

        class Client:
            message = Message()

        monkeypatch.setattr(queue, "_client", lambda: Client())
        monkeypatch.setattr(get_settings(), "queue_mode", "qstash")


@pytest.fixture
def q(monkeypatch):
    return FakeQueue(monkeypatch)


class Gmail:
    """A provider whose search lags, like Gmail's."""

    SEARCH_SETTLE_S = 120

    def __init__(self):
        self.inbox, self.searchable, self.fail, self.find_fails = 0, False, None, False

    def find(self, msg):
        if self.find_fails:
            raise RuntimeError("503")
        return "gmail:1" if self.inbox and self.searchable else None

    def deliver(self, msg):
        if self.fail != "before":
            self.inbox += 1
        if self.fail:
            raise TimeoutError("timed out")
        return "gmail:1"


@pytest.fixture
def gmail(monkeypatch):
    g = Gmail()
    monkeypatch.setattr(outbox, "adapter_for", lambda channel, ws: g)
    return g


worker = TestClient(api.app, raise_server_exceptions=False)


def deliver_job(key):
    return worker.post("/api/worker/send", json={"key": key})


def later(key, seconds):
    db.execute("UPDATE outbox SET last_attempt_at = last_attempt_at - make_interval(secs => %s), "
               "next_try_at = next_try_at - make_interval(secs => %s), queued_at = queued_at - make_interval(secs => %s) "
               "WHERE idempotency_key=%s", (seconds, seconds, seconds, key))


def test_a_failed_first_gmail_attempt_is_retried_after_the_search_window(demo_ws, q, gmail):
    """QStash's own retries all land inside the window. Without a delayed one, the email is stuck."""
    key = _approved(demo_ws)
    gmail.fail = "before"
    assert deliver_job(key).status_code == 200  # handled: not left to QStash's 4/8/16 s retries
    follow_up = q.sent[-1]
    assert follow_up["delay"] >= gmail.SEARCH_SETTLE_S and follow_up["deduplication_id"] != key
    gmail.fail = None
    later(key, follow_up["delay"])
    assert deliver_job(key).json()["status"] == "sent"
    assert gmail.inbox == 1


def test_an_early_check_queues_another_instead_of_giving_up(demo_ws, q, gmail):
    key = _approved(demo_ws)
    gmail.fail = "before"
    deliver_job(key)
    r = deliver_job(key)  # arrives too early
    assert r.json()["status"] == "retry_later" and 0 < q.sent[-1]["delay"] <= gmail.SEARCH_SETTLE_S + 10
    assert _row(key)["attempts"] == 1


def test_the_search_window_counts_from_the_latest_attempt(demo_ws, q, gmail):
    """Attempt 2 got through but timed out. Attempt 1 is old; that must not allow attempt 3."""
    key = _approved(demo_ws)
    gmail.fail = "before"
    deliver_job(key)
    later(key, 200)
    gmail.fail = "after"  # this one reaches the recipient, and we only see a timeout
    deliver_job(key)
    assert gmail.inbox == 1
    gmail.fail = None
    assert outbox.send(key).status == "retry_later"
    assert gmail.inbox == 1
    later(key, 130)
    gmail.searchable = True
    assert outbox.send(key).status == "reconciled" and gmail.inbox == 1


def test_provider_down_for_good_ends_as_failed_and_the_lead_can_retry(demo_ws, q, gmail):
    key = _approved(demo_ws)
    gmail.fail = "before"
    for _ in range(outbox.MAX_ATTEMPTS + 1):
        deliver_job(key)
        later(key, 200)
    row = _row(key)
    assert row["state"] == "failed" and row["last_error"] == "timed out"
    assert db.fetchone("SELECT status FROM proposals WHERE id=%s", (row["proposal_id"],))["status"] == "failed"
    gmail.fail = None
    assert outbox.retry_stuck(key, "lead@x") is True
    assert q.sent[-1]["deduplication_id"] != key
    assert deliver_job(key).json()["status"] == "sent"
    assert gmail.inbox == 1


def test_lookups_that_keep_failing_end_as_failed_without_sending(demo_ws, q, gmail):
    key = _approved(demo_ws)
    gmail.fail = "before"
    deliver_job(key)
    gmail.find_fails = True
    delays = []
    for _ in range(outbox.MAX_CHECKS):
        later(key, 4000)
        deliver_job(key)
        delays.append(q.sent[-1]["delay"])
    assert _row(key)["state"] == "failed" and gmail.inbox == 0
    assert delays[1] > delays[0] and max(delays) <= 3600


def test_queue_down_at_approval_is_swept_up(demo_ws, q):
    key = _approved(demo_ws)  # queued, and the publish never happened
    assert sweeper.sweep(demo_ws)["sends_requeued"] == 0  # fresh work belongs to the queue
    later(key, 120)
    assert sweeper.sweep(demo_ws)["sends_requeued"] == 1
    assert q.sent[-1]["body"] == {"key": key} and q.sent[-1]["deduplication_id"] != key
    assert deliver_job(key).json()["status"] == "sent" and deliveries(key) == 1


def test_sweeper_survives_the_queue_being_down(demo_ws, q):
    key = _approved(demo_ws)
    later(key, 120)
    q.down = True
    assert sweeper.sweep(demo_ws)["errors"] == 1
    q.down = False
    assert sweeper.sweep(demo_ws)["sends_requeued"] == 1


def test_sweeper_respects_a_planned_retry(demo_ws, q, gmail):
    key = _approved(demo_ws)
    gmail.fail = "before"
    deliver_job(key)
    later(key, 70)  # quiet for over a minute, but the next try is planned for 125 s
    assert sweeper.sweep(demo_ws)["sends_requeued"] == 0


def test_an_email_over_a_day_old_is_handed_to_a_person(demo_ws, q):
    key = _approved(demo_ws)
    later(key, 25 * 3600)
    assert sweeper.sweep(demo_ws)["sends_expired"] == 1
    assert _row(key)["state"] == "failed" and q.sent == []
    assert outbox.retry_stuck(key, "lead@x")  # and their retry is not expired again straight away
    later(key, 120)
    assert sweeper.sweep(demo_ws)["sends_expired"] == 0


def test_follow_up_that_cannot_be_queued_is_left_to_qstash(demo_ws, q, gmail):
    key = _approved(demo_ws)
    gmail.fail = "before"
    q.down = True
    assert deliver_job(key).status_code >= 500  # so QStash retries the job itself


def test_a_worker_that_lost_its_lock_does_not_send_twice(demo_ws, monkeypatch):
    """Worker A stalls until its lock expires; B takes over. Only one of them may deliver."""
    key = _approved(demo_ws)
    from contextlib import nullcontext

    from opsagent import kv

    monkeypatch.setattr(kv, "lock", lambda *a, **k: nullcontext())  # the lock protects nothing here
    real_find, state = outbox.adapter_for, {"b": None}

    class Stalls:
        def deliver(self, msg):
            if state["b"] is None:
                state["b"] = outbox.send(key).status  # B runs while A is still delivering
            return real_find("sandbox", {}).deliver(msg)

        def find(self, msg):
            return real_find("sandbox", {}).find(msg)

    monkeypatch.setattr(outbox, "adapter_for", lambda channel, ws: Stalls())
    assert outbox.send(key).status == "sent"
    assert state["b"] in ("retry_later", "in_progress")
    assert deliveries(key) == 1


def test_claim_is_compare_and_swap(demo_ws, monkeypatch):
    key = _approved(demo_ws)
    stale = outbox._row(key)
    assert outbox.send(key).status == "sent"
    db.execute("UPDATE outbox SET state='sending' WHERE idempotency_key=%s", (key,))
    monkeypatch.setattr(outbox, "_row", lambda k: stale)  # a worker that read the row long ago
    assert outbox.send(key).status == "in_progress"
    assert deliveries(key) == 1


def test_crash_flag_is_not_read_after_a_real_send(demo_ws, monkeypatch):
    """Redis failing right after Gmail accepted the message must not leave it looking unsent."""
    key = _approved(demo_ws)
    db.execute("UPDATE outbox SET channel='gmail' WHERE idempotency_key=%s", (key,))
    monkeypatch.setattr(outbox, "adapter_for", lambda c, ws: Gmail())
    monkeypatch.setattr(outbox, "_crash_armed", lambda pid: (_ for _ in ()).throw(ConnectionError("redis")))
    assert outbox.send(key).status == "sent"


# ---- the buttons ----


@pytest.fixture
def web(demo_ws):
    api.app.dependency_overrides[guard.demo_workspace] = lambda: demo_ws
    yield TestClient(api.app, raise_server_exceptions=False)
    api.app.dependency_overrides.clear()


def test_retry_button_sends_a_queued_email(demo_ws, web, q):
    key = _approved(demo_ws)
    assert web.post(f"/api/outbox/{key}/retry").json()["status"] == "sent"
    assert web.post(f"/api/outbox/{key}/retry").json()["status"] == "already_sent"
    assert deliveries(key) == 1


def test_retry_button_with_a_crash_armed_is_not_a_500(demo_ws, web, q):
    key = _approved(demo_ws)
    outbox.arm_crash(_row(key)["proposal_id"])
    r = web.post(f"/api/outbox/{key}/retry")
    assert r.status_code == 200 and r.json()["status"] == "crashed"
    assert deliver_job(key).json()["status"] == "reconciled" and deliveries(key) == 1


@pytest.fixture
def lead(demo_ws, monkeypatch):
    monkeypatch.setattr(admin, "REAL_WS", demo_ws)
    api.app.dependency_overrides[guard.lead_email] = lambda: "lead@x"
    yield TestClient(api.app, raise_server_exceptions=False)
    api.app.dependency_overrides.clear()


@pytest.mark.parametrize("state", ["queued", "sending", "failed"])
def test_lead_can_retry_any_unsent_email(demo_ws, lead, q, state):
    key = _approved(demo_ws)
    db.execute("UPDATE outbox SET state=%s WHERE idempotency_key=%s", (state, key))
    assert [o["idempotency_key"] for o in lead.get("/api/admin/workspace").json()["unsent"]] == [key]
    assert lead.post(f"/api/admin/outbox/{key}/retry").status_code == 200
    assert deliver_job(key).json()["status"] == "sent" and deliveries(key) == 1
    assert lead.post(f"/api/admin/outbox/{key}/retry").status_code == 409


def test_the_lead_sees_a_sent_email_as_sent_instead_of_losing_it(demo_ws, lead, q):
    key = _approved(demo_ws)
    ws = lead.get("/api/admin/workspace").json()
    assert [o["state"] for o in ws["unsent"]] == ["queued"] and ws["sent"] == []
    deliver_job(key)
    ws = lead.get("/api/admin/workspace").json()
    assert ws["unsent"] == [] and [o["idempotency_key"] for o in ws["sent"]] == [key]


def test_the_lead_sees_only_the_latest_sent_emails_newest_first(demo_ws, lead, q, monkeypatch):
    from opsagent.outbox import service

    mail = [{"idempotency_key": str(i), "state": "sent", "sent_at": f"2026-11-{10 + i}", "created_at": f"2026-11-{30 - i}"} for i in range(7)]
    monkeypatch.setattr(service, "outbox_for", lambda _ws: [mail[i] for i in (3, 0, 6, 2, 5, 1, 4)])
    assert [o["idempotency_key"] for o in lead.get("/api/admin/workspace").json()["sent"]] == ["6", "5", "4", "3", "2"]


def test_lead_retry_with_the_queue_down_keeps_the_row_retryable(demo_ws, lead, q):
    key = _approved(demo_ws)
    db.execute("UPDATE outbox SET state='failed', attempts=5 WHERE idempotency_key=%s", (key,))
    q.down = True
    r = lead.post(f"/api/admin/outbox/{key}/retry")
    assert r.status_code == 200 and "automatically" in r.json()["message"]
    q.down = False
    later(key, 120)
    assert sweeper.sweep(demo_ws)["sends_requeued"] == 1


def test_an_approve_click_does_not_hang_while_the_queue_is_down(monkeypatch):
    """The library's own defaults took 32 s to give up, with the person watching a spinner."""
    import socket
    import time

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setattr(get_settings(), "qstash_url", f"http://127.0.0.1:{port}")
    monkeypatch.setattr(get_settings(), "qstash_token", "t")
    monkeypatch.setattr(get_settings(), "queue_mode", "qstash")
    queue._client.cache_clear()
    t0 = time.monotonic()
    with pytest.raises(Exception):  # noqa: B017 - whatever the library raises
        queue.publish_send("k")
    assert time.monotonic() - t0 < 3
    assert queue._client().http._client.timeout.read <= 10
    queue._client.cache_clear()
