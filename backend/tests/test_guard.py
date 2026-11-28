"""A passed Turnstile check is remembered for an hour, per sandbox, because tokens are single-use."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response

from opsagent.config import get_settings
from opsagent.security import guard


def _req(cookies: dict[str, str]) -> SimpleNamespace:
    return SimpleNamespace(cookies=cookies)


@pytest.fixture
def turnstile_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "turnstile_secret_key", "test-secret")
    calls: list[str | None] = []

    def fake_verify(token, ip):
        calls.append(token)
        if token != "good":
            raise HTTPException(400, "Human check failed, please try again.")

    monkeypatch.setattr(guard, "verify_turnstile", fake_verify)
    return calls


def _cookie_from(resp: Response) -> str:
    header = resp.headers["set-cookie"]
    return header.split(";", 1)[0].split("=", 1)[1]


def test_first_run_needs_a_token_then_cookie_covers_the_next(turnstile_on):
    with pytest.raises(HTTPException):
        guard.require_human(None, _req({}), "ws1", "1.2.3.4")
    assert guard.require_human("good", _req({}), "ws1", "1.2.3.4") is True
    resp = Response()
    guard.set_human(resp, "ws1")
    cookie = _cookie_from(resp)
    # second run: no token, no siteverify call
    assert guard.require_human(None, _req({guard.HUMAN_COOKIE: cookie}), "ws1", "1.2.3.4") is False
    assert turnstile_on == [None, "good"]


def test_cookie_is_bound_to_its_sandbox(turnstile_on):
    resp = Response()
    guard.set_human(resp, "ws1")
    cookie = _cookie_from(resp)
    assert not guard.passed_human_check(_req({guard.HUMAN_COOKIE: cookie}), "ws2")
    assert not guard.passed_human_check(_req({guard.HUMAN_COOKIE: "forged"}), "ws1")


def test_no_secret_means_no_check(monkeypatch):
    monkeypatch.setattr(get_settings(), "turnstile_secret_key", "")
    assert guard.require_human(None, _req({}), "ws1", "1.2.3.4") is False
