"""Today is the agency's today, and a note reaches the ops lead."""

from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from opsagent import db, runs, workspace
from opsagent.api import admin
from opsagent.api import app as api
from opsagent.graph.graph import insert_proposal
from opsagent.models import Context, EmailMessage, EmailThread, Person, ProposalDraft
from opsagent.outbox import service as outbox
from opsagent.security import guard
from opsagent.tools.agent_tools import client_questions
from tests.test_background_runs import FakeSchedules

LATE_EVENING_UTC = datetime(2026, 11, 29, 23, 30, tzinfo=UTC)


@pytest.fixture
def clock(monkeypatch):
    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return LATE_EVENING_UTC.astimezone(tz)

    monkeypatch.setattr(workspace, "datetime", Now)


@pytest.mark.parametrize("tz,day", [("UTC", 29), ("Africa/Cairo", 30), ("Asia/Tokyo", 30), ("America/New_York", 29)])
def test_today_depends_on_the_timezone(clock, tz, day):
    assert workspace.today(tz) == date(2026, 11, day)


def test_a_run_uses_its_workspaces_day(clock, demo_ws):
    def run_day():
        return runs.summary(runs.create_run(demo_ws, "schedule"))["as_of"]

    assert run_day() == "2026-11-29"
    db.execute("UPDATE workspaces SET settings = settings || %s WHERE id=%s", (db.jsonb({"timezone": "Africa/Cairo"}), demo_ws))
    assert run_day() == "2026-11-30"


@pytest.mark.parametrize("tz", ["", None, "Nowhere/City", "../../etc/passwd", "/etc/passwd", "Europe/../Berlin", "A" * 65, "Europe/Berlin\n",
                                "Europe", "localtime/x", "Europe/Berlin\x00"])
def test_a_bad_timezone_is_refused_and_reads_as_utc(tz):
    assert workspace.valid_timezone(tz) is False
    assert workspace.timezone_of({"settings": {"timezone": tz}}) == "UTC"


@pytest.mark.parametrize("header,day", [("Asia/Tokyo", "2026-11-30"), ("America/New_York", "2026-11-29"), ("x" * 500, "2026-11-29"), ("", "2026-11-29")])
def test_a_visitor_sees_and_runs_on_their_own_day(clock, demo_ws, monkeypatch, header, day):
    api.app.dependency_overrides[guard.demo_workspace] = lambda: demo_ws
    monkeypatch.setattr(guard, "reserve_budget", lambda: False)
    web = TestClient(api.app, headers={"x-timezone": header})
    try:
        assert web.get("/api/demo/state").json()["today"] == day
        with web.stream("POST", "/api/demo/runs", json={}) as r:
            list(r.iter_lines())
        assert web.get("/api/demo/state").json()["latest_run"]["as_of"] == day
    finally:
        api.app.dependency_overrides.clear()


def test_the_recorded_fallback_keeps_the_visitors_day(demo_ws, monkeypatch):
    from opsagent.graph import graph

    monkeypatch.setattr(graph, "_invoke_with_fallbacks", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
    run_id = runs.create_run(demo_ws, "web", date(2027, 1, 5))
    assert list(api.demo_events(demo_ws, run_id, live=True))[-1]["as_of"] == "2027-01-05"


def test_message_days_are_local():
    def age(tz):
        msg = EmailMessage(sender="D", sender_email="d@x", sent_at=LATE_EVENING_UTC, body="Where are we?")
        ctx = Context(workspace_id="w", as_of=date(2026, 11, 30), rows=[], timezone=tz,
                      threads=[EmailThread(id="t", subject="s", messages=[msg])], people=[Person(name="D", email="d@x", role="client")])
        return client_questions(ctx)[0]["days_ago"]

    assert age("UTC") == 1 and age("Africa/Cairo") == 0


# ---- the lead's settings ----


@pytest.fixture
def lead(demo_ws, monkeypatch):
    import qstash

    f = FakeSchedules()
    f.made = []
    make = f.create_json
    f.create_json = lambda **k: (f.made.append(k["cron"]) if not f.fail else None, make(**k))[1]
    monkeypatch.setattr(qstash, "QStash", lambda *a, **k: type("C", (), {"schedule": f})())
    monkeypatch.setattr(admin, "REAL_WS", demo_ws)
    db.execute("UPDATE workspaces SET schedule_cron='0 8 * * *', settings = settings || %s WHERE id=%s",
               (db.jsonb({"qstash_schedule_id": "old"}), demo_ws))
    api.app.dependency_overrides[guard.lead_email] = lambda: "lead@x"
    c = TestClient(api.app, raise_server_exceptions=False)
    c.schedules = f
    yield c
    api.app.dependency_overrides.clear()


def test_the_schedule_runs_in_the_agencys_timezone(lead, demo_ws):
    assert lead.post("/api/admin/workspace", json={"timezone": "Africa/Cairo"}).status_code == 200
    assert lead.schedules.made == ["CRON_TZ=Africa/Cairo 0 8 * * *"] and lead.schedules.live == {"new"}
    ws = workspace.get(demo_ws)
    assert ws["schedule_cron"] == "0 8 * * *" and workspace.timezone_of(ws) == "Africa/Cairo"
    lead.post("/api/admin/workspace", json={"timezone": "Africa/Cairo", "schedule_cron": "0 8 * * *"})
    assert len(lead.schedules.made) == 1


def test_saving_an_existing_schedule_unchanged_leaves_it_alone(lead):
    lead.post("/api/admin/workspace", json={"timezone": "UTC", "schedule_cron": "0 8 * * *"})
    assert lead.schedules.made == [] and lead.schedules.live == {"old"}


def test_a_failed_schedule_update_is_tried_again_on_the_next_save(lead):
    lead.schedules.fail = True
    assert lead.post("/api/admin/workspace", json={"timezone": "Africa/Cairo"}).status_code == 400
    lead.schedules.fail = False
    assert lead.post("/api/admin/workspace", json={"timezone": "Africa/Cairo"}).status_code == 200
    assert lead.schedules.made == ["CRON_TZ=Africa/Cairo 0 8 * * *"]


@pytest.mark.parametrize("body", [{"timezone": "Mars/Base", "agency_name": "New"}, {"schedule_cron": "CRON_TZ=Asia/Tokyo 0 8 * * *"}])
def test_a_timezone_in_the_wrong_place_or_form_is_refused(lead, demo_ws, body):
    r = lead.post("/api/admin/workspace", json=body)
    assert r.status_code == 400 and "timezone" in r.json()["detail"]
    assert lead.schedules.live == {"old"} and workspace.get(demo_ws)["settings"].get("agency_name") != "New"


# ---- notes ----


def _approved_note(ws, actor="someone"):
    run_id = runs.create_run(ws, "eval")
    d = ProposalDraft(kind="task_note", task_ids=["T-1"], subject="Note: T-1", body="T-1 has no owner. Please assign one.", reason="r")
    insert_proposal(run_id, ws, "p_" + run_id, d)
    p = db.fetchone("SELECT * FROM proposals WHERE id=%s", ("p_" + run_id,))
    key = outbox.enqueue(p, workspace.get(ws), actor)
    return db.fetchone("SELECT * FROM outbox WHERE idempotency_key=%s", (key,))


def test_a_real_note_is_emailed_to_the_ops_lead(demo_ws):
    db.execute("UPDATE workspaces SET kind='real' WHERE id=%s", (demo_ws,))
    o = _approved_note(demo_ws)
    assert (o["channel"], o["to_email"]) == ("gmail", "lead@sample-studio.example")


def test_with_several_leads_the_one_who_approved_gets_it(demo_ws):
    db.execute("UPDATE workspaces SET kind='real' WHERE id=%s", (demo_ws,))
    db.execute("INSERT INTO people (workspace_id, name, email, role) VALUES (%s,'Demo Supervisor','supervisor@x.example','ops_lead')", (demo_ws,))
    assert _approved_note(demo_ws, "Supervisor@x.example")["to_email"] == "supervisor@x.example"
    assert _approved_note(demo_ws, "Demo Lead (Slack U1)")["to_email"] == "lead@sample-studio.example"


def test_a_note_only_ever_goes_to_an_ops_lead(demo_ws):
    db.execute("UPDATE workspaces SET kind='real' WHERE id=%s", (demo_ws,))
    assert _approved_note(demo_ws, "customer@example-coffee.example")["to_email"] == "lead@sample-studio.example"


def test_without_a_lead_address_the_note_is_kept_in_the_log(demo_ws):
    db.execute("UPDATE workspaces SET kind='real' WHERE id=%s", (demo_ws,))
    db.execute("UPDATE people SET email='' WHERE workspace_id=%s AND role='ops_lead'", (demo_ws,))
    o = _approved_note(demo_ws)
    assert (o["channel"], o["to_email"]) == ("note", None)
    assert outbox.send(o["idempotency_key"]).status == "sent"


def test_demo_notes_never_leave_the_system(demo_ws):
    assert _approved_note(demo_ws)["channel"] == "note"
