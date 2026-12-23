"""Missing configuration closes doors. Nothing here may be open just because a variable is unset."""

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeTimedSerializer

from opsagent import db, kv, runs, workspace
from opsagent.api import admin
from opsagent.api import app as api
from opsagent.config import DEFAULT_SESSION_SECRET, QSTASH_DEV_KEYS, Settings, UnsafeConfig, get_settings
from opsagent.connectors import google
from opsagent.security import guard

client = TestClient(api.app, raise_server_exceptions=False, follow_redirects=False)

GOOD = dict(env="prod", session_secret="s" * 32, cron_secret="c" * 24, turnstile_secret_key="t",
            qstash_current_signing_key="sig_a", qstash_next_signing_key="sig_b")


@pytest.fixture
def settings(monkeypatch):
    """Change settings for one test."""
    return lambda **kw: [monkeypatch.setattr(get_settings(), k, v) for k, v in kw.items()]


def test_prod_starts_with_real_secrets():
    Settings(**GOOD).require_safe()


@pytest.mark.parametrize("bad", [
    {"session_secret": ""}, {"session_secret": DEFAULT_SESSION_SECRET}, {"session_secret": "short"}, {"cron_secret": ""},
    {"turnstile_secret_key": ""}, {"qstash_current_signing_key": ""}, {"qstash_next_signing_key": sorted(QSTASH_DEV_KEYS)[0]},
])
def test_prod_refuses_to_start_with_missing_or_public_secrets(bad):
    with pytest.raises(UnsafeConfig):
        Settings(**{**GOOD, **bad}).require_safe()


@pytest.mark.parametrize("platform", ["VERCEL", "K_SERVICE"])
def test_forgetting_env_prod_on_a_host_does_not_switch_the_checks_off(monkeypatch, platform):
    monkeypatch.setenv(platform, "1")
    with pytest.raises(UnsafeConfig):
        Settings(env="dev").require_safe()


def test_refusal_never_prints_a_secret():
    with pytest.raises(UnsafeConfig) as e:
        Settings(**{**GOOD, "session_secret": "hunter2", "cron_secret": ""}).require_safe()
    assert "hunter2" not in str(e.value)


@pytest.mark.parametrize("known", ["", DEFAULT_SESSION_SECRET])
def test_a_lead_cookie_signed_with_a_known_secret_is_refused(settings, known):
    settings(session_secret=known, ops_lead_emails="lead@x.example")
    forged = URLSafeTimedSerializer(known, salt="lead").dumps("lead@x.example")
    assert client.get("/api/admin/workspace", cookies={guard.LEAD_COOKIE: forged}).status_code == 401


def test_local_session_secret_survives_a_restart(settings):
    from opsagent import config

    settings(session_secret="")
    first = get_settings().signing_secret
    config._dev_secret.cache_clear()
    assert get_settings().signing_secret == first and len(first) >= 32


@pytest.mark.parametrize("path", ["/api/cron/nightly-reset", "/api/cron/sweep"])
def test_scheduled_jobs_are_closed_without_the_secret(settings, path):
    settings(cron_secret="")
    assert client.post(path).status_code == 503
    assert client.post(path, headers={"authorization": "Bearer "}).status_code == 503
    settings(cron_secret="the-secret")
    assert client.post(path).status_code == 401
    assert client.post(path, headers={"authorization": "Bearer wrong"}).status_code == 401


def test_sweep_accepts_the_cron_secret_and_rejects_a_bad_signature(settings):
    settings(cron_secret="the-secret", qstash_current_signing_key="sig_a", qstash_next_signing_key="sig_b")
    assert client.post("/api/cron/sweep", headers={"authorization": "Bearer the-secret"}).status_code == 200
    assert client.post("/api/cron/sweep", headers={"upstash-signature": "made.up.signature"}).status_code == 401


@pytest.mark.parametrize("path", ["/api/worker/send", "/api/scheduled/run", "/api/slack/jobs/run", "/api/slack/jobs/decision"])
def test_unsigned_jobs_are_refused_when_hosted(settings, monkeypatch, path):
    monkeypatch.setenv("VERCEL", "1")  # ENV was forgotten
    settings(qstash_current_signing_key="", qstash_next_signing_key="", env="dev")
    assert client.post(path, json={"key": "x"}).status_code == 500


# ---- visitors ----


def _cookie(ws_id):
    return {guard.DEMO_COOKIE: guard._signer("demo").dumps(ws_id)}


def test_a_visitor_cookie_only_opens_a_demo_sandbox(demo_ws):
    db.execute("UPDATE workspaces SET kind='real' WHERE id=%s", (demo_ws,))
    got = client.get("/api/demo/state", cookies=_cookie(demo_ws)).json()["workspace_id"]
    assert got != demo_ws
    workspace.reset(got)


def test_one_address_cannot_create_unlimited_sandboxes(monkeypatch, settings):
    monkeypatch.setattr(guard.get_settings(), "new_sandboxes_per_ip_per_hour", 2)
    monkeypatch.setattr(guard, "client_ip", lambda r: workspace_ip)
    workspace_ip = workspace.new_id("ip")
    codes = []
    for _ in range(4):
        r = TestClient(api.app).get("/api/demo/state")
        codes.append(r.status_code)
        if r.status_code == 200:
            workspace.reset(r.json()["workspace_id"])
    assert codes == [200, 200, 429, 429]


def test_the_forwarded_header_is_only_trusted_behind_a_platform(monkeypatch):
    class R:
        headers = {"x-forwarded-for": "6.6.6.6, 10.0.0.1"}

        class client:
            host = "127.0.0.1"

    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)
    assert guard.client_ip(R) == "127.0.0.1"
    monkeypatch.setenv("VERCEL", "1")
    assert guard.client_ip(R) == "6.6.6.6"  # Vercel overwrites whatever the client sent
    monkeypatch.delenv("VERCEL")
    monkeypatch.setenv("K_SERVICE", "x")
    assert guard.client_ip(R) == "10.0.0.1"


def test_a_refused_run_does_not_use_up_the_human_check(settings, monkeypatch, demo_ws):
    settings(turnstile_secret_key="t", demo_runs_per_ip_per_hour=0)
    used = []
    monkeypatch.setattr(guard, "verify_turnstile", lambda token, ip: used.append(token))
    r = client.post("/api/demo/runs", json={"turnstile_token": "tok"}, cookies=_cookie(demo_ws))
    assert r.status_code == 429 and used == []


def test_a_first_run_keeps_the_sandbox_it_ran_in(settings, monkeypatch):
    settings(daily_llm_request_budget=0)
    fresh = TestClient(api.app)
    with fresh.stream("POST", "/api/demo/runs", json={}) as r:
        for _ in r.iter_lines():
            pass
    state = fresh.get("/api/demo/state").json()
    assert state["latest_run"]["drafted"] == 3
    workspace.reset(state["workspace_id"])


@pytest.fixture
def budget(settings):
    key = guard._budget_key()
    before = kv.redis().get(key)
    kv.redis().delete(key)
    settings(daily_llm_request_budget=10)
    yield lambda: int(kv.redis().get(key) or 0)
    kv.redis().set(key, before or 0)


def test_budget_is_reserved_in_one_step(budget):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(8) as ex:
        got = list(ex.map(lambda _: guard.reserve_budget(), range(8)))
    assert got.count(True) == 2 and budget() == 10  # 10 requests a day, 5 a run


def test_closing_the_page_mid_run_still_counts(demo_ws, budget, monkeypatch):
    run_id = runs.create_run(demo_ws, "web")

    def slow(rid, *a, **k):
        yield {"type": "run"}
        db.execute("UPDATE runs SET llm_calls=3 WHERE id=%s", (rid,))
        yield {"type": "trace"}

    monkeypatch.setattr(runs, "stream_run", slow)
    guard.reserve_budget()
    stream = api.demo_events(demo_ws, run_id, live=True)
    next(stream), next(stream)
    stream.close()
    assert budget() == 3


def test_resetting_mid_run_keeps_the_reservation(demo_ws, budget):
    run_id = runs.create_run(demo_ws, "web")
    guard.reserve_budget()
    workspace.reset(demo_ws)
    guard.settle_run(run_id)
    assert budget() == guard.RUN_COST_ESTIMATE


# ---- cleanup ----


def test_nightly_reset_leaves_sandboxes_in_use_and_takes_checkpoints_with_it(settings):
    settings(cron_secret="the-secret")
    old, used = workspace.new_id("test"), workspace.new_id("test")
    rid = {}
    for ws in (old, used):
        workspace.ensure_fixture_workspace(ws)
        rid[ws] = runs.create_run(ws, "replay")
        runs.execute_run(rid[ws], "replay", "demo")
        db.execute("UPDATE workspaces SET created_at = now() - interval '3 days' WHERE id=%s", (ws,))
    db.execute("UPDATE runs SET started_at = now() - interval '2 days' WHERE workspace_id=%s", (old,))

    def checkpoints(ws):
        return db.fetchone("SELECT COUNT(*) AS n FROM checkpoints WHERE thread_id=%s", (rid[ws],))["n"]

    assert checkpoints(old) and checkpoints(used)
    r = client.post("/api/cron/nightly-reset", headers={"authorization": "Bearer the-secret"})
    assert r.status_code == 200
    assert workspace.get(old) is None and checkpoints(old) == 0
    assert workspace.get(used) and checkpoints(used)
    workspace.reset(used)
    assert checkpoints(used) == 0


# ---- the ops lead's sign-in ----


@pytest.fixture
def oauth(settings, monkeypatch, demo_ws):
    settings(google_oauth_client_id="id", ops_lead_emails="lead@x.example")
    monkeypatch.setattr(admin, "REAL_WS", demo_ws)
    monkeypatch.setattr(google, "exchange_code", lambda code, uri: {"access_token": "a"})
    monkeypatch.setattr(google, "userinfo", lambda t: {"email": "lead@x.example"})


def _start():
    from urllib.parse import parse_qs, urlparse

    r = client.get("/api/auth/google/start")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    cookie = {admin.STATE_COOKIE: r.cookies[admin.STATE_COOKIE]}
    client.cookies.clear()
    return state, cookie


def test_sign_in_finishes_only_in_the_browser_that_started_it(oauth):
    state, cookie = _start()
    _, other = _start()
    url = f"/api/auth/google/callback?code=c&state={state}"
    assert client.get(url).status_code == 400
    assert client.get(url, cookies=other).status_code == 400
    r = client.get(url, cookies=cookie)
    assert r.status_code == 303 and guard.LEAD_COOKIE in r.headers["set-cookie"]
    client.cookies.clear()


# ---- the recorded run, for visitors whose bot check doesn't pass ----


@pytest.fixture
def visitor(settings, monkeypatch):
    """A browser without a passed check, on a site that has one. Any live run or Cloudflare call is a failure."""
    settings(turnstile_secret_key="t")

    def never(*_a, **_k):
        raise AssertionError("a recorded run must not get here")

    monkeypatch.setattr(guard, "reserve_budget", never)
    monkeypatch.setattr(guard.httpx, "post", never)
    c = TestClient(api.app, raise_server_exceptions=False, follow_redirects=False, base_url="https://testserver")
    yield c
    c.post("/api/demo/reset")


def test_the_recorded_run_needs_no_bot_check_and_costs_no_ai(visitor):
    r = visitor.post("/api/demo/runs", json={"recorded": True})
    assert r.status_code == 200 and api.RECORDED_NOTICE in r.text and '"drafted": 3' in r.text
    assert "budget is used up" not in r.text  # that would be untrue


def test_a_recorded_run_does_not_count_as_passing_the_check(visitor):
    r = visitor.post("/api/demo/runs", json={"recorded": True, "turnstile_token": "anything"})
    assert guard.HUMAN_COOKIE not in r.cookies and guard.HUMAN_COOKIE not in visitor.cookies
    assert visitor.post("/api/demo/runs", json={}).status_code == 400
    assert visitor.get("/api/demo/state").json()["human_verified"] is False


@pytest.mark.parametrize("body", [{}, {"recorded": False}, {"recorded": None}, {"recorded": "maybe"}, {"turnstile_token": ""}])
def test_every_other_run_still_needs_the_check(visitor, body):
    assert visitor.post("/api/demo/runs", json=body).status_code in (400, 422)


def test_recorded_runs_count_against_the_visitors_hourly_limit(visitor, settings):
    settings(demo_runs_per_ip_per_hour=0)
    assert visitor.post("/api/demo/runs", json={"recorded": True}).status_code == 429


def test_recorded_runs_have_a_daily_ceiling_whatever_the_address(visitor, settings):
    settings(demo_recorded_runs_per_day=0)
    r = visitor.post("/api/demo/runs", json={"recorded": True})
    assert r.status_code == 429 and "recorded runs are used up" in r.json()["detail"]


def test_a_refused_visitor_does_not_use_up_the_daily_ceiling(visitor, settings, monkeypatch):
    settings(demo_runs_per_ip_per_hour=0)
    names = []
    real = kv.incr_window
    monkeypatch.setattr(kv, "incr_window", lambda n, w: names.append(n) or real(n, w))
    visitor.post("/api/demo/runs", json={"recorded": True})
    assert "recorded" not in names
