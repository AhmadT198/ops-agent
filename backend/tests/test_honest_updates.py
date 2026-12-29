"""A client update may only say what the tracker says, and has to admit what is late."""

from datetime import UTC, date, datetime

import pytest

from evals.record_demo import with_offsets
from opsagent import cassette, db, runs
from opsagent.graph import graph
from opsagent.models import Context, EmailMessage, EmailThread, Person, TrackerRow
from opsagent.tools.agent_tools import ToneError, unsupported_claims, validate_draft
from opsagent.tools.normalize import normalize_rows

TODAY = date(2026, 11, 28)
PEOPLE = [Person(name="Demo Customer", email="d@x.example", role="client"), Person(name="Demo Developer", email="s@x.example")]


def claims(body, *rows, ids=("T-1",), kind="stakeholder_update"):
    rows = rows or ({"ID": "T-1", "Task": "Homepage", "Owner": "Demo Developer", "Due": "2026-11-20", "Status": "in progress"},)
    rs = [TrackerRow(row=i, cells=c) for i, c in enumerate(rows, start=2)]
    ctx = Context(workspace_id="w", as_of=TODAY, rows=rs, threads=[], people=PEOPLE)
    return unsupported_claims(kind, body, list(ids), ctx, normalize_rows(rs, PEOPLE, TODAY))


@pytest.mark.parametrize("body", [
    "We are making great progress. The homepage, due Fri 20 Nov, is late.",
    "The homepage was due Fri 20 Nov and is wrapping up.",
    "The homepage was due Fri 20 Nov, but we are on track.",
    "The homepage was due Fri 20 Nov. Demo Developer is finishing it.",
    "The homepage was due Fri 20 Nov and is almost done.",
    "The homepage is late. We will have everything ready for your board meeting.",
    "The homepage is late but it will be ready by Thursday.",
    "The homepage is late. We'll deliver it on Monday.",
    "The homepage is late. We’ll be done by then.",
    "The homepage is late, rest assured it's coming.",
    "The homepage due Fri 20 Nov is in progress.",  # leaves out that this is late
    "All good here!",
])
def test_overselling_is_caught(body):
    assert claims(body)


@pytest.mark.parametrize("body", [
    "The homepage was due Fri 20 Nov and is now late. I'm asking Demo Developer for a new date and will share it as soon as I have it.",
    "The homepage is 8 days overdue. Could you send the prices? I'll update you once I hear back.",
    "The homepage has slipped past its Fri 20 Nov date. We will confirm a new date with you.",
    "The homepage (originally due Fri 20 Nov) is still in progress.",
    "The menu sign-off was due Thu 26 Nov and is still waiting on your prices.",
])
def test_plain_updates_pass(body):
    assert claims(body) == []


def test_what_the_tracker_says_may_be_repeated():
    row = {"ID": "T-1", "Task": "Homepage", "Owner": "Demo Developer", "Due": "2026-11-20", "Status": "Almost done"}
    assert claims("The homepage was due Fri 20 Nov and is almost done.", row) == []


def test_on_track_is_fine_when_nothing_is_late_but_a_promise_is_not():
    row = {"ID": "T-1", "Task": "Homepage", "Owner": "Demo Developer", "Due": "2026-12-01", "Status": "in progress"}
    assert claims("The homepage is on track for Tue 1 Dec.", row) == []
    assert claims("The homepage will be ready on Tue 1 Dec.", row)


def test_only_client_updates_are_checked():
    assert claims("Great progress, almost done!", kind="followup_email") == []


BAD = "Hi Demo Customer,\n\nWe are making great progress and it is all wrapping up nicely.\n\nBest,\nDemo Lead"
GOOD = "Hi Demo Customer,\n\nThe hero copy and the photos are late, and the menu page is waiting on your prices. I'm asking for new dates.\n\nDemo Lead"
IDS = ["T-101", "T-102", "T-103"]


def _run(demo_ws, monkeypatch, bodies):
    """The recorded run, with the client update written `bodies` in turn."""
    from langchain_core.messages import AIMessage

    def scripted(state):
        n = state["steps"]
        msgs = cassette.load("demo", date.fromisoformat(state["as_of"]))
        first = next(m for m in msgs if any(t["name"] == "draft_followup_email" for t in m.tool_calls))
        calls = [t for t in first.tool_calls if t["name"] == "draft_followup_email"] if n == 0 else []
        if n < len(bodies):
            calls.append({"name": "draft_stakeholder_update", "id": f"u{n}", "args": {
                "to_name": "Demo Customer", "task_ids": IDS, "subject": "Update", "body": bodies[n], "reason": "Asked."}})
        return AIMessage("" if calls else "Done.", tool_calls=calls), "m"

    monkeypatch.setattr(graph, "_next_message", scripted)
    run_id = runs.create_run(demo_ws, "replay")
    runs.execute_run(run_id)
    return db.fetchall("SELECT * FROM proposals WHERE run_id=%s AND kind='stakeholder_update'", (run_id,))


def test_the_model_gets_to_rewrite_an_overselling_update(demo_ws, monkeypatch):
    (p,) = _run(demo_ws, monkeypatch, [BAD, GOOD])
    assert p["body_current"] == GOOD and p["reason"] == "Asked."


def test_a_model_that_keeps_overselling_cannot_silence_the_reply_but_the_approver_is_warned(demo_ws, monkeypatch):
    (p,) = _run(demo_ws, monkeypatch, [BAD, BAD, BAD])
    assert p["reason"].startswith("Check before sending:") and '"great progress"' in p["reason"].split("\n")[0]
    assert p["reason"].endswith("\nAsked.")  # the warning is a line of its own, so the card can set it apart


def test_validate_draft_names_the_problem():
    rs = [TrackerRow(row=2, cells={"ID": "T-1", "Task": "X", "Owner": "Demo Developer", "Due": "2026-11-20"})]
    asked = EmailMessage(sender="Demo Customer", sender_email="d@x.example", to=[], sent_at=datetime(2026, 11, 27, tzinfo=UTC), body="Where are we?")
    ctx = Context(workspace_id="w", as_of=TODAY, rows=rs, threads=[EmailThread(id="t", subject="s", messages=[asked])], people=PEOPLE)
    args = {"task_ids": ["T-1"], "to_name": "Demo Customer", "subject": "S", "body": BAD, "reason": "r"}
    with pytest.raises(ToneError, match="doesn't say that T-1 is late"):
        validate_draft("draft_stakeholder_update", args, ctx, normalize_rows(rs, PEOPLE, TODAY))


def test_every_recording_is_honest():
    """Evals replay recordings, so a dishonest one would make the check above pass for nothing."""
    from evals import runner

    for s in runner.load_scenarios(None):
        if s["type"] == "llm":
            fails, _ = runner.run_llm(s, "replay")
            assert fails == [], s["id"]


def test_recorded_dates_become_offsets():
    t = with_offsets("Due Mon 23 Nov, Wed Dec 02, December 4 and 2026-11-26. Not 23 Novembers or x2026-11-26.", TODAY)
    assert t == "Due {{-5|%a %-d %b}}, {{4|%a %b %d}}, {{6|%B %-d}} and {{-2|%Y-%m-%d}}. Not 23 Novembers or x2026-11-26."
    assert cassette.render_dates(t, TODAY).startswith("Due Mon 23 Nov, Wed Dec 02, December 4 and 2026-11-26.")


def test_a_long_warning_is_never_cut_and_stays_on_one_line(demo_ws, monkeypatch):
    claims = [f'it says "claim {i}",\nwhich the tracker doesn\'t' for i in range(12)]
    monkeypatch.setattr("opsagent.tools.agent_tools.unsupported_claims", lambda *a, **k: claims)
    (p,) = _run(demo_ws, monkeypatch, [BAD, BAD, BAD])
    warning, reason = p["reason"].split("\n")
    assert "claim 0" in warning and "claim 11" in warning and reason == "Asked."


def test_a_rewrite_is_one_plain_line_in_the_run(demo_ws, monkeypatch):
    (p,) = _run(demo_ws, monkeypatch, [BAD, GOOD])
    rows = db.fetchall("SELECT label, output FROM trace_events WHERE run_id=%s AND kind='error'", (p["run_id"],))
    assert len(rows) == 1 and rows[0]["label"].startswith('Rejected draft: it says "great progress", which the tracker doesn\'t; ')
    assert rows[0]["label"].endswith("are late. The agent is rewriting it")
    assert "Say plainly what is late" in rows[0]["output"]["error"]  # what the model was told is kept
