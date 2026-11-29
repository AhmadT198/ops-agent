"""Gmail, against a fake server: reading mail as a person would, and finding earlier sends."""

import base64
from datetime import UTC, datetime

import httpx
import pytest

from opsagent.connectors import gmail, google
from opsagent.connectors.mail import OutgoingMessage


def b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def part(mime, text):
    return {"mimeType": mime, "body": {"data": b64(text)}}


@pytest.mark.parametrize("payload,expected", [
    (part("text/plain", "Hello\n\nOn Mon, Dana wrote:\n> old"), "Hello"),
    (part("text/html", "<style>p{}</style><p>Where are we?</p><div>Dana</div>"), "Where are we?\n\nDana"),
    ({"mimeType": "multipart/alternative", "parts": [part("text/plain", " "), part("text/html", "<p>Real text</p>")]}, "Real text"),
    (part("text/html", "<p>New</p><blockquote><p>Old</p><blockquote>Older</blockquote></blockquote><p>Below</p>"), "New\n\nBelow"),
    (part("text/plain", "On Mon, 23 Nov 2026 at 09:30, Jordan <j@x.example>\nwrote:\n> When?\n\nBy Friday, I promise."), "By Friday, I promise."),
    (part("text/plain", "Sure.\n-----Original Message-----\nFrom: x\nold text"), "Sure."),
    (part("text/plain", "On Friday we launch.\nOn it!"), "On Friday we launch.\nOn it!"),
    ({"mimeType": "multipart/mixed", "parts": []}, ""),
])
def test_body_text(payload, expected):
    assert gmail._body_text(payload) == expected


MSG = OutgoingMessage(workspace_id="w", idempotency_key="key1", message_id="<ops-1@opsagent.mail>", to_email="d@x.example",
                      subject='Re: "Launch" plans (v2)', body="Hi", channel="gmail",
                      started_at=datetime(2026, 11, 28, 9, 0, tzinfo=UTC))


@pytest.fixture
def server(monkeypatch):
    """`mail`: what is in Sent, as (id, headers). `by_id`: does Gmail keep our Message-ID?"""

    class S:
        mail, by_id, down, queries, raw = [], False, False, [], None

        def handle(self, req):
            if self.down:
                return httpx.Response(503)
            if req.method == "POST":
                self.raw = base64.urlsafe_b64decode(__import__("json").loads(req.content)["raw"]).decode()
                return httpx.Response(200, json={"id": "new"})
            if req.url.path.endswith("/messages"):
                q = req.url.params["q"]
                self.queries.append(q)
                if "rfc822msgid" in q:
                    hits = self.mail[:1] if self.by_id else []
                else:
                    hits = self.mail[: int(req.url.params["maxResults"])]
                return httpx.Response(200, json={"messages": [{"id": i} for i, _ in hits]} if hits else {})
            mid = req.url.path.rsplit("/", 1)[1]
            hdrs = dict(self.mail)[mid]
            return httpx.Response(200, json={"payload": {"headers": [{"name": k, "value": v} for k, v in hdrs.items()]}})

    s = S()
    s.mail, s.queries = [], []
    monkeypatch.setattr(google, "client", lambda ws: httpx.Client(transport=httpx.MockTransport(s.handle)))
    return s


def test_deliver_carries_the_identifiers_that_make_a_retry_safe(server):
    assert gmail.GmailMail({}).deliver(MSG) == "gmail:new"
    assert "Message-ID: <ops-1@opsagent.mail>" in server.raw and "X-Ops-Idempotency-Key: key1" in server.raw


def test_a_line_break_in_the_subject_cannot_stop_or_split_the_email(server):
    from dataclasses import replace

    gmail.GmailMail({}).deliver(replace(MSG, subject="Plans\r\nBcc: e@x.example"))
    assert "Subject: Plans Bcc: e@x.example" in server.raw and "\nBcc:" not in server.raw


def test_find_by_message_id(server):
    server.mail, server.by_id = [("m1", {})], True
    assert gmail.GmailMail({}).find(MSG) == "gmail:m1"


def test_find_by_our_header_when_gmail_replaced_the_message_id(server):
    server.mail = [("m1", {"X-Ops-Idempotency-Key": "other"}), ("m2", {"x-ops-idempotency-key": "key1"})]
    assert gmail.GmailMail({}).find(MSG) == "gmail:m2"


def test_a_subject_with_quotes_cannot_hide_an_earlier_send(server):
    gmail.GmailMail({}).find(MSG)
    assert "subject" not in server.queries[1] and "to:d@x.example" in server.queries[1]


def test_an_earlier_send_is_found_among_many(server):
    server.mail = [(f"m{i}", {"X-Ops-Idempotency-Key": "other"}) for i in range(40)] + [("mine", {"X-Ops-Idempotency-Key": "key1"})]
    assert gmail.GmailMail({}).find(MSG) == "gmail:mine"


def test_not_found_and_could_not_check_are_different(server):
    assert gmail.GmailMail({}).find(MSG) is None
    server.down = True
    with pytest.raises(httpx.HTTPStatusError):
        gmail.GmailMail({}).find(MSG)


def test_an_attempt_is_over_before_not_found_is_believed():
    import inspect

    src = inspect.getsource(google.client)
    assert "httpx.Timeout(20, connect=5)" in src  # at most connect + write + read + pool, far below:
    assert gmail.GmailMail.SEARCH_SETTLE_S >= 2 * (5 + 20 + 20 + 5)
