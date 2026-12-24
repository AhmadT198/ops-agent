"""Gmail, against a fake server: reading mail as a person would, and finding earlier sends."""

import base64
import random
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from opsagent import db, kv
from opsagent.connectors import gmail, google
from opsagent.connectors.mail import DraftGone, OutgoingMessage
from opsagent.outbox import service as outbox
from tests.test_outbox import _approved, _row


def b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def part(mime, text):
    return {"mimeType": mime, "body": {"data": b64(text)}}


@pytest.mark.parametrize("payload,expected", [
    (part("text/plain", "Hello\n\nOn Mon, Demo Customer wrote:\n> old"), "Hello"),
    (part("text/html", "<style>p{}</style><p>Where are we?</p><div>Demo Customer</div>"), "Where are we?\n\nDemo Customer"),
    ({"mimeType": "multipart/alternative", "parts": [part("text/plain", " "), part("text/html", "<p>Real text</p>")]}, "Real text"),
    (part("text/html", "<p>New</p><blockquote><p>Old</p><blockquote>Older</blockquote></blockquote><p>Below</p>"), "New\n\nBelow"),
    (part("text/plain", "On Mon, 23 Nov 2026 at 09:30, Demo Lead <j@x.example>\nwrote:\n> When?\n\nBy Friday, I promise."), "By Friday, I promise."),
    (part("text/plain", "Sure.\n-----Original Message-----\nFrom: x\nold text"), "Sure."),
    (part("text/plain", "On Friday we launch.\nOn it!"), "On Friday we launch.\nOn it!"),
    ({"mimeType": "multipart/mixed", "parts": []}, ""),
])
def test_body_text(payload, expected):
    assert gmail._body_text(payload) == expected


MSG = OutgoingMessage(workspace_id="w", idempotency_key="key1", message_id="<ops-1@opsagent.mail>", to_email="d@x.example",
                      subject='Re: "Launch" plans (v2)', body="Hi", channel="gmail",
                      started_at=datetime(2026, 11, 28, 9, 0, tzinfo=UTC))


class FakeGmail:
    """Enough of Gmail to lose things in: drafts, threads, Sent, a search index that can lag, and
    requests that fail before or after they take effect."""

    def __init__(self):
        self.drafts, self.sent, self.indexed = {}, [], []  # sent: {id, thread, raw, headers}
        self.n, self.queries, self.calls = 0, [], []
        self.search_works, self.keeps_message_id = True, True
        self.down, self.fault = False, None  # fault(method, path) -> "before" | "after" | None

    def next(self, prefix):
        self.n += 1
        return f"{prefix}{self.n}"

    def handle(self, req):
        path = req.url.path.split("/users/me")[1]
        self.calls.append(f"{req.method} {path}")
        mode = self.fault(req.method, path) if self.fault else None
        if self.down or mode == "before":
            return httpx.Response(503)
        res = self.route(req, path)
        if mode == "after":
            raise httpx.ReadTimeout("no answer", request=req)
        return res

    def route(self, req, path):
        import json

        body = json.loads(req.content) if req.content else {}
        if (req.method, path) == ("POST", "/drafts"):
            did, tid = self.next("d"), self.next("t")
            self.drafts[did] = {"thread": tid, "raw": self.raw(body)}
            return httpx.Response(200, json={"id": did, "message": {"id": self.next("m"), "threadId": tid}})
        if (req.method, path) == ("POST", "/drafts/send"):
            d = self.drafts.pop(body["id"], None)
            if d is None:
                return httpx.Response(404)
            return httpx.Response(200, json={"id": self.add_sent(self.raw(body) if "message" in body else d["raw"], d["thread"])})
        if path.startswith("/drafts/"):
            did = path.split("/")[2]
            if req.method == "DELETE":
                self.drafts.pop(did, None)
                return httpx.Response(204)
            return httpx.Response(200, json={"id": did}) if did in self.drafts else httpx.Response(404)
        if path.startswith("/threads/"):
            hits = [m for m in self.sent if m["thread"] == path.split("/")[2]]
            return httpx.Response(200, json={"messages": [self.view(m) for m in hits]}) if hits else httpx.Response(404)
        if path == "/messages":
            q = req.url.params["q"]
            self.queries.append(q)
            pool = self.sent if self.search_works else []
            if "rfc822msgid" in q:
                pool = [m for m in pool if self.keeps_message_id and m["headers"].get("Message-ID", "").strip("<>") == q.split("rfc822msgid:")[1]]
            pool = pool[: int(req.url.params.get("maxResults", 100))]
            return httpx.Response(200, json={"messages": [{"id": m["id"]} for m in pool]} if pool else {})
        return httpx.Response(200, json=self.view(next(m for m in self.sent if m["id"] == path.split("/")[2])))

    @staticmethod
    def raw(body):
        return base64.urlsafe_b64decode(body["message"]["raw"]).decode()

    def view(self, m):
        return {"id": m["id"], "labelIds": ["SENT"], "payload": {"headers": [{"name": k, "value": v} for k, v in m["headers"].items()]}}

    def add_sent(self, raw, thread="other"):
        from email import message_from_string

        mid = self.next("m")
        self.sent.append({"id": mid, "thread": thread, "raw": raw, "headers": dict(message_from_string(raw).items())})
        return mid


@pytest.fixture
def server(monkeypatch):
    s = FakeGmail()
    monkeypatch.setattr(google, "client", lambda ws: httpx.Client(transport=httpx.MockTransport(s.handle)))
    monkeypatch.setattr(google, "has_scope", lambda ws, scope: True)
    return s


def prepared(**kw):
    m = replace(MSG, **kw)
    m.draft_id, m.draft_thread_id = gmail.GmailMail({}).prepare(m)
    return m


def test_deliver_carries_the_identifiers_that_make_a_retry_safe(server):
    assert gmail.GmailMail({}).deliver(prepared()).startswith("gmail:")
    assert "Message-ID: <ops-1@opsagent.mail>" in server.sent[0]["raw"]
    assert "X-Ops-Idempotency-Key: key1" in server.sent[0]["raw"]


def test_a_line_break_in_the_subject_cannot_stop_or_split_the_email(server):
    gmail.GmailMail({}).deliver(prepared(subject="Plans\r\nBcc: e@x.example"))
    raw = server.sent[0]["raw"]
    assert "Subject: Plans Bcc: e@x.example" in raw and "\nBcc:" not in raw


def test_saving_the_draft_sends_nothing_and_sending_needs_one(server):
    m = prepared()
    assert server.sent == [] and m.draft_id in server.drafts
    with pytest.raises(RuntimeError, match="without a stored draft"):
        gmail.GmailMail({}).deliver(MSG)
    assert server.sent == []


def test_the_approved_text_is_sent_even_if_the_draft_was_edited_in_gmail(server):
    m = prepared(body="The approved text.")
    server.drafts[m.draft_id]["raw"] = "Subject: x\n\nSomething nobody approved."
    gmail.GmailMail({}).deliver(m)
    assert "The approved text." in server.sent[0]["raw"] and "nobody approved" not in server.sent[0]["raw"]


def test_a_draft_can_only_be_sent_once(server):
    m = prepared()
    gmail.GmailMail({}).deliver(m)
    with pytest.raises(httpx.HTTPStatusError):
        gmail.GmailMail({}).deliver(m)
    assert len(server.sent) == 1


def test_a_draft_that_still_exists_was_not_sent(server):
    m = prepared()
    assert gmail.GmailMail({}).find(m) is None
    assert server.queries == []  # no need to search


def test_a_sent_draft_is_found_without_the_search_index(server):
    m = prepared()
    pid = gmail.GmailMail({}).deliver(m)
    server.search_works = False  # however far behind it is
    assert gmail.GmailMail({}).find(m) == pid


def test_a_sent_draft_that_still_shows_as_a_draft_is_found_too(server):
    m = prepared()
    pid = gmail.GmailMail({}).deliver(m)
    server.drafts[m.draft_id] = {"thread": m.draft_thread_id, "raw": ""}  # a stale answer
    assert gmail.GmailMail({}).find(m) == pid


def test_a_draft_that_vanished_without_a_sent_copy_is_never_a_no(server):
    m = prepared()
    server.drafts.clear()  # someone deleted it in Gmail
    with pytest.raises(DraftGone, match="Sent folder"):
        gmail.GmailMail({}).find(m)


def test_another_message_in_the_thread_is_not_ours(server):
    m = prepared()
    server.drafts.clear()
    server.add_sent("X-Ops-Idempotency-Key: other\n\nhi", m.draft_thread_id)
    with pytest.raises(DraftGone):
        gmail.GmailMail({}).find(m)


@pytest.mark.parametrize("path", ["/drafts", "/threads", "/messages"])
def test_could_not_check_is_an_error_not_a_no(server, path):
    m = prepared()
    if path != "/drafts":
        server.drafts.clear()
    server.fault = lambda method, p: "before" if p.startswith(path) else None
    with pytest.raises(httpx.HTTPStatusError):
        gmail.GmailMail({}).find(m)


def test_an_email_sent_before_drafts_were_used_is_found_by_message_id(server):
    mid = server.add_sent("Message-ID: <ops-1@opsagent.mail>\n\nhi")
    assert gmail.GmailMail({}).find(MSG) == f"gmail:{mid}"


def test_or_by_our_header_among_many_whatever_the_subject(server):
    server.keeps_message_id = False
    for _ in range(40):
        server.add_sent("X-Ops-Idempotency-Key: other\n\nhi")
    mid = server.add_sent("X-Ops-Idempotency-Key: key1\n\nhi")
    assert gmail.GmailMail({}).find(MSG) == f"gmail:{mid}"
    assert "subject" not in server.queries[-1] and "to:d@x.example" in server.queries[-1]


# ---- through the outbox ----


@pytest.fixture
def send(server, demo_ws, monkeypatch):
    key = _approved(demo_ws)
    db.execute("UPDATE outbox SET channel='gmail' WHERE idempotency_key=%s", (key,))

    real_execute = db.execute  # the clock keeps working while a test breaks the database

    def later(seconds=4000):
        real_execute("UPDATE outbox SET last_attempt_at = last_attempt_at - make_interval(secs => %s) WHERE idempotency_key=%s", (seconds, key))

    def go():
        try:
            return outbox.send(key).status
        except Killed:
            return "killed"
        finally:
            later()

    go.key, go.row = key, lambda: _row(key)
    return go


class Killed(BaseException):
    """The process died: no handler runs."""


def test_one_approval_one_draft_one_email(server, send):
    assert [send(), send()] == ["sent", "already_sent"]
    assert len(server.sent) == 1 and server.drafts == {}
    assert server.calls[:2] == ["POST /drafts", "POST /drafts/send"]


def test_the_draft_id_is_stored_before_anything_is_sent(server, send):
    seen = []
    server.fault = lambda method, path: seen.append(send.row()["draft_id"]) if path == "/drafts/send" else None
    send()
    assert seen == ["d1"]


def test_if_the_draft_id_cannot_be_stored_nothing_is_sent(server, send, monkeypatch):
    real = db.execute
    monkeypatch.setattr(db, "execute", lambda sql, p=None: (_ for _ in ()).throw(RuntimeError("db")) if "SET draft_id" in sql else real(sql, p))
    assert send() == "retry_later" and server.sent == []


def test_a_worker_that_wakes_up_late_cannot_send_a_second_draft(server, send, monkeypatch):
    """Worker A saves a draft and stalls for minutes before storing its ID. B starts over and sends."""
    real = gmail.GmailMail.prepare
    stalled = []

    def stall(self, msg):
        ids = real(self, msg)
        if not stalled:
            stalled.append(ids[0])
            monkeypatch.setattr(kv, "lock", lambda *a, **k: nullcontext())  # A's lock has long expired
            db.execute("UPDATE outbox SET last_attempt_at = now() - interval '1 hour' WHERE idempotency_key=%s", (send.key,))
            assert outbox.send(send.key).status == "sent"  # B
        return ids

    monkeypatch.setattr(gmail.GmailMail, "prepare", stall)
    assert send() == "in_progress"
    assert len(server.sent) == 1 and stalled[0] not in server.drafts  # A cleaned up after itself


def test_a_deleted_draft_goes_to_a_person_and_their_retry_sends_once(server, send):
    server.fault = lambda method, path: "before" if path == "/drafts/send" else None
    assert send() == "retry_later"
    server.fault = None
    server.drafts.clear()
    assert [send() for _ in range(outbox.MAX_GONE_CHECKS)] == ["retry_later", "retry_later", "failed"]
    assert server.sent == [] and "Sent folder" in send.row()["last_error"]
    assert outbox.requeue_failed(send.key, "lead@x")
    assert [send(), send()] == ["sent", "already_sent"] and len(server.sent) == 1


def test_a_person_retrying_after_it_did_go_out_does_not_send_again(server, send):
    server.fault = lambda method, path: "after" if path == "/drafts/send" else "before" if path.startswith("/threads") else None
    server.search_works = False
    statuses = [send() for _ in range(outbox.MAX_CHECKS + 2)]
    assert statuses[-1] == "failed" and len(server.sent) == 1
    server.fault, server.search_works = None, True
    outbox.requeue_failed(send.key, "lead@x")
    assert send() == "reconciled" and len(server.sent) == 1


@pytest.mark.parametrize("seed", range(150))
def test_whatever_breaks_at_most_one_email_goes_out(server, send, monkeypatch, seed):
    """Random crashes, timeouts, outages and a dead search index, at every step. Then everything
    recovers, and the email is either sent exactly once or waiting for a person, never lost or doubled."""
    rnd = random.Random(seed)
    server.search_works = rnd.random() < 0.5

    def fault(method, path):
        roll = rnd.random()
        if roll < 0.12:
            raise Killed
        return "before" if roll < 0.30 else "after" if roll < 0.50 else None

    server.fault = fault
    real_store = db.execute

    def flaky_db(sql, p=None):
        if "UPDATE outbox" in sql and rnd.random() < 0.08:
            raise Killed
        return real_store(sql, p)

    monkeypatch.setattr(db, "execute", flaky_db)
    for _ in range(rnd.randint(1, 8)):
        send()
        assert len(server.sent) <= 1
    monkeypatch.setattr(db, "execute", real_store)
    server.fault = None
    for _ in range(12):
        if send() in ("sent", "reconciled", "already_sent", "failed"):
            break
    state = send.row()["state"]
    assert len(server.sent) <= 1 and state in ("sent", "failed")
    if state == "sent":
        assert len(server.sent) == 1
    else:  # a person presses Retry
        outbox.requeue_failed(send.key, "lead@x")
        server.search_works = True  # hours later, the index has caught up
        for _ in range(12):
            if send() in ("sent", "reconciled", "already_sent"):
                break
        assert send.row()["state"] == "sent" and len(server.sent) == 1


def test_without_the_new_permission_nothing_is_sent_and_the_reason_is_shown(server, send, monkeypatch):
    monkeypatch.setattr(google, "has_scope", lambda ws, scope: False)
    for _ in range(outbox.MAX_ATTEMPTS + 1):
        last = send()
    assert last == "failed" and server.sent == [] and "reconnect Gmail in /admin" in send.row()["last_error"]


@pytest.mark.parametrize("scope,ok", [(google.COMPOSE, True), (f"openid {google.COMPOSE} email", True),
                                      ("https://www.googleapis.com/auth/gmail.send", False), ("", False)])
def test_permission_is_read_from_what_google_granted(monkeypatch, scope, ok):
    monkeypatch.setattr(google, "load_tokens", lambda ws: {"scope": scope})
    assert google.has_scope({}, google.COMPOSE) is ok
    assert google.COMPOSE in google.SCOPES


def test_the_admin_page_asks_to_reconnect_an_old_connection(demo_ws, monkeypatch):
    from fastapi.testclient import TestClient

    from opsagent.api import admin
    from opsagent.api import app as api
    from opsagent.security import guard

    monkeypatch.setattr(admin, "REAL_WS", demo_ws)
    db.execute("UPDATE workspaces SET tokens_enc='x' WHERE id=%s", (demo_ws,))
    api.app.dependency_overrides[guard.lead_email] = lambda: "lead@x"
    try:
        for granted in (False, True):
            monkeypatch.setattr(google, "has_scope", lambda ws, scope, g=granted: g)
            r = TestClient(api.app).get("/api/admin/workspace").json()
            assert (r["gmail_connected"], r["gmail_reconnect"]) == (granted, not granted)
    finally:
        api.app.dependency_overrides.clear()


def test_an_attempt_is_over_before_not_found_is_believed():
    import inspect

    src = inspect.getsource(google.client)
    assert "httpx.Timeout(20, connect=5)" in src  # at most connect + write + read + pool, far below:
    assert gmail.GmailMail.SEARCH_SETTLE_S >= 2 * (5 + 20 + 20 + 5)
