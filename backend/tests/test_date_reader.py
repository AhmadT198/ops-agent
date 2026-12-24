"""A model may pick among the dates in a cell, and nothing else. No model needed here: a pretend one answers."""

import time
from datetime import date, timedelta

import pytest
from langchain_core.messages import AIMessage

from opsagent import db, kv, llm, runs
from opsagent.config import get_settings
from opsagent.models import Context, Person, TrackerRow
from opsagent.tools import date_reader
from opsagent.tools.agent_tools import validate_draft
from opsagent.tools.normalize import normalize_rows

WED = date(2026, 12, 23)
MOVED = "was Dec 18, now Dec 28"


class Pretend:
    def __init__(self, *answers, error=None):
        self.answers, self.error, self.asked = answers, error, []

    def bind_tools(self, _tools):
        return self

    def invoke(self, prompt):
        self.asked.append(prompt)
        if self.error:
            raise self.error
        readings = [{"number": i, "due": a} for i, a in enumerate(self.answers, 1) if a is not None]
        return AIMessage("", tool_calls=[{"name": "report_deadlines", "args": {"readings": readings}, "id": "1"}],
                         usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})


@pytest.fixture
def models(monkeypatch):
    chain = []
    monkeypatch.setattr(llm, "model_chain", lambda s=None, spec="": [(f"m{i}", m) for i, m in enumerate(chain)])
    kept = {}
    fake = type("R", (), {"getex": lambda _, k, ex=None: kept.get(k), "set": lambda _, k, v, ex=None: kept.__setitem__(k, v)})()
    monkeypatch.setattr(kv, "redis", lambda: fake)
    return chain


def test_it_picks_one_of_the_dates_written_there(models):
    models.append(Pretend("2026-12-28"))
    picked, usage = date_reader.pick_dates([MOVED], WED)
    assert picked == {MOVED: date(2026, 12, 28)}
    assert usage == {"input_tokens": 10, "output_tokens": 5, "calls": 1}


@pytest.mark.parametrize("answer", ["2026-12-25", "2027-12-28", "unclear", "soon", ""])
def test_a_date_that_is_not_in_the_cell_is_refused(models, answer):
    models.append(Pretend(answer))
    assert date_reader.pick_dates([MOVED], WED)[0] == {}


@pytest.mark.parametrize("text", ["ASAP", "mid December", "Q1", "18", "5/11 or 6/11", "Dec 18?? or was it Dec 28", "aiming for Dec 28", "Dec 18 I think"])
def test_nothing_to_choose_from_or_a_question_is_never_asked(models, text):
    models.append(Pretend("2026-12-18"))
    assert date_reader.pick_dates([text], WED)[0] == {}
    assert models[0].asked == []


def test_the_same_text_keeps_its_answer_without_asking_again(models):
    models.append(Pretend("2026-12-28"))
    first = date_reader.pick_dates([MOVED], WED)[0]
    assert date_reader.pick_dates([MOVED], WED) == (first, {"input_tokens": 0, "output_tokens": 0, "calls": 0})
    assert len(models[0].asked) == 1


def test_no_answer_leaves_the_date_unread_and_is_not_remembered(models):
    models += [Pretend(error=TimeoutError()), Pretend(error=RuntimeError("quota"))]
    assert date_reader.pick_dates([MOVED], WED)[0] == {}
    models[:] = [Pretend(error=TimeoutError()), Pretend("2026-12-28")]
    assert date_reader.pick_dates([MOVED], WED)[0] == {MOVED: date(2026, 12, 28)}


def test_the_approver_is_told_that_ai_read_the_date():
    rows = [TrackerRow(row=2, cells={"ID": "T-1", "Task": "Photos", "Owner": "Demo Writer", "Due": "Dec 28, moved to Dec 18", "Status": "waiting"})]
    people = [Person(name="Demo Writer", email="p@x.example")]
    tasks = normalize_rows(rows, people, WED, picked={"Dec 28, moved to Dec 18": date(2026, 12, 18)})
    assert (tasks[0].days_overdue, tasks[0].due_by_ai) == (5, True)
    ctx = Context(workspace_id="w", as_of=WED, rows=rows, threads=[], people=people)
    d = validate_draft("draft_followup_email", {"to_name": "Demo Writer", "task_ids": ["T-1"], "subject": "Photos",
                       "body": "Hi Demo Writer, how are the photos going?", "reason": "It is late."}, ctx, tasks)
    assert d.reason == "Check the date: AI read “Dec 28, moved to Dec 18” as Fri 18 Dec (T-1).\nIt is late."


def _run(ws, monkeypatch, due, on):
    from opsagent.connectors import fixtures

    real = fixtures.render_rows

    def rows(spec, as_of):
        out = real(spec, as_of)
        next(r for r in out if r.cells["ID"] == "T-108").cells["Due"] = due
        return out

    monkeypatch.setattr(fixtures, "render_rows", rows)
    monkeypatch.setattr(get_settings(), "ai_date_reading", on)
    run_id = runs.create_run(ws, "web", WED)
    list(runs.stream_run(run_id, "replay", "demo"))
    return db.fetchall("SELECT * FROM proposals WHERE run_id=%s ORDER BY created_at", (run_id,))


def test_a_date_nobody_can_read_always_reaches_a_person(demo_ws, monkeypatch):
    props = _run(demo_ws, monkeypatch, MOVED, on=True)  # a recorded run never asks a model
    note = props[-1]
    assert len(props) == 4
    assert (note["kind"], note["task_ids"]) == ("task_note", ["T-108"])
    assert f"“{MOVED}”" in note["body_current"]


def test_the_demo_row_with_a_moved_date_is_read_in_the_recorded_run(demo_ws):
    run_id = runs.create_run(demo_ws, "web", WED)
    list(runs.stream_run(run_id, "replay", "demo"))
    out = db.fetchone("SELECT output FROM trace_events WHERE run_id=%s AND name='read_tracker'", (run_id,))["output"]
    assert out["dates"][-1] == {"id": "T-108", "written": "moved to 01 Jan", "due": "2027-01-01", "by": "ai", "check": False,
                                "days_late": 0, "no_owner": False, "done": False}
    assert db.fetchone("SELECT count(*) AS n FROM proposals WHERE run_id=%s", (run_id,))["n"] == 3


def test_no_note_when_every_date_can_be_read(demo_ws, monkeypatch):
    assert len(_run(demo_ws, monkeypatch, "Jan 1 EOD", on=False)) == 3


def test_the_time_limit_is_one_the_model_accepts(monkeypatch):
    """Google refuses a limit under 10 s outright, so a shorter one switched AI reading off whenever someone was watching."""
    limits = []
    monkeypatch.setattr(date_reader.llm, "model_chain", lambda s, spec: limits.append(s.llm_timeout_s) or [])
    for deadline in (0, time.time() + 45):
        date_reader._ask(["moved to 02 Jan"], {"moved to 02 Jan": [date(2027, 1, 2)]}, date(2026, 12, 24), deadline, {})
    assert limits == [25, 10]


def test_a_model_that_fails_once_is_asked_again(models, monkeypatch):
    flaky = Pretend("2026-12-28", error=TimeoutError())
    ask = flaky.invoke

    def invoke(prompt):
        try:
            return ask(prompt)
        finally:
            flaky.error = None

    flaky.invoke = invoke
    models.append(flaky)
    assert date_reader.pick_dates([MOVED], WED)[0] == {MOVED: date(2026, 12, 28)}
    assert len(flaky.asked) == 2


@pytest.mark.parametrize("today", [date(2026, 12, 24), date(2027, 2, 20), date(2028, 2, 20)])
def test_a_live_demo_run_reads_the_moved_date_even_when_no_model_answers(demo_ws, monkeypatch, today):
    broken = Pretend(error=TimeoutError())
    monkeypatch.setattr(llm, "model_chain", lambda s=None, spec="": [("m", broken)])
    run_id = runs.create_run(demo_ws, "web", today)
    list(runs.stream_run(run_id, "live"))
    out = db.fetchone("SELECT output FROM trace_events WHERE run_id=%s AND name='read_tracker'", (run_id,))["output"]
    due = today + timedelta(days=9)
    row = out["dates"][-1]
    assert (row["written"], row["due"], row["by"], row["check"]) == (f"moved to {due:%d %b}", due.isoformat(), "ai", False)


def test_the_recorded_answer_fits_every_day_of_the_year():
    for n in range(366 + 365):
        today = date(2027, 1, 1) + timedelta(days=n)
        due = today + timedelta(days=9)
        text = f"moved to {due:%d %b}"
        assert date_reader.recorded([text], today, "", "demo") == {text: due}, today
